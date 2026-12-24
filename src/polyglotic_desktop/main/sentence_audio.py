"""Manage saved sentence audio and bounded Anki clip attachments."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, Protocol

from polyglotic_desktop.core.learning.sentences import SavedSentence, SentenceId
from polyglotic_desktop.core.listening import clip_limits
from polyglotic_desktop.core.listening.sources import (
    MIC,
    SAMPLE,
    SourceId,
    SourceLabel,
)
from polyglotic_desktop.core.listening.timing import FRAME_SEC
from polyglotic_desktop.ports.anki_deck import DeckSentence
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ports.clips import CaptionRefs, ClipMode, SentenceSpan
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


type _Spans = tuple[SentenceSpan, ...]
# Bound a History selection to one row per detector frame in the clip budget.
_MAX_ROWS = int(clip_limits.RECENT_SECONDS / FRAME_SEC)


class OwnedSentenceClips:
    """Cut one bounded FLAC clip at Save or live finalisation only."""

    def __init__(
        self,
        clips: ClipRecorder,
        archive: Callable[[], SessionIndex | None],
        every_learner: Callable[[], tuple[Learner, ...]],
        live_span: Callable[[str, int], SentenceSpan | None] | None = None,
    ) -> None:
        self._clips = clips
        self._archive = archive
        self._every_learner = every_learner
        self._live_span = live_span

    def _find_sentence(self, key: str) -> SavedSentence | None:
        for learner in self._every_learner():
            if found := learner.vocabulary.sentence(SentenceId(key)):
                return found
        return None

    def _resolve_spans(
        self, sentence: SavedSentence, captions: CaptionRefs, live: bool
    ) -> _Spans:
        sid, number = sentence.session_id, sentence.line_number
        if not sid or number is None:
            return ()
        archive = self._archive()
        pending = getattr(archive, "audio_deletion_pending", None)
        if callable(pending) and pending(sid):
            return ()
        # One live caption can contain several clauses. Older archive saves
        # without line ids have one part per selected row.
        count = max(1, len(captions) or len(sentence.parts))
        if count > _MAX_ROWS:
            return ()
        end_id = sentence.end_line_id or ""
        last = int(end_id) if end_id.isdecimal() else None
        if self._live_span and last in (None, number + count - 1):
            spans = []
            for i in range(count):
                span = self._live_span(sid, number + i)
                if not span or span[0] != sid:
                    break
                if captions:
                    src, ref = captions[i]
                    if src != span[1] or not (live or ref == str(number + i)):
                        break
                spans.append(span)
            else:
                return tuple(spans)
        if archive is None:
            return ()
        try:
            # Verify once. Grow by actual rows read, never by sparse id distance.
            rows = archive.open_at(sid, number, limit=count)
            if not rows or rows[0].number != number:
                return ()
            if last is not None:
                while rows[-1].number < last and len(rows) < _MAX_ROWS:
                    limit = min(len(rows), _MAX_ROWS - len(rows))
                    page = archive.lines_after(sid, rows[-1].number, limit=limit)
                    if not page:
                        return ()
                    rows.extend(page)
                rows = [row for row in rows if row.number <= last]
                if not rows or rows[-1].number != last:
                    return ()
            elif len(rows) != count:
                return ()
            header = archive.get_session(sid)
        except Exception:  # noqa: BLE001 - HistoryIntegrityError or storage error
            return ()
        sources = {src for src, _ in captions}
        refs = iter(captions)
        result = []
        for row in rows:
            source = row.source_id.strip()
            start, end = row.start_ms, row.end_ms
            if not source and header and not row.by_you:
                source = header.source_id.strip()
            if len(rows) == 1 and (start is None or end is None):
                start, end = sentence.clip_start_ms, sentence.clip_end_ms
            if not source or start is None or end is None or not 0 <= start < end:
                return ()
            if captions:
                # The strip omits blank rows and legacy ids. Neither may add a speaker.
                text = row.edited_original or row.edited or row.original
                if live or (row.source_id and text.strip()):
                    src, ref = next(refs, ("", ""))
                    if src != source or not (live or ref == str(row.number)):
                        return ()
                elif source not in sources:
                    return ()
            result.append((sid, source, start, end, header.title if header else source))
        return () if next(refs, None) else tuple(result)

    def _cut_or_save(self, key: str, captions: CaptionRefs, *, replace: bool) -> None:
        sentence = self._find_sentence(key)
        number = sentence.line_number if sentence else None
        live = bool(captions) and (number is None or not captions[0][1].isdecimal())
        # The strip omits refs with missing ids. Don't save a partial ring cut.
        if sentence and live and sentence.end_line_id:
            first = sentence.start_line_id or str(number)
            if first != sentence.end_line_id and len(captions) < max(
                2, len(sentence.parts)
            ):
                return
        spans = self._resolve_spans(sentence, captions, live) if sentence else ()
        margin = None
        if sentence and spans:
            sid, src, _, _, label = spans[0]
            start = min(span[2] for span in spans)
            end = max(span[3] for span in spans)
            s, e = sentence.clip_start_ms, sentence.clip_end_ms
            whole = (s, e) == (start, end)
            use_ring = live and whole and self._clips.session_of(src) != sid
            # Adjust can retain stale times from an earlier selection.
            if (
                s is not None
                and e is not None
                and 0 <= s < e
                and all(s < b and e > a for _, _, a, b, _ in spans)
                and not use_ring
            ):
                if not whole:
                    # Preserve explicit word boundaries with half a detector frame.
                    pad = round(min(clip_limits.MARGIN.value, FRAME_SEC / 2) * 1000)
                    lo = min(s, max(start, s - pad))
                    hi = max(e, min(end, e + pad))
                    if all(span[1] == src for span in spans):
                        spans = ((sid, src, lo, hi, label),)
                    else:
                        # Clip each turn to the selection. The final row can
                        # finish before another speaker's overlapping line.
                        spans = tuple(
                            (sid, source, max(a, lo), min(b, hi), title)
                            for _, source, a, b, title in spans
                        )
                live, margin = False, 0
        if spans or live:
            refs = captions if live else ()
            self._clips.save_sentence(
                key, refs, spans=spans, margin_ms=margin, replace=replace
            )

    def save_sentence(self, key: str, captions: CaptionRefs) -> None:
        self._cut_or_save(key, captions, replace=False)

    def replace_sentence(self, key: str, captions: CaptionRefs) -> None:
        """Re-cut an adjusted sentence's owned clip atomically."""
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
    limit = clip_limits.STORE_MIB.value * 1024**2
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
    """Choose the active non-mic source for the learner's own speech."""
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
