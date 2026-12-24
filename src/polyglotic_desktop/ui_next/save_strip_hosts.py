"""Thin surface controllers mounting the Save Strip across app views."""

from __future__ import annotations

import contextlib
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid

from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.ports.history import LineRef, SessionIndex, SessionLine
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.save_strip import (
    SaveStripWidget,
    commit_strip_save,
)
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.save_strip import (
    SaveStripState,
    StripLine,
    StripSavePayload,
    build_strip_line_from_caption_line,
    build_strip_line_from_session,
    build_strip_lines_from_sentence,
    build_strip_lines_from_session,
    clause_word_bounds,
)
from polyglotic_desktop.ui_next.views.save_strip_window import (
    LazyStripWindow,
    lazy_selection,
)
from polyglotic_desktop.ui_next.views.sentences import saved_key

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.session_page import SessionPage
    from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
    from polyglotic_desktop.ui_next.views.side_panel import PanelTranscript
    from polyglotic_desktop.ui_next.views.transcript import Transcript


def _parse_line_number(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


_CONTEXT_LINES = 2
MAX_QUICK_SAVE_LINES = 4


def _toggle_close_adjust(strip: SaveStripWidget | None, sentence_id: str) -> bool:
    if (
        strip is not None
        and isValid(strip)
        and strip.isVisible()
        and strip.state.editing_sentence_id == sentence_id
    ):
        strip.cancel()
        return True
    return False


def _new_strip(
    state: SaveStripState,
    parent: QWidget,
    host: object,
    line_speaker: LineSpeaker | None,
) -> SaveStripWidget:
    return SaveStripWidget(
        state,
        parent,
        line_speaker=line_speaker,
        collections=getattr(host, "collections", None),
    )


def _commit_with_collection(
    strip: SaveStripWidget, store: Vocabulary, payload: StripSavePayload
) -> SavedSentence:
    saved = commit_strip_save(store, payload)
    if (
        cb := strip.capture_collection_save(language=payload.language or None)
    ) is not None:
        cb(str(saved.id))
    return saved


def _finished_caption_lines(
    model: Transcript | PanelTranscript,
) -> tuple[list[Line], dict[int, int]]:
    raw_lines = [ln for ln in model.all_lines if not ln.live]
    return raw_lines, {ln.key: idx for idx, ln in enumerate(raw_lines)}


def _select_state(
    lazy: LazyStripWindow,
    index_by_key: dict[int, int],
    count: int,
    line_key: int | None,
    char_selection: tuple[int, int, int, int] | None,
    clause: tuple[int | None, int | None],
) -> SaveStripState | None:
    state = lazy_selection(lazy, index_by_key, count, line_key, char_selection)
    clause_index, anchor_char = clause
    if (
        state is None
        or state.note_kind != "whole_sentence"
        or not any(v is not None for v in clause)
    ):
        return state
    bounds = clause_word_bounds(
        state.lines,
        state.start_word.line_index,
        clause_index=clause_index,
        anchor_char=anchor_char,
    )
    if bounds is not None:
        state.start, state.end = state._initial_bounds = bounds
    return state


def handle_save_hotkey(
    key: int,
    modifiers: Qt.KeyboardModifier,
    *,
    on_quick_save: Callable[[], bool],
    on_open_strip: Callable[[], bool],
) -> bool:
    """Route plain S to quick-save and Shift+S to Save Strip without Ctrl/Alt/Meta."""
    if key != Qt.Key.Key_S:
        return False
    mods = modifiers & ~Qt.KeyboardModifier.KeypadModifier
    if mods == Qt.KeyboardModifier.NoModifier:
        return on_quick_save()
    if mods == Qt.KeyboardModifier.ShiftModifier:
        return on_open_strip()
    return False


def quick_save_transcript_selection(
    canvas: CaptionLineCanvas[Any],
    char_selection: tuple[int, int, int, int],
) -> bool:
    """Quick-save a 1-4 line dragged/selected span directly without opening the strip."""
    if canvas.learner is None:
        return False
    raw_lines, index_by_key = _finished_caption_lines(canvas.transcript)
    if not raw_lines:
        return False
    first_key, _start_char, last_key, _end_char = char_selection
    lo = index_by_key.get(first_key)
    hi = index_by_key.get(last_key)
    if lo is None or hi is None:
        return False
    if lo > hi:
        lo, hi = hi, lo
    if hi - lo + 1 > MAX_QUICK_SAVE_LINES:
        return False
    selected = raw_lines[lo : hi + 1]
    editing = canvas.editing
    strip_lines = [
        item
        for ln in selected
        if (
            item := build_strip_line_from_caption_line(
                ln,
                speaker=canvas._input.speaker,
                edit_for=canvas.transcript.edit_for if editing is not None else None,
                line_for=canvas.line_for,
                archive_row_for=canvas.archive_row_for,
                caption_of=canvas.transcript.captions.caption,
            )
        )
        is not None
    ]
    if not strip_lines:
        return False
    state = SaveStripState.from_char_selection(strip_lines, *char_selection)
    if state is None or state.caption_count > MAX_QUICK_SAVE_LINES:
        return False
    payload = state.build_save_payload()
    by_key = {ln.key: ln for ln in selected}
    keys = [
        saved_key(by_key[t.line_key])
        for t in state.touched_lines()
        if t.line_key in by_key
    ]
    if not keys:
        return False
    canvas._line_bookmarks.save_strip(
        canvas._bookmarks.session, keys, payload, toast_on_save=True
    )
    return True


def handle_transcript_save_key(
    canvas: CaptionLineCanvas[Any],
    key: int,
    modifiers: Qt.KeyboardModifier,
    bounds: tuple[int, int, int, int] | None,
) -> bool:
    """Handle S (quick-save 1-4 selected lines or current line) and Shift+S (strip)."""

    def target_line() -> Line | None:
        key = (
            canvas.hovered_line
            if canvas.hovered_line is not None
            else canvas.focused_line
        )
        line = canvas._actions.line_by_key(key) if key is not None else None
        return line if line is not None and not line.live else None

    def quick_save() -> bool:
        if bounds is None:
            return bool((line := target_line()) is not None and canvas.save_line(line))
        if quick_save_transcript_selection(canvas, bounds):
            return True
        if canvas.on_drag_select is not None:
            canvas.on_drag_select(*bounds)
            return True
        return False

    def open_strip() -> bool:
        if bounds is not None and canvas.on_drag_select is not None:
            canvas.on_drag_select(*bounds)
            return True
        if (line := target_line()) is not None and canvas.on_save_strip is not None:
            canvas.on_save_strip(line)
            return True
        return False

    return handle_save_hotkey(
        key, modifiers, on_quick_save=quick_save, on_open_strip=open_strip
    )


def session_context_lines(
    sentence: SavedSentence,
    history: SessionIndex | None,
) -> list[StripLine]:
    """Load surrounding archived lines for Adjust, falling back to sentence parts."""
    if (
        history is not None
        and sentence.session_id is not None
        and sentence.line_number is not None
    ):
        start_num = _parse_line_number(sentence.start_line_id) or sentence.line_number
        end_num = _parse_line_number(sentence.end_line_id) or start_num
        span = max(1, end_num - start_num + 1)
        try:
            before = history.lines_before(
                sentence.session_id, start_num, limit=_CONTEXT_LINES
            )
            at_and_after = history.open_at(
                sentence.session_id, start_num, limit=span + _CONTEXT_LINES
            )
        except Exception:  # noqa: BLE001 - archive unavailable
            before, at_and_after = [], []
        by_num: dict[int, SessionLine] = {}
        for row in (*before, *at_and_after):
            by_num[row.number] = row
        ordered = [by_num[n] for n in sorted(by_num)]
        if ordered:
            return build_strip_lines_from_session(
                ordered, translation_language=sentence.translation_language
            )
    return build_strip_lines_from_sentence(sentence)


def _mount(
    strip: SaveStripWidget,
    mount: Callable[[SaveStripWidget], None],
    save: Callable[[StripSavePayload], None],
    edit: Callable[[list[StripLine]], None],
    close: Callable[[], None],
    active: Callable[[], bool],
) -> SaveStripWidget:
    def cancelled() -> None:
        if active() and strip.state.editing_sentence_id is not None:
            while strip.state.can_undo_edit:
                strip.undo_edit()

    def done() -> None:
        for signal, slot in connections:
            with contextlib.suppress(RuntimeError, TypeError):
                signal.disconnect(slot)
        strip.hide()
        strip.deleteLater()
        close()

    connections = (
        (strip.saved, save),
        (strip.lines_edited, edit),
        (strip.cancelled, cancelled),
        (strip.closed, done),
    )
    for signal, slot in connections:
        signal.connect(slot)
    mount(strip)
    strip.show()
    strip.setFocus()
    return strip


def _persist(archive: SessionIndex, ref: LineRef, item: StripLine) -> None:
    if item.edited:
        archive.edit_line(
            ref.session_id,
            ref.line_number,
            item.original,
            item.translation,
            datetime.now(UTC).isoformat(),
        )
    else:
        archive.restore_line(ref.session_id, ref.line_number)


def open_adjust_strip(
    parent: QWidget,
    sentence: SavedSentence,
    vocabulary: Vocabulary,
    *,
    strip_lines: Sequence[StripLine],
    mount: Callable[[SaveStripWidget], None],
    on_saved: Callable[[SavedSentence], None],
    on_closed: Callable[[], None],
    on_lines_edited: Callable[[list[StripLine]], None],
    line_speaker: LineSpeaker | None,
    clause_index: int | None = None,
    anchor_char: int | None = None,
) -> SaveStripWidget | None:
    """Open the Save Strip in Adjust mode (re-clicking toggles it closed)."""
    if not strip_lines or _toggle_close_adjust(
        getattr(parent, "save_strip", None), sentence.id
    ):
        return None
    state = SaveStripState.from_saved_sentence(
        strip_lines, sentence, clause_index=clause_index, anchor_char=anchor_char
    )
    strip = _new_strip(state, parent, parent, line_speaker)
    return _mount(
        strip,
        mount,
        lambda payload: on_saved(_commit_with_collection(strip, vocabulary, payload)),
        on_lines_edited,
        on_closed,
        lambda: True,
    )


def open_session_page_strip(
    page: SessionPage,
    *,
    line_key: int | None = None,
    char_selection: tuple[int, int, int, int] | None = None,
    sentence_id: str | None = None,
    clause_index: int | None = None,
    anchor_char: int | None = None,
) -> SaveStripWidget | None:
    """Use the loaded archive window for a new selection and durable refs for edits."""
    learner = page._learner
    if learner is None:
        return None
    if sentence_id is not None and _toggle_close_adjust(page.save_strip, sentence_id):
        return None
    page.close_save_strip()
    if page.editor.isVisible():
        page._editing.cancel_edit()
    canvas = page.transcript
    nav = page._nav
    if sentence_id is not None:
        sentence = nav.sentences.get(sentence_id)
        if sentence is None:
            return None
        vocab = learner.of(sentence.spoken_language or None).vocabulary
        if vocab.sentence(sentence.id) is None:
            vocab = learner.vocabulary
        lines = session_context_lines(sentence, page.archive)
        if not lines or vocab.sentence(sentence.id) is None:
            return None
        state = SaveStripState.from_saved_sentence(
            lines,
            sentence,
            clause_index=clause_index,
            anchor_char=anchor_char,
        )
    else:
        group = page._group
        if group is None:
            rows, index_map = nav.lines, nav.indexes_by_number
            lazy = LazyStripWindow(rows, build_strip_line_from_session)
        else:
            anchor = (
                (canvas.anchor[0] if canvas.anchor else char_selection[0])
                if char_selection
                else line_key
            )
            if anchor is None or anchor not in nav.indexes_by_number:
                return None
            ref = group.ref(anchor)
            line_key = ref.line_number
            rows = [row for row in nav.lines if row.session_id == ref.session_id]
            if char_selection:
                first, start, last, end = char_selection
                selected = [row for row in rows if first <= row.number <= last]
                if not selected:
                    return None
                left, right = selected[0], selected[-1]
                if right.number != last:
                    end = len(right.edited_original or right.edited or right.original)
                char_selection = (
                    group.ref(left.number).line_number,
                    start if left.number == first else 0,
                    group.ref(right.number).line_number,
                    end,
                )
            index_map = {
                group.ref(row.number).line_number: idx for idx, row in enumerate(rows)
            }
            lazy = LazyStripWindow(
                rows,
                lambda row: build_strip_line_from_session(
                    row.with_number(group.ref(row.number).line_number)
                ),
            )
        chosen = _select_state(
            lazy,
            index_map,
            len(rows),
            line_key,
            char_selection,
            (clause_index, anchor_char),
        )
        if chosen is None:
            return None
        state = chosen

    canvas._state.set_hover_suppressed(True)
    strip = page.save_strip = _new_strip(
        state, page._save_strip_host, page, canvas.line_speaker
    )

    def active() -> bool:
        return isValid(page) and page.save_strip is strip

    def edit(changed: list[StripLine]) -> None:
        if not active():
            return
        for item in changed:
            if item.session_id is None or item.line_number is None:
                continue
            ref = LineRef(item.session_id, item.line_number)
            _persist(page.archive, ref, item)
            if page._group is not None:
                page._group.edited()
            page.reload_line(ref)
            values = (item.original, item.translation) if item.edited else None
            page.line_edited.emit(ref, values)

    def save(payload: StripSavePayload) -> None:
        if not active():
            return
        store = (
            vocab
            if sentence_id is not None
            else learner.of(payload.language or None).vocabulary
        )
        updated = _commit_with_collection(strip, store, payload)
        if not active():
            return
        nav.sentences[updated.id] = updated
        for key, entry in list(canvas._saved_occurrences.items()):
            if entry == (store, updated.id):
                del canvas._saved_occurrences[key]
        canvas._bookmarks.changed.emit()
        if active():
            page._editing.selected_line(canvas.currentRow())

    def mount(widget: SaveStripWidget) -> None:
        page._save_strip_slot.addWidget(widget)
        page._save_strip_host.show()

    def close() -> None:
        if isValid(canvas):
            canvas._state.set_hover_suppressed(False)
        if active():
            page.save_strip = None
            page._save_strip_host.hide()

    return _mount(strip, mount, save, edit, close, active)


def archive_bookmarks(page: SessionPage) -> dict[LineRef, SavedSentence]:
    """Bind trimmed saves by durable line bounds, older copies by heard text."""
    nav, group = page._nav, page._group
    loaded: dict[str, list[int]] = {}
    for row in nav.lines:
        ref = nav.ref_for_number(row.number)
        loaded.setdefault(ref.session_id, []).append(ref.line_number)
    for numbers in loaded.values():
        numbers.sort()
    result = {}
    for sentence in nav.sentences.values():
        sid, start = sentence.session_id, sentence.line_number
        if sid is None or start is None:
            continue
        end = _parse_line_number(sentence.end_line_id)
        if end is None:
            number = nav.sentence_number(sentence)
            if (
                number not in nav.indexes_by_number
                or nav.line(number).original.strip() != sentence.heard_original.strip()
            ):
                continue
            end = start
        numbers = loaded.get(sid, [])
        if (
            not numbers
            or start > end
            or (group and any(group.number(sid, n) is None for n in (start, end)))
            or (
                not group
                and nav.window_complete
                and any(n not in nav.indexes_by_number for n in (start, end))
            )
        ):
            continue
        for number in numbers[bisect_left(numbers, start) : bisect_right(numbers, end)]:
            result[LineRef(sid, number)] = sentence
    return result
