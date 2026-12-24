"""Command messages, pure caption conversion, and recovery helpers for History."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Collection, Iterable
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import datetime
from logging import getLogger
from typing import TYPE_CHECKING, Protocol

from polyglotic_desktop.core.history import (
    AppCategory,
    AppFacts,
    KeepFor,
    Retention,
    SourceFacts,
)
from polyglotic_desktop.core.listening.captions import CaptionUpdate
from polyglotic_desktop.core.listening.sources import DICTATION, MIC, SourceId
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ports.clips import InterruptedRecording, RecoveryChoice
from polyglotic_desktop.ports.history import (
    HistoryDeleteError,
    LineRef,
    SessionHeader,
    SessionLine,
    SessionMark,
)

if TYPE_CHECKING:
    from polyglotic_desktop.app.session_marks import MarkOp

log = getLogger(__name__)


HISTORY_ENABLED_DEFAULT = False
WRITE_BATCH_LINES = 50
"""Most lines in one write: 50 (range 1-500), so lines that queue up while
the disk is slow share a commit instead of one each."""
WRITE_BATCH_WAIT_SECONDS = 0.005
"""Worker batching wait: 5 ms (range 0-20 ms), keeping its Python and SQLite
work out of a caption's live path while adding imperceptible persistence delay."""
FINISHED_BATCH_WAIT_SECONDS = 0.020
"""Live-caption batching wait: 20 ms (range 0-20 ms), keeping finished-caption
serialization and SQLite commits off the live caption paint path while urgent
ops (flush, end, close, edit, delete) wake the worker immediately."""
SEARCH_INDEX_IDLE_SECONDS = 0.1
"""Index idle wait: 0.1 seconds (range 0.05-5 s), keeping indexing off a held
write while making newly searchable history fast to index."""
TICK_SECONDS = 5.0
"""How often `main` asks the archive to run due work: 5 seconds."""


def history_enabled(settings: object) -> bool:
    """Read the hidden switch defensively; absent and non-bools are off."""
    if not isinstance(settings, dict):
        return HISTORY_ENABLED_DEFAULT
    value = settings.get("history_enabled", HISTORY_ENABLED_DEFAULT)
    return value if isinstance(value, bool) else HISTORY_ENABLED_DEFAULT


@dataclass(slots=True)
class _Write:
    header: SessionHeader
    lines: list[SessionLine]
    heard: list[tuple[str, int]] = field(default_factory=list)
    """(saved word, line number): Words' "Heard in" links for these lines."""
    saved: Future[bool] | None = None


class _HeardWords(Protocol):
    """Already-split words and immutable matcher carried to History's worker."""

    def saved_word_ids(self) -> Iterable[str]: ...


@dataclass(slots=True)
class _Finished:
    """An immutable caption snapshot whose joining is deferred to the worker."""

    header: SessionHeader
    number: int
    at: datetime
    update: CaptionUpdate
    clock_origin: float
    by_you: bool
    heard_words: _HeardWords | None = None


@dataclass(slots=True)
class _LinkHeard:
    session_id: str
    number: int
    heard_words: _HeardWords


@dataclass(slots=True)
class _ForgetHeard:
    word_id: str


@dataclass(slots=True)
class _End:
    session_id: str
    ended_at: str


@dataclass(slots=True)
class _Pin:
    session_id: str
    result: Future[bool]


@dataclass(slots=True)
class _LiveDiscardMark:
    session_id: str
    pending: bool
    result: Future[bool]


@dataclass(slots=True)
class LiveDiscard:
    session_id: str
    captions: list[_Finished] = field(default_factory=list)
    undo: Future[bool] | None = None


@dataclass(slots=True)
class _ReplayLiveCaptions:
    captions: tuple[_Finished, ...]
    saved: Future[bool]


@dataclass(slots=True)
class _Delete:
    session_id: str
    discard_audio: Callable[[], None] | None
    only_unkept: bool = True
    superseded: threading.Event = field(default_factory=threading.Event)


@dataclass(slots=True)
class _RetryDeletes:
    checked: Future[bool] | None = None


@dataclass(slots=True)
class _RetentionChange:
    rules: Retention
    done: threading.Event


@dataclass(slots=True)
class _ChangeExisting:
    keep: bool
    discard_audio: Callable[[tuple[str, ...]], None] | None = None
    next_rules: Retention | None = None
    result: Future[bool] = field(default_factory=Future)


@dataclass(slots=True)
class _DeleteAll:
    recording_ids: tuple[str, ...]
    discard_audio: Callable[[tuple[str, ...]], None]
    result: Future[bool]


@dataclass(slots=True)
class _Flush:
    done: Future[None]


@dataclass(slots=True)
class _ConfirmEnded:
    sessions: dict[str, tuple[str, int]]
    complete: Future[dict[str, tuple[str, int]]]


@dataclass(slots=True)
class _RecentSessions:
    limit: int
    result: Future[tuple[SessionHeader, ...]]


@dataclass(frozen=True, slots=True)
class _EditLine:
    ref: LineRef
    text: tuple[str, str] | None
    at: str


type SessionOp = (
    _Write
    | _Finished
    | _LinkHeard
    | "MarkOp"
    | _ForgetHeard
    | _ReplayLiveCaptions
    | _End
    | _Pin
    | _LiveDiscardMark
    | _Delete
    | _RetryDeletes
    | _RetentionChange
    | _ChangeExisting
    | _DeleteAll
    | _Flush
    | _ConfirmEnded
    | _RecentSessions
    | _EditLine
    | None
)


def _match_heard(
    number: int,
    heard_words: _HeardWords | None,
    fallback: Callable[[], Iterable[str]] | None = None,
) -> list[tuple[str, int]]:
    """Saved words in one caption, found on History's worker; a failing lookup
    loses the links, never the line."""
    try:
        if heard_words is not None:
            ids = heard_words.saved_word_ids()
        elif fallback is not None:
            ids = fallback()
        else:
            return []
        found = dict.fromkeys(ids)
    except Exception:
        log.warning("History could not link a line to saved words", exc_info=True)
        return []
    return [(word_id, number) for word_id in found]


def _heard(
    finished: _Finished, saved_words: Callable[[CaptionUpdate], Iterable[str]]
) -> list[tuple[str, int]]:
    return _match_heard(
        finished.number,
        finished.heard_words,
        lambda: saved_words(finished.update),
    )


def _stored(
    finished: _Finished,
    saved_words: Callable[[CaptionUpdate], Iterable[str]] = lambda _update: (),
) -> _Write:
    """Do the representation work that SQLite needs, off the live path."""
    update = finished.update
    originals: list[str] = []
    translations: list[str] = []
    words: list[dict[str, object]] = []
    links: list[dict[str, object]] = []
    original_offset = translation_offset = 0
    for clause in update.clauses:
        translation = next(iter(clause.translations.values()), "")
        target = next(iter(clause.translations), None)
        originals.append(clause.original)
        translations.append(translation)
        words.extend(
            {
                "original": [
                    word.original[0] + original_offset,
                    word.original[1] + original_offset,
                ],
                "start_ms": round((word.start - finished.clock_origin) * 1000),
                "end_ms": round((word.end - finished.clock_origin) * 1000),
            }
            for word in clause.words
        )
        if target is not None:
            links.extend(
                {
                    "original": [
                        link.original[0] + original_offset,
                        link.original[1] + original_offset,
                    ],
                    "translation": [
                        link.translation[0] + translation_offset,
                        link.translation[1] + translation_offset,
                    ],
                    "key": link.key,
                    "confidence": link.confidence,
                }
                for link in clause.links.get(target, ())
            )
        original_offset += len(clause.original)
        translation_offset += len(translation)
    times = update.times
    return _Write(
        finished.header,
        [
            SessionLine(
                finished.header.id,
                finished.number,
                finished.at.isoformat(),
                "".join(originals),
                "".join(translations),
                spoken_language=str(update.language or ""),
                by_you=finished.by_you,
                source_id=str(update.source_id),
                start_ms=(
                    round((times.speech_start - finished.clock_origin) * 1000)
                    if times
                    else None
                ),
                end_ms=(
                    round((times.speech_end - finished.clock_origin) * 1000)
                    if times
                    else None
                ),
                words_json=json.dumps(words, separators=(",", ":")) if words else "[]",
                links_json=json.dumps(links, separators=(",", ":")) if links else "[]",
            )
        ],
        _heard(finished, saved_words),
    )


@dataclass(frozen=True, slots=True)
class FinishedHistorySession:
    """The local facts the end card needs after a listening session."""

    excluded_sources: frozenset[str]
    complete: Future[dict[str, tuple[str, int]]]
    session_ids: tuple[str, ...]
    source_sessions: dict[str, str]
    started_at: datetime | None
    ended_at: datetime


class HistoryStore(Protocol):
    def list_sessions(self, *, limit: int) -> list[SessionHeader]: ...
    def add_session(self, header: SessionHeader) -> None: ...
    def add_lines(
        self,
        header: SessionHeader,
        lines: Iterable[SessionLine],
        heard: Iterable[tuple[str, int]] = (),
    ) -> bool: ...
    def add_heard(self, session_id: str, heard: Iterable[tuple[str, int]]) -> None: ...
    def add_mark(self, mark: SessionMark) -> None: ...
    def remove_mark(self, kind: str, saved_id: str) -> bool: ...
    def delete_heard(self, word_id: str) -> None: ...
    def end_session(self, session_id: str, ended_at: str) -> None: ...
    def edit_line(
        self,
        session_id: str,
        line: int,
        original: str,
        translation: str,
        edited_at: str,
    ) -> None: ...
    def restore_line(self, session_id: str, line: int) -> None: ...
    def set_session_kept(self, session_id: str) -> bool: ...
    def set_live_discard(self, session_id: str, pending: bool) -> None: ...
    def discard_session(
        self,
        session_id: str,
        *,
        discard_audio: bool,
        still_requested: Callable[[], bool],
        require_session: bool,
        only_unkept: bool = False,
    ) -> bool: ...
    def set_retention(self, rules: Retention) -> None: ...
    def set_all_sessions_kept(self) -> bool: ...
    def delete_unkept_sessions(
        self, *, discard_audio: bool = True, pinned: Collection[str] = ()
    ) -> tuple[str, ...]: ...
    def delete_all(
        self, *, recording_ids: tuple[str, ...] | None = None
    ) -> tuple[str, ...]: ...
    def complete_audio_deletions(self, session_ids: tuple[str, ...]) -> None: ...
    def close(self) -> None: ...
    def index_search_chunk(self) -> bool: ...


class RecoveryHistory(Protocol):
    rules: Retention

    def get_session(self, session_id: str) -> SessionHeader | None: ...
    def add_session(self, header: SessionHeader) -> None: ...
    def end_session(self, session_id: str, ended_at: str) -> None: ...
    def delete_session(
        self, session_id: str, *, discard_audio: bool = False
    ) -> None: ...


def recover_interrupted_recording(
    history: RecoveryHistory,
    recording: InterruptedRecording,
    *,
    recovered_sessions: Collection[str] = (),
) -> RecoveryChoice:
    """Reconcile a playable interrupted recording before sealing its sidecar."""
    existing = history.get_session(recording.session)
    already_ended = (
        existing is not None
        and existing.ended_at is not None
        and recording.session not in recovered_sessions
    )
    if existing is not None and (already_ended or existing.keep):
        return RecoveryChoice.KEEP
    if history.rules.keep_for is KeepFor.NEVER or history.rules.never_from(
        (recording.source, recording.label)
    ):
        try:
            history.delete_session(recording.session, discard_audio=True)
        except HistoryDeleteError:
            log.warning("History recording discard will retry at the next launch")
            return RecoveryChoice.RETRY
        return RecoveryChoice.DISCARD
    if not history.rules.writes_new_sessions():
        return RecoveryChoice.RETRY
    ended_at = recording.ended_at.isoformat()
    if existing is not None:
        if existing.ended_at is None:
            history.end_session(recording.session, ended_at)
    else:
        origin = recording.clock_origin.isoformat()
        history.add_session(
            SessionHeader(
                recording.session,
                origin,
                ended_at,
                AppCategory.OTHER.value,
                recording.source,
                "",
                "",
                "",
                False,
                clock_origin_at=origin,
            )
        )
        if history.get_session(recording.session) is None:
            return RecoveryChoice.RETRY
    return RecoveryChoice.KEEP


@dataclass(frozen=True, slots=True)
class SessionClockOrigin:
    """The shared start of History and recording session-relative times."""

    monotonic_s: float
    wall_at: str


@dataclass(frozen=True, slots=True)
class NewSession(SessionHeader):
    """Opening instructions for the writer. Only the resulting title is displayed."""

    title_source: str = ""
    title_from: str = ""

    def numbered_title(self, highest: int) -> tuple[int, str]:
        number = highest + 1
        return number, f"{self.title_source} {number}"


def _app_category(category: SourceCategory) -> AppCategory:
    if category is SourceCategory.MIC:
        return AppCategory.MICROPHONE
    if category is SourceCategory.CALL:
        # The capture layer's legacy category is not a History distinction.
        return AppCategory.OTHER
    return AppCategory(category.value)


def source_facts(
    source_id: str,
    *,
    app_of: Callable[[str], PlayingApp | None],
    category_of: Callable[[SourceId], SourceCategory],
) -> SourceFacts:
    """A source's local category and names for History and per-source exclusion."""
    if source_id in (MIC, DICTATION):
        return SourceFacts(AppFacts(AppCategory.MICROPHONE, (source_id,)), mine=True)
    if (app := app_of(source_id)) is not None:
        names = tuple(n for n in (app.name, app.known_name, app.own_name) if n)
        return SourceFacts(AppFacts(_app_category(app.category), names))
    category = _app_category(category_of(SourceId(source_id)))
    names = () if source_id.startswith("app-") else (source_id,)
    return SourceFacts(AppFacts(category, names))
