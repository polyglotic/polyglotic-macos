"""Adjust, inline edit, clip playback, reading refresh, and undo removal for SavedSentences."""

from __future__ import annotations

import atexit
import contextlib
import inspect
import re
import shutil
import subprocess
import sys
import tempfile
import weakref
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING

import shiboken6
from PySide6.QtCore import QMimeData, QObject, Qt, QTimer, QUrl
from PySide6.QtWidgets import QApplication, QFileDialog, QWidget

from polyglotic_desktop.ui_next.kit.line_actions import listen_action
from polyglotic_desktop.ui_next.kit.list_keys import UndoStack, restore_sentence
from polyglotic_desktop.ui_next.kit.toast import show_toast
from polyglotic_desktop.ui_next.line_karaoke import sentence_playback_target
from polyglotic_desktop.ui_next.saved_parts.common import (
    CLIP_PLAYHEAD_MS,
    SHARE_CONTEXT_PAD_MS,
    UNDO_TILE_SEC,
    _PendingSentenceUndo,
    active_undo_slots,
    format_share_context,
)
from polyglotic_desktop.ui_next.saved_sentence_history import kept_transcript_line
from polyglotic_desktop.ui_next.saved_sentence_row import SentenceRow, SentenceUndoTile

if TYPE_CHECKING:
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtGui import QClipboard

    from polyglotic_desktop.app.transcript_player import TimedLine
    from polyglotic_desktop.core.learning.sentences import SavedSentence
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.core.listening.caption_model import Words
    from polyglotic_desktop.ports.history import SessionIndex, SessionLine
    from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
    from polyglotic_desktop.ui_next.saved_parts.sentence_state import SentenceState
    from polyglotic_desktop.ui_next.saved_sentences import SavedSentences
    from polyglotic_desktop.ui_next.views.save_strip import StripLine
    from polyglotic_desktop.ui_next.views.sentence_playback import PlaybackTarget

_BAD_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_LAST_MIME: QMimeData | None = None
_CLIP_TEMP_DIR: Path | None = None
_HOOKED_APP: weakref.ref[QCoreApplication] | None = None


def _cleanup_clipboard_and_temp() -> None:
    global _LAST_MIME, _CLIP_TEMP_DIR
    mime = _LAST_MIME
    _LAST_MIME = None
    if mime is not None:
        try:
            app = QApplication.instance()
            if app is not None and shiboken6.isValid(app) and shiboken6.isValid(mime):
                cb = QApplication.clipboard()
                if cb is not None and cb.mimeData() is mime:
                    cb.clear()
        except (AttributeError, RuntimeError):
            pass
    temp_dir = _CLIP_TEMP_DIR
    _CLIP_TEMP_DIR = None
    if temp_dir is not None:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _ensure_cleanup_hook() -> None:
    global _HOOKED_APP
    app = QApplication.instance()
    if app is None or not shiboken6.isValid(app):
        return
    if _HOOKED_APP is not None and _HOOKED_APP() is app:
        return
    try:
        app.aboutToQuit.connect(_cleanup_clipboard_and_temp)
    except (AttributeError, RuntimeError):
        return
    _HOOKED_APP = weakref.ref(app)


def _clip_temp_dir() -> Path:
    global _CLIP_TEMP_DIR
    if _CLIP_TEMP_DIR is None or not _CLIP_TEMP_DIR.is_dir():
        _CLIP_TEMP_DIR = Path(tempfile.mkdtemp(prefix="polyglotic-clips-"))
    return _CLIP_TEMP_DIR


atexit.register(_cleanup_clipboard_and_temp)


def _tr(text: str) -> str:
    return QApplication.translate("SavedSentences", text)


def _clip_filename(text: str, stem_id: str, ext: str) -> str:
    slug = _BAD_FILENAME.sub("_", text.strip()).strip(" ._")[:36]
    sid = _BAD_FILENAME.sub("_", stem_id)[:8]
    stem = f"clip_{slug}_{sid}" if slug else f"clip_{sid}"
    return f"{stem}.{ext}"


_SAVE_CLIP_FILTER = "MP3 (*.mp3);;WAV (*.wav);;Ogg Opus (*.ogg);;FLAC (*.flac);;*"
_SHARE_CLIP_FILTER = "MP3 (*.mp3);;WAV (*.wav);;Ogg Opus (*.ogg);;FLAC (*.flac);;*"
_EXT_TO_FMT = {".mp3": "mp3", ".wav": "wav", ".ogg": "ogg", ".flac": "flac"}


def _with_actual_ext(dest: Path, ext: str, fallback_fmt: str) -> Path:
    actual_ext = ext.lower().lstrip(".") or fallback_fmt
    if not dest.suffix or (
        dest.suffix.lower() in _EXT_TO_FMT and dest.suffix.lower() != f".{actual_ext}"
    ):
        return dest.with_suffix(f".{actual_ext}")
    return dest


def _infer_export_format(path: Path, selected_filter: str, default_fmt: str) -> str:
    if (ext_fmt := _EXT_TO_FMT.get(path.suffix.lower())) is not None:
        return ext_fmt
    lower = selected_filter.lower()
    for ext, fmt in _EXT_TO_FMT.items():
        if f"*{ext}" in lower:
            return fmt
    return default_fmt


def _call_clip_bytes(
    speaker: LineSpeaker,
    target: PlaybackTarget,
    *,
    fmt: str = "mp3",
    context_pad_ms: int = 0,
) -> tuple[bytes, str] | None:
    fn = speaker.clip_bytes
    if fn is None:
        return None
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(target)
    has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, object] = {}
    if has_var_kw or "fmt" in params:
        kwargs["fmt"] = fmt
    if has_var_kw or "context_pad_ms" in params:
        kwargs["context_pad_ms"] = context_pad_ms
    return fn(target, **kwargs)


def reveal_in_file_manager(path: Path) -> bool:
    """Reveal a saved file in the OS file manager (best effort, never raises)."""
    try:
        if sys.platform == "win32":
            subprocess.Popen(["explorer", f"/select,{path}"])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path.parent)])
    except OSError:
        return False
    return True


def saved_share_neighbors(
    sentence: SavedSentence,
    history: SessionIndex | None,
) -> tuple[tuple[tuple[str, str], ...], tuple[tuple[str, str], ...]]:
    """Return `±1` surrounding `(original, translation)` lines from History."""
    if history is None or sentence.session_id is None or sentence.line_number is None:
        return (), ()
    try:
        prev_rows = history.lines_before(
            sentence.session_id, sentence.line_number, limit=1
        )
        at_and_after = history.open_at(
            sentence.session_id, sentence.line_number, limit=2
        )
    except Exception:  # noqa: BLE001 - archive unavailable
        return (), ()
    before = tuple(
        (r.edited_original or r.original, r.corrected_translation) for r in prev_rows
    )
    after = tuple(
        (r.edited_original or r.original, r.corrected_translation)
        for r in at_and_after
        if r.number > sentence.line_number
    )[:1]
    return before, after


def export_clip(
    parent: QWidget,
    speaker: LineSpeaker | None,
    target: PlaybackTarget,
    text: str,
    stem_id: str,
    *,
    copy: bool,
) -> Path | None:
    """Export `speaker.clip_bytes(target)` to temp+clipboard or a chosen file."""

    def _fail() -> None:
        show_toast(_tr("Could not save audio clip"), parent)

    if speaker is None or speaker.clip_bytes is None:
        _fail()
        return None
    cb: QClipboard | None = None
    dest: Path
    if copy:
        with contextlib.suppress(AttributeError, RuntimeError):
            cb = QApplication.clipboard()
        if cb is None:
            _fail()
            return None
        loaded = _call_clip_bytes(speaker, target, fmt="mp3")
        if loaded is None:
            _fail()
            return None
        data, ext = loaded
        dest = _clip_temp_dir() / _clip_filename(text, stem_id, ext)
    else:
        default_name = _clip_filename(text, stem_id, "mp3")
        chosen, selected_filter = QFileDialog.getSaveFileName(
            parent,
            _tr("Save audio clip"),
            str(Path.home() / default_name),
            _SAVE_CLIP_FILTER,
        )
        if not chosen:
            return None
        dest = Path(chosen)
        chosen_fmt = _infer_export_format(dest, selected_filter, "mp3")
        loaded = _call_clip_bytes(speaker, target, fmt=chosen_fmt)
        if loaded is None:
            _fail()
            return None
        data, ext = loaded
        dest = _with_actual_ext(dest, ext, chosen_fmt)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    except OSError:
        _fail()
        return None
    if copy and cb is not None:
        global _LAST_MIME
        _ensure_cleanup_hook()
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(dest))])
        try:
            cb.setMimeData(mime)
        except (AttributeError, RuntimeError):
            with contextlib.suppress(OSError):
                dest.unlink(missing_ok=True)
            _fail()
            return None
        _LAST_MIME = mime
        show_toast(_tr("Audio clip copied"), parent)
    return dest


def export_share_for_help(
    parent: QWidget,
    speaker: LineSpeaker | None,
    target: PlaybackTarget,
    text: str,
    stem_id: str,
    *,
    target_translation: str = "",
    before: Sequence[tuple[str, str] | str] = (),
    after: Sequence[tuple[str, str] | str] = (),
    context_pad_ms: int = SHARE_CONTEXT_PAD_MS,
    reveal: Callable[[Path], bool] = reveal_in_file_manager,
) -> Path | None:
    """Save padded audio clip, copy surrounding context text, and reveal file."""

    def _fail() -> None:
        show_toast(_tr("Could not save audio clip"), parent)

    if speaker is None or speaker.clip_bytes is None:
        _fail()
        return None
    default_name = _clip_filename(text, stem_id, "mp3")
    chosen, selected_filter = QFileDialog.getSaveFileName(
        parent,
        _tr("Share for help"),
        str(Path.home() / default_name),
        _SHARE_CLIP_FILTER,
    )
    if not chosen:
        return None
    dest = Path(chosen)
    chosen_fmt = _infer_export_format(dest, selected_filter, "mp3")
    loaded = _call_clip_bytes(
        speaker, target, fmt=chosen_fmt, context_pad_ms=context_pad_ms
    )
    if loaded is None:
        _fail()
        return None
    data, ext = loaded
    dest = _with_actual_ext(dest, ext, chosen_fmt)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    except OSError:
        _fail()
        return None
    context_text = format_share_context(
        text, target_translation, before=before, after=after
    )
    with contextlib.suppress(AttributeError, RuntimeError):
        if (cb := QApplication.clipboard()) is not None:
            cb.setText(context_text)
    reveal(dest)
    show_toast(_tr("Clip saved & context copied"), parent)
    return dest


class SentenceActions(QObject):
    """Owns editing, Adjust strip, clip karaoke playback, and in-place Undo removals."""

    def __init__(
        self,
        card: SavedSentences,
        state: SentenceState,
        undo: UndoStack | None,
        clip_margin_ms: Callable[[], int],
        word_span_at: Callable[[TimedLine, int], tuple[int, int] | None],
    ) -> None:
        super().__init__(card)
        self._card = card
        self._state = state
        self._clip_margin_ms = clip_margin_ms
        self._word_span_at = word_span_at
        self.editing_row: SentenceRow | None = None
        self.undo = undo if undo is not None else UndoStack()
        self.undo_entries: list[_PendingSentenceUndo] = []
        self.suppress_undo_refresh = False
        self.clock: Callable[[], float] = perf_counter
        self.clip_karaoke: tuple[SentenceRow, TimedLine, float, float] | None = None
        self.clip_playhead = QTimer(self)
        self.clip_playhead.setInterval(CLIP_PLAYHEAD_MS)
        self.clip_playhead.setTimerType(Qt.TimerType.PreciseTimer)
        self.clip_playhead.timeout.connect(self.advance_clip_playhead)

    def row_target(self, row: SentenceRow) -> PlaybackTarget:
        return sentence_playback_target(
            row.sentence, row.language or self._state.owner(row.sentence_id)[0]
        )

    def row_playing_clip(self, row: SentenceRow) -> bool:
        speaker = self._card.clip_speaker
        return speaker is not None and speaker.playing(
            row.sentence.original,
            self._state.owner(row.sentence_id)[0],
            row.sentence_id,
        )

    def _kept_line(self, sentence: SavedSentence) -> SessionLine | None:
        return kept_transcript_line(self._card.history_lines, sentence)

    def export_row(self, row: SentenceRow, *, copy: bool) -> Path | None:
        return export_clip(
            self._card,
            self._card.clip_speaker,
            self.row_target(row),
            row.sentence.original,
            str(row.sentence.id),
            copy=copy,
        )

    def share_row(self, row: SentenceRow) -> Path | None:
        before, after = saved_share_neighbors(row.sentence, self._card.history_lines)
        return export_share_for_help(
            self._card,
            self._card.clip_speaker,
            self.row_target(row),
            row.sentence.original,
            str(row.sentence.id),
            target_translation=row.sentence.translation,
            before=before,
            after=after,
        )

    def close_save_strip(self) -> None:
        card = self._card
        strip = card.save_strip
        if strip is not None and shiboken6.isValid(strip):
            strip.close_strip()
        card.save_strip = None

    def adjust(self, row: SentenceRow) -> None:
        from polyglotic_desktop.ui_next.save_strip_hosts import (
            open_adjust_strip,
            session_context_lines,
        )

        card = self._card
        self.close_save_strip()
        sentence = row.sentence
        _, vocab = self._state.owner(sentence.id)
        history = card.history_lines

        def on_lines_edited(changed: list[StripLine]) -> None:
            if history is None:
                return
            for item in changed:
                if item.session_id is not None and item.line_number is not None:
                    if item.edited:
                        history.edit_line(
                            item.session_id,
                            item.line_number,
                            item.original,
                            item.translation,
                            datetime.now(UTC).isoformat(),
                        )
                    else:
                        history.restore_line(item.session_id, item.line_number)

        card.save_strip = open_adjust_strip(
            row,
            sentence,
            vocab,
            strip_lines=session_context_lines(sentence, history),
            mount=lambda strip: row._body.insertWidget(row._editor_insert_index, strip),
            on_saved=lambda _updated: card.refresh(),
            on_closed=lambda: setattr(card, "save_strip", None),
            on_lines_edited=on_lines_edited,
            line_speaker=card.clip_speaker,
        )

    def edit(self, row: SentenceRow) -> None:
        if (
            self.editing_row is not None
            and self.editing_row is not row
            and shiboken6.isValid(self.editing_row)
        ):
            self.editing_row.cancel_edit()
        card, sentence = self._card, row.sentence
        history = card.history_lines
        line = self._kept_line(sentence)
        self.editing_row = row

        def on_save(original: str, translation: str, fix: bool) -> None:
            self.editing_row = None
            _, vocab = self._state.owner(sentence.id)
            edited = vocab.edit_sentence(sentence.id, original, translation)
            if (
                history is not None
                and line is not None
                and fix
                and (edited.original, edited.translation)
                != (
                    (line.edited_original or line.edited or line.original).strip(),
                    line.corrected_translation.strip(),
                )
            ):
                history.edit_line(  # beside the heard line, never over it
                    line.session_id,
                    line.number,
                    edited.original,
                    edited.translation,
                    datetime.now(UTC).isoformat(),
                )
            if edited == sentence:
                if shiboken6.isValid(row):
                    row._set_display_visible(True)
                    row.setFocus(Qt.FocusReason.OtherFocusReason)
                return
            card.refresh()

        def on_restore() -> None:
            self.editing_row = None
            _, vocab = self._state.owner(sentence.id)
            vocab.restore_as_heard(sentence.id)
            if history is not None and line is not None and line.edited_at is not None:
                history.restore_line(line.session_id, line.number)
            card.refresh()

        def on_cancel() -> None:
            if self.editing_row is row:
                self.editing_row = None

        row.begin_edit(
            can_fix_transcript=line is not None,
            on_save=on_save,
            on_restore=on_restore,
            on_cancel=on_cancel,
        )

    def play(self, row: SentenceRow) -> None:
        card = self._card
        if card.speech is not None:
            card.speech.stop()
        rate, speaker, reading = card.playback_rate, card.clip_speaker, card.reading
        if speaker is not None:
            if reading is not None and not reading.reads(row, row.side):
                reading.stop()

            def play_voice() -> bool:
                if reading is not None:
                    reading.toggle(row, row.side, rate=rate)
                    return True
                return False

            speaker.listen_target(
                self.row_target(row),
                over=card,
                voice_player=play_voice if reading is not None else None,
                rate=rate,
            )
            return
        if reading is not None:
            reading.toggle(row, row.side, rate=rate)

    def clip_started(
        self, sentence_id: str, started_at: float, duration_ms: int
    ) -> None:
        speaker = self._card.clip_speaker
        if speaker is None:
            return
        row = next(
            (r for r in self._state.view.rows if str(r.sentence_id) == sentence_id),
            None,
        )
        if row is None or not shiboken6.isValid(row) or not self.row_playing_clip(row):
            return
        self.clear_clip_karaoke()
        from polyglotic_desktop.ui_next.views.karaoke import saved_sentence_timings

        line = self._kept_line(row.sentence)
        timed = saved_sentence_timings(
            row.sentence.original,
            heard_original=line.original
            if line is not None
            else row.sentence.heard_original,
            words_json=line.words_json if line is not None else "",
            start_ms=line.start_ms if line is not None else None,
            end_ms=line.end_ms if line is not None else None,
            clip_duration_ms=duration_ms,
            margin_ms=self._clip_margin_ms(),
            edited=row.sentence.edited,
        )
        self.clip_karaoke = (row, timed, started_at, speaker.active_rate)
        self.clip_playhead.start()
        self.advance_clip_playhead()

    def advance_clip_playhead(self) -> None:
        if self.clip_karaoke is None:
            self.clip_playhead.stop()
            return
        row, timed, started_at, rate = self.clip_karaoke
        if not shiboken6.isValid(row):
            self.clear_clip_karaoke()
            return
        elapsed_ms = max(0, round((self.clock() - started_at) * 1000 * rate))
        if elapsed_ms >= timed.end_ms:
            self.clear_clip_karaoke()
            return
        row.set_karaoke_span(self._word_span_at(timed, elapsed_ms))

    def clear_clip_karaoke(self) -> None:
        self.clip_playhead.stop()
        if self.clip_karaoke is not None:
            row = self.clip_karaoke[0]
            self.clip_karaoke = None
            if shiboken6.isValid(row):
                row.set_karaoke_span(None)

    def reading_changed(self) -> None:
        card = self._card
        if self.clip_karaoke is not None:
            active = self.clip_karaoke[0]
            if not (shiboken6.isValid(active) and self.row_playing_clip(active)):
                self.clear_clip_karaoke()
        if (
            card.clip_speaker is not None
            and card.clip_speaker._playing is not None
            and card.reading is not None
        ):
            card.reading.stop()
        for row in self._state.view.rows:
            playing = (
                card.reading is not None and card.reading.reads(row, row.side)
            ) or (
                card.clip_speaker is not None
                and card.clip_speaker.playing_target(self.row_target(row))
            )
            listen = listen_action(playing, recording=row.has_clip)
            if (
                row.play.glyph is not listen.icon
                or row.play.toolTip() != listen.tooltip
                or row.play.accessibleName() != listen.name
            ):
                row.play.glyph = listen.icon
                row.play.update()
                row.play.setToolTip(listen.tooltip)
                row.play.setAccessibleName(listen.name)

    def use_transcript_opener(self, opener: Callable[[str, int], bool] | None) -> None:
        card = self._card
        changed, card.transcript_opener = opener is not card.transcript_opener, opener
        if changed and self._state.view.rows:
            card.refresh()

    def said_now(self, owner: object, words: dict[int, list[Words]]) -> None:
        if isinstance(owner, SentenceRow):
            owner.light(words)

    def undo_tiles(self) -> list[SentenceUndoTile]:
        pairs = [
            (pos, tile)
            for pos, tile in active_undo_slots(self.undo_entries, shiboken6.isValid)
            if isinstance(tile, SentenceUndoTile)
        ]
        pairs.sort(key=lambda item: item[0])
        return [tile for _, tile in pairs]

    def dismiss_undo_tiles(self) -> None:
        if not self.undo_entries:
            return
        self.suppress_undo_refresh = True
        try:
            for pending in list(self.undo_entries):
                self.undo.finalize_through(pending.entry)
                if pending in self.undo_entries:
                    self.remove_undo_widgets(pending, shift_after=True)
        finally:
            self.suppress_undo_refresh = False
        if shiboken6.isValid(self._card):
            self._card.refresh()

    def remove_undo_widgets(
        self, pending: _PendingSentenceUndo, *, shift_after: bool
    ) -> None:
        card = self._card
        if pending in self.undo_entries:
            self.undo_entries.remove(pending)
        if shiboken6.isValid(pending.timer):
            pending.timer.stop()
            pending.timer.deleteLater()
        removed_positions: list[int] = []
        focused = QApplication.focusWidget()
        for pos, tile in pending.slots:
            if isinstance(pos, int):
                removed_positions.append(pos)
            if isinstance(tile, QWidget) and shiboken6.isValid(tile):
                if (
                    focused is tile
                    or (focused is not None and tile.isAncestorOf(focused))
                ) and shiboken6.isValid(card):
                    card.setFocus(Qt.FocusReason.OtherFocusReason)
                if shiboken6.isValid(card) and shiboken6.isValid(card.list):
                    card.list.removeWidget(tile)
                tile.hide()
                tile.deleteLater()
        if shift_after and removed_positions:
            for other in self.undo_entries:
                for pair in other.slots:
                    if isinstance(pair[0], int):
                        pair[0] -= sum(1 for p in removed_positions if p < pair[0])

    def remove_rows(
        self, target_rows: Sequence[SentenceRow], *, focus_next: bool = True
    ) -> None:
        card, view = self._card, self._state.view
        picked = set(target_rows)
        indices = [i for i, row in enumerate(view.rows) if row in picked]
        if not indices:
            return
        removed: list[tuple[SavedSentence, Vocabulary, int, int]] = []
        for index in indices:
            row = view.rows[index]
            _, vocab = self._state.owner(row.sentence_id)
            if (sentence := vocab.sentence(row.sentence_id)) is not None:
                layout_pos = card.list.indexOf(row)
                height = max(row.height(), row.sizeHint().height())
                removed.append(
                    (sentence, vocab, layout_pos if layout_pos >= 0 else index, height)
                )
        if not removed:
            return
        remaining = [row for row in view.rows if row not in picked]
        bar = view.scroll_bar(card)
        before = bar.value() if bar is not None else 0
        if focus_next and remaining:
            next_row = remaining[min(indices[0], len(remaining) - 1)]
            view.request([next_row.sentence_id], True)
        else:
            view.request([], False)
            card.setFocus(Qt.FocusReason.OtherFocusReason)
        before_restore = card.on_before_restore
        pending_holder: list[_PendingSentenceUndo] = []

        def restore() -> None:
            if pending_holder:
                self.remove_undo_widgets(pending_holder[0], shift_after=False)
            for sentence, vocab, _, _ in removed:
                restore_sentence(vocab, sentence)
            view.request([s.id for s, _, _, _ in removed], True)
            if before_restore is not None:
                before_restore()
            if shiboken6.isValid(card) and view.pending_ids is not None:
                card.refresh()

        def finalize() -> None:
            scroll_bar = view.scroll_bar(card) if shiboken6.isValid(card) else None
            scroll_before = scroll_bar.value() if scroll_bar is not None else 0
            if pending_holder:
                self.remove_undo_widgets(pending_holder[0], shift_after=True)
            for sentence, vocab, _, _ in removed:
                vocab.delete_sentence_clip(sentence.id)
            if shiboken6.isValid(card) and not self.suppress_undo_refresh:
                card.refresh()
                if scroll_bar is not None and shiboken6.isValid(scroll_bar):
                    QTimer.singleShot(
                        0, scroll_bar, partial(scroll_bar.setValue, scroll_before)
                    )

        entry = self.undo.push(restore, finalize)

        def undo_this() -> None:
            self.undo.undo_entry(entry)

        slots: list[list[object]] = []
        for _, _, layout_pos, height in removed:
            tile = SentenceUndoTile(height, undo_this, card.rows)
            tile.show()
            slots.append([layout_pos, tile])
        timer = QTimer(
            card, singleShot=True, interval=round(UNDO_TILE_SEC.value * 1000)
        )
        timer.timeout.connect(lambda: self.undo.finalize_through(entry))
        pending = _PendingSentenceUndo(entry=entry, slots=slots, timer=timer)
        pending_holder.append(pending)
        self.undo_entries.append(pending)
        for sentence, vocab, _, _ in removed:
            vocab.unsave_sentence(sentence.id, keep_clip=True)
        card.refresh()
        timer.start()
        if bar is not None:
            QTimer.singleShot(0, bar, partial(bar.setValue, before))


def copy_audio_clip(card: SavedSentences, row: SentenceRow) -> Path | None:
    """Write a saved sentence's clip to a temp file and put its URL on the clipboard."""
    return card._actions.export_row(row, copy=True)
