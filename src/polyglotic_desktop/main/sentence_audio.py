"""Saved sentence audio ownership and bounded Anki clip attachment (3062)."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, Protocol

from polyglotic_desktop.core.learning.sentences import SavedSentence, SentenceId
from polyglotic_desktop.core.listening.clip_limits import STORE_MIB
from polyglotic_desktop.core.listening.sources import (
    MIC,
    SAMPLE,
    SourceId,
    SourceLabel,
)
from polyglotic_desktop.ports.anki_deck import DeckSentence
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ports.clips import CaptionRefs, ClipMode
from polyglotic_desktop.ports.history import SessionIndex

if TYPE_CHECKING:
    from polyglotic_desktop.app.sessions import CaptionArchiveSubscription
    from polyglotic_desktop.platform.clip_recorder import ClipRecorder
    from polyglotic_desktop.platform.session_audio import SessionAudio
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.transcripts import Transcripts
    from polyglotic_desktop.ui_next.views.lookup import Learner


class _HistorySources(Protocol):
    def app_of(self, source_id: str) -> PlayingApp | None: ...
    def category_of_source(self, source_id: SourceId) -> SourceCategory: ...
    def captured_now(self) -> tuple[SourceId, ...]: ...


class _RecordingInterface(Protocol):
    windows: CaptionWindows
    history: CaptionArchiveSubscription | None
    transcripts: Transcripts


class _LabelSource(Protocol):
    def source_labels(self) -> Mapping[SourceId, SourceLabel]: ...


class OwnedSentenceClips:
    """Cut one bounded FLAC clip at Save or live finalisation only."""

    def __init__(
        self,
        clips: ClipRecorder,
        archive: Callable[[], SessionIndex | None],
        every_learner: Callable[[], tuple[Learner, ...]],
        live_span: Callable[[str, int], tuple[str, str, int, int, str] | None]
        | None = None,
    ) -> None:
        self._clips = clips
        self._archive = archive
        self._every_learner = every_learner
        self._live_span = live_span

    def _find_sentence(self, key: str) -> SavedSentence | None:
        sid = SentenceId(key)
        return next(
            (
                f
                for each in self._every_learner()
                if (f := each.vocabulary.sentence(sid))
            ),
            None,
        )

    def _resolve_span(
        self, sentence: SavedSentence | None
    ) -> tuple[str, str, int, int, str] | None:
        if (
            sentence is None
            or sentence.session_id is None
            or sentence.line_number is None
        ):
            return None
        archive = self._archive()
        pending = getattr(archive, "audio_deletion_pending", None)
        if callable(pending) and pending(sentence.session_id):
            return None
        exact_start = sentence.clip_start_ms
        exact_end = sentence.clip_end_ms
        has_exact = (
            exact_start is not None
            and exact_end is not None
            and exact_start >= 0
            and exact_end > exact_start
        )
        if self._live_span is not None:
            live = self._live_span(sentence.session_id, sentence.line_number)
            if live is not None:
                if has_exact:
                    assert exact_start is not None and exact_end is not None
                    return (live[0], live[1], exact_start, exact_end, live[4])
                return live
        if archive is None:
            return None
        try:
            rows = archive.open_at(sentence.session_id, sentence.line_number, limit=1)
        except Exception:  # noqa: BLE001 - HistoryIntegrityError or storage error
            return None
        if not rows or rows[0].number != sentence.line_number:
            return None
        row = rows[0]
        start_ms = exact_start if has_exact else row.start_ms
        end_ms = exact_end if has_exact else row.end_ms
        if start_ms is None or end_ms is None or start_ms < 0 or end_ms <= start_ms:
            return None
        try:
            header = archive.get_session(sentence.session_id)
        except (OSError, sqlite3.Error):
            header = None
        source_id = row.source_id.strip() or (
            header.source_id.strip() if header else ""
        )
        if not source_id:
            return None
        label = header.title if header is not None and header.title else source_id
        return (sentence.session_id, source_id, start_ms, end_ms, label)

    def _cut_or_save(self, key: str, captions: CaptionRefs, *, replace: bool) -> None:
        sentence = self._find_sentence(key)
        span = self._resolve_span(sentence)
        has_exact = (
            sentence is not None
            and sentence.clip_start_ms is not None
            and sentence.clip_end_ms is not None
            and sentence.clip_end_ms > sentence.clip_start_ms
        )
        if span is not None:
            sid, src, s0, s1, label = span
            archived_ref = (
                sentence is not None
                and sentence.line_number is not None
                and len(captions) == 1
                and captions[0][1] == str(sentence.line_number)
            )
            if (
                has_exact
                or replace
                or not captions
                or (archived_ref and self._clips.session_of(src) != sid)
            ):
                self._clips.save_sentence_span(
                    key,
                    sid,
                    src,
                    s0,
                    s1,
                    margin_ms=0 if has_exact else None,
                    label=label,
                    replace=replace,
                )
                return
        if captions:
            self._clips.save_sentence(
                key, captions, fallback_span=span, replace=replace
            )

    def save_sentence(self, key: str, captions: CaptionRefs) -> None:
        self._cut_or_save(key, captions, replace=False)

    def replace_sentence(self, key: str, captions: CaptionRefs) -> None:
        """Re-cut an adjusted sentence's owned clip atomically (3055/3062)."""
        self._cut_or_save(key, captions, replace=True)

    def mark_sentence_removed(self, key: str) -> None:
        self._clips.mark_sentence_removed(key)

    def restore_sentence_clip(self, key: str) -> None:
        self._clips.restore_sentence_clip(key)

    def delete_sentence(self, key: str) -> None:
        self._clips.delete_sentence(key)


def attach_owned_clips(
    clips: ClipRecorder, sentences: Sequence[DeckSentence]
) -> tuple[DeckSentence, ...]:
    """Attach bounded owned FLAC clips for Anki export, pre-flighted before load."""
    if not sentences:
        return ()
    clips.drain()
    limit = STORE_MIB.value * 1024**2
    planned = 0
    eligible: list[bool] = []
    for s in sentences:
        size = clips.sentence_flac_size(s.sentence_id)
        if size is not None:
            planned += size
            if planned > limit:
                raise OSError("Anki audio exceeds the local clip store allowance")
        eligible.append(size is not None)
    loaded = 0
    out: list[DeckSentence] = []
    for s, ok in zip(sentences, eligible, strict=True):
        data = (
            clips.sentence_flac(s.sentence_id, max_bytes=limit - loaded) if ok else None
        )
        if data is not None:
            loaded += len(data)
            if loaded > limit:
                raise OSError("Anki audio exceeds the local clip store allowance")
            out.append(replace(s, clip_flac=data))
        else:
            out.append(s)
    return tuple(out)


def bind_history_sources(
    history: CaptionArchiveSubscription,
    sources: _HistorySources,
    windows: CaptionWindows | None = None,
) -> None:
    """Wire source identity and own-speech session attachment into History."""
    from polyglotic_desktop.app.sessions import source_facts

    history.describe = partial(
        source_facts,
        app_of=sources.app_of,
        category_of=sources.category_of_source,
    )
    history.mic_target = partial(mic_session_target, sources, windows)


def mic_session_target(
    sources: _HistorySources, windows: CaptionWindows | None = None
) -> str | None:
    """Pick the active non-mic source that own-speech (MIC) attaches to (#380)."""
    if windows is not None:
        for window in windows.windows.values():
            if window.choices.show_mic and window.source not in (MIC, SAMPLE):
                return str(window.source)
        for window in windows.windows.values():
            if window.source not in (MIC, SAMPLE):
                return str(window.source)
    for src in sources.captured_now():
        if src not in (MIC, SAMPLE):
            return str(src)
    return None


def sync_mic_recording(
    windows: CaptionWindows,
    clips: ClipRecorder,
    history: CaptionArchiveSubscription | None,
    session_audio: SessionAudio | None,
    transcripts: Transcripts,
    you_label: Callable[[], str],
) -> None:
    """Record MIC (`You`) into the active recording session when Show my speech is on."""
    if history is None or session_audio is None:
        return
    wanted = next(
        (
            sid
            for window in windows.windows.values()
            if window.choices.show_mic
            and window.source not in (MIC, SAMPLE)
            and clips.mode(window.source) == ClipMode.SESSION
            and (sid := clips.session_of(window.source)) is not None
        ),
        None,
    )
    if wanted is None:
        if clips.mode(MIC) == ClipMode.SESSION:
            clips.stop(MIC)
        held = transcripts._recording_sessions.get(MIC)
        if held is not None:
            retained = any(
                window.choices.show_mic
                and window.source not in (MIC, SAMPLE)
                and transcripts._recording_sessions.get(window.source) == held
                for window in windows.windows.values()
            )
            if not retained:
                transcripts.recording_started(MIC, None)
        return
    if clips.mode(MIC) == ClipMode.SESSION and clips.session_of(MIC) == wanted:
        if transcripts._recording_sessions.get(MIC) != wanted:
            transcripts.recording_started(MIC, wanted)
        return
    clips.start(
        MIC,
        you_label(),
        ClipMode.SESSION,
        session_id=wanted,
        session_origin=history.clock_origin.monotonic_s,
    )
    if clips.mode(MIC) == ClipMode.SESSION:
        transcripts.recording_started(MIC, wanted)


def mic_recording_sync(
    interface: _RecordingInterface,
    desktop: _LabelSource,
    clips: ClipRecorder,
    session_audio: SessionAudio | None,
    default_you: str,
) -> Callable[[], None]:
    """Bind the callback that keeps MIC recording aligned with active windows."""
    windows = interface.windows
    history = interface.history
    transcripts = interface.transcripts

    def you_label() -> str:
        found = desktop.source_labels().get(MIC)
        return str(found.name) if found is not None else default_you

    return lambda: sync_mic_recording(
        windows, clips, history, session_audio, transcripts, you_label
    )
