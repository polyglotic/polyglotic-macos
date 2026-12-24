"""Thin surface controllers mounting the Save Strip across app views."""

from __future__ import annotations

import contextlib
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QPoint, QRect, Qt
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
    sentence_raw_range,
)
from polyglotic_desktop.ui_next.views.scroll import Anchor, Scroll
from polyglotic_desktop.ui_next.views.sentences import saved_key
from polyglotic_desktop.ui_next.views.side_panel import PanelTranscript
from polyglotic_desktop.ui_next.views.transcript import Transcript, TranscriptEdit

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.session_page import SessionPage
    from polyglotic_desktop.ui_next.side_panel import SidePanel
    from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
    from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow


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


def _disconnect_all(connections: Sequence[tuple[Any, Callable[..., Any]]]) -> None:
    for signal, slot in connections:
        with contextlib.suppress(RuntimeError, TypeError):
            signal.disconnect(slot)


def _connect_all(connections: Sequence[tuple[Any, Callable[..., Any]]]) -> None:
    for signal, slot in connections:
        signal.connect(slot)


def _new_strip(
    state: SaveStripState,
    parent: QWidget,
    host: object,
    line_speaker: LineSpeaker | None,
    *,
    with_translator: bool = False,
) -> SaveStripWidget:
    return SaveStripWidget(
        state,
        parent,
        line_speaker=line_speaker,
        exact_translator=getattr(host, "exact_translator", None)
        if with_translator
        else None,
        collections=getattr(host, "collections", None),
    )


def _after_saved_collection(
    strip: SaveStripWidget, language: str | None
) -> Callable[[object, object], None] | None:
    cb = strip.capture_collection_save(language=language or None)
    return (lambda _v, sid: cb(str(sid))) if cb is not None else None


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


def _lazy_caption_window(
    raw_lines: list[Line],
    *,
    speaker: Callable[[Line], str],
    line_for: Callable[[str], LineRef | None] | None,
    archive_row_for: Callable[[LineRef], SessionLine | None] | None,
    caption_of: Callable[[int], Any] | None,
    edit_for: Callable[[Line], TranscriptEdit | None] | None = None,
    raw_for: Callable[[int], Line] | None = None,
) -> LazyStripWindow:
    return LazyStripWindow(
        raw_lines,
        lambda ln: build_strip_line_from_caption_line(
            raw_for(ln.key) if raw_for is not None else ln,
            speaker=speaker,
            edit_for=edit_for,
            line_for=line_for,
            archive_row_for=archive_row_for,
            caption_of=caption_of,
        ),
    )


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
    by_key = {ln.key: ln for ln in raw_lines}
    editing = canvas.editing
    lazy = _lazy_caption_window(
        raw_lines,
        speaker=canvas._input.speaker,
        edit_for=canvas.transcript.edit_for if editing is not None else None,
        line_for=canvas.line_for,
        archive_row_for=canvas.archive_row_for,
        caption_of=canvas.transcript.captions.caption,
    )
    state = lazy_selection(lazy, index_by_key, len(raw_lines), None, char_selection)
    if state is None or state.caption_count > MAX_QUICK_SAVE_LINES:
        return False
    payload = state.build_save_payload()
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


def place_strip_in_caption_window(
    window: CaptionWindow, strip: SaveStripWidget, anchor_key: int
) -> None:
    """Position `strip` non-modally under `anchor_key` inside `window`."""
    rect = window.caption_rect().adjusted(8, 8, -8, -8)
    width = rect.width()
    layout = strip.layout()
    assert layout is not None
    changed = (
        strip.width() != width
        or strip.minimumWidth() != width
        or layout.spacing() != 6
        or strip.translation_view.minimumHeight() != strip.translation_height
        or any(lbl.isHidden() for lbl in (strip.hint_label, strip.note_label))
    )
    if changed:
        strip.setFixedWidth(width)
        layout.setSpacing(6)
        strip.translation_view.setFixedHeight(strip.translation_height)
        strip.hint_label.show()
        strip.note_label.show()
        layout.activate()
        strip.word_bar._relayout()
    min_h = layout.totalMinimumHeightForWidth(width)
    for label in (strip.hint_label, strip.note_label):
        if min_h > rect.height():
            label.hide()
            min_h = layout.totalMinimumHeightForWidth(width)
    if min_h > rect.height():
        strip.translation_view.setFixedHeight(0)
        layout.setSpacing(0)
    height = min(layout.totalHeightForWidth(width), rect.height())
    y = rect.bottom() + 1 - height
    for line, _, line_rect in window.placed():
        if line.key == anchor_key:
            below = round(line_rect.bottom()) + window.canvas.y() + 6
            y = max(rect.top(), min(y, below))
            break
    target = QRect(rect.left(), y, width, height)
    if strip.geometry() != target:
        strip.setGeometry(target)
    strip.raise_()


def _pause_scroll(
    scroll: Scroll, anchor_key: int, taken: tuple[bool, bool] | None = None
) -> tuple[bool, bool]:
    """Pause live following while the Save Strip is open."""
    was_following, old_sticky = taken or (scroll.following, scroll.sticky)
    if was_following:
        scroll.sticky = True
        scroll.anchor = Anchor(anchor_key, 0.0)
    return was_following, old_sticky


def open_caption_window_strip(
    window: CaptionWindow,
    *,
    line_key: int | None = None,
    char_selection: tuple[int, int, int, int] | None = None,
    at: QPoint | None = None,
    clause_index: int | None = None,
    anchor_char: int | None = None,
) -> SaveStripWidget | None:
    """Open the Save Strip inside `CaptionWindow`."""
    if not isValid(window) or window.learner is None:
        return None
    window.close_save_strip()
    if not isValid(window):
        return None
    if char_selection and char_selection[0] != char_selection[2]:
        # Freeze an explicitly dragged live endpoint as seen at release.
        endpoints = char_selection[::2]
        lines = [
            replace(line, live=False) if line.live else line
            for line in window.canvas.lines_in_view()
            if not line.live or line.key in endpoints
        ]
    else:
        lines = window._finished_lines()
    if not lines:
        return None
    index_by_key = {ln.key: idx for idx, ln in enumerate(lines)}
    if line_key is not None:
        raw_idx = index_by_key.get(line_key)
        if raw_idx is None or saved_key(lines[raw_idx]) in window._bookmarks.pending:
            return None
    lazy = _lazy_caption_window(
        lines,
        speaker=window._speaker,
        line_for=window.line_for,
        archive_row_for=window.archive_row_for,
        caption_of=window.view.caption,
    )
    state = _select_state(
        lazy,
        index_by_key,
        len(lines),
        line_key,
        char_selection,
        (clause_index, anchor_char),
    )
    if state is None:
        return None

    anchor = state.end_word.line_key
    strip = window.save_strip = _new_strip(
        state, window, window, window.line_speaker, with_translator=True
    )
    window._interactions.unhover_word()
    if window.card is not None:
        window.card.dismiss_for(window)
    if window.cursor().shape() == Qt.CursorShape.PointingHandCursor:
        window.setCursor(Qt.CursorShape.ArrowCursor)
    # Take over a hover pause without moving a learner who scrolled back.
    taken = window._hover_hold.take()
    was_following, old_sticky = (
        taken if taken is not None else _pause_scroll(window.view.scroll, anchor)
    )
    line_by_key = {ln.key: ln for ln in lines}
    session = window._bookmarks.session

    def on_saved(payload: StripSavePayload) -> None:
        if not isValid(window) or window.save_strip is not strip:
            return
        occurrence_keys = [
            saved_key(raw)
            for touched in state.touched_lines()
            if (raw := line_by_key.get(touched.line_key)) is not None
        ]

        window._line_bookmarks.save_strip(
            session,
            occurrence_keys,
            payload,
            at=at,
            after_saved=_after_saved_collection(strip, payload.language),
        )

    def on_resized() -> None:
        if isValid(window) and isValid(strip) and window.save_strip is strip:
            place_strip_in_caption_window(window, strip, anchor)

    def on_closed() -> None:
        if not isValid(strip):
            return
        _disconnect_all(connections)
        strip.deleteLater()
        if not isValid(window) or window.save_strip is not strip:
            return
        window.save_strip = None
        window.view.scroll.sticky = old_sticky
        if was_following:
            window._follow_live()
        else:
            window._refresh()

    connections = (
        (strip.saved, on_saved),
        (strip.closed, on_closed),
        (strip.resized_content, on_resized),
    )
    _connect_all(connections)
    strip.resized_content.emit()
    strip.show()
    if not isValid(window) or window.save_strip is not strip:
        return None
    window._refresh()
    if char_selection is None and isValid(strip):
        strip.setFocus()
    return strip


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
        _disconnect_all(connections)
        strip.hide()
        strip.deleteLater()
        close()

    connections = (
        (strip.saved, save),
        (strip.lines_edited, edit),
        (strip.cancelled, cancelled),
        (strip.closed, done),
    )
    _connect_all(connections)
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


def open_transcript_window_strip(
    window: TranscriptWindow,
    *,
    line_key: int | None = None,
    char_selection: tuple[int, int, int, int] | None = None,
    clause_index: int | None = None,
    anchor_char: int | None = None,
) -> SaveStripWidget | None:
    """Open the Save Strip inside the transcript's inline editor slot."""
    return _open_transcript(
        window,
        window.list,
        window.transcript,
        line_key,
        char_selection,
        epoch_of=lambda: window._session_epoch,
        clause_index=clause_index,
        anchor_char=anchor_char,
    )


def open_side_panel_strip(
    panel: SidePanel,
    *,
    line_key: int | None = None,
    char_selection: tuple[int, int, int, int] | None = None,
    adjust: Line | None = None,
    clause_index: int | None = None,
    anchor_char: int | None = None,
) -> SaveStripWidget | None:
    """Share the panel's live transcript, recordings and edits with Adjust."""
    return _open_transcript(
        panel,
        panel.canvas,
        panel.model,
        line_key,
        char_selection,
        panel.recordings,
        adjust,
        epoch_of=lambda: panel.lifecycle.session_epoch,
        clause_index=clause_index,
        anchor_char=anchor_char,
    )


def _open_transcript(
    window: TranscriptWindow | SidePanel,
    canvas: CaptionLineCanvas[Any],
    model: Transcript | PanelTranscript,
    line_key: int | None,
    char_selection: tuple[int, int, int, int] | None,
    archive: SessionIndex | None = None,
    adjust: Line | None = None,
    *,
    epoch_of: Callable[[], int],
    clause_index: int | None = None,
    anchor_char: int | None = None,
) -> SaveStripWidget | None:
    learner, editing = canvas.learner, canvas.editing
    if learner is None:
        return None
    if adjust is not None:
        existing_owner = canvas._saved_occurrences.get(saved_key(adjust))
        if existing_owner is not None and _toggle_close_adjust(
            window.save_strip, existing_owner[1]
        ):
            return None
    window.close_save_strip()
    if editing is not None:
        editing.close_editor()
    panel = model if isinstance(model, PanelTranscript) else None
    host = model if (editing is not None or panel is not None) else None
    raw_lines, index_by_key = _finished_caption_lines(model)
    if not raw_lines:
        return None

    def raw_for(key: int) -> Line:
        line = raw_lines[index_by_key[key]]
        return (panel.raw_line(key) or line) if panel is not None else line

    if line_key is not None and (
        line_key not in index_by_key
        or saved_key(raw_for(line_key)) in canvas._bookmarks.pending
    ):
        return None

    def archive_row(ref: LineRef) -> SessionLine | None:
        if archive is not None:
            with contextlib.suppress(Exception):
                rows = archive.open_at(ref.session_id, ref.line_number, limit=1)
                if rows and rows[0].number == ref.line_number:
                    return rows[0]
        return canvas.archive_row_for(ref)

    lazy = _lazy_caption_window(
        raw_lines,
        speaker=canvas._input.speaker,
        edit_for=host.edit_for if host is not None else None,
        line_for=canvas.line_for,
        archive_row_for=archive_row,
        caption_of=model.captions.caption,
        raw_for=raw_for,
    )
    occurrences = canvas._saved_occurrences
    owner = occurrences.get(saved_key(adjust)) if adjust is not None else None
    if adjust is not None:
        if owner is None or (sentence := owner[0].sentence(owner[1])) is None:
            return None
        lo, hi = sentence_raw_range(
            raw_lines, sentence, adjust, raw_for=raw_for, line_for=canvas.line_for
        )
        if not (strip_lines := lazy.build_range(lo, hi)):
            return None
        state: SaveStripState | None = SaveStripState.from_saved_sentence(
            strip_lines,
            sentence,
            load_before=lazy.take_before,
            load_after=lazy.take_after,
            clause_index=clause_index,
            anchor_char=anchor_char,
        )
    else:
        state = _select_state(
            lazy,
            index_by_key,
            len(raw_lines),
            line_key,
            char_selection,
            (clause_index, anchor_char),
        )
    if state is None:
        return None

    epoch = epoch_of()
    bookmarks = canvas._bookmarks
    session = bookmarks.session
    scroll = model.scroll
    following, sticky = _pause_scroll(
        scroll, state.start_word.line_key, canvas._state.hover_hold.take()
    )
    canvas._state.set_hover_suppressed(True)
    strip = window.save_strip = _new_strip(
        state, window, window, canvas.line_speaker, with_translator=True
    )
    window.refresh()

    def same_session() -> bool:
        return (
            isValid(window)
            and isValid(canvas)
            and session is bookmarks.session
            and epoch_of() == epoch
            and canvas.transcript is model
        )

    def active() -> bool:
        return same_session() and window.save_strip is strip

    def edit(changed: list[StripLine]) -> None:
        if not active() or host is None:
            return
        for item in changed:
            raw = raw_for(item.line_key)
            values = (item.original, item.translation) if item.edited else None
            host.set_edit(raw, TranscriptEdit(*values, True) if values else None)
            if (ref := canvas.line_for(raw.caption_id)) is not None:
                if editing is not None and editing.persist is not None:
                    editing.persist(ref, values)
                elif archive is not None:
                    _persist(archive, ref, item)
        if editing is not None:
            editing.changed()
        else:
            window.refresh()

    def save(payload: StripSavePayload) -> None:
        if not active():
            return
        keys = [saved_key(raw_for(item.line_key)) for item in state.touched_lines()]

        canvas._line_bookmarks.save_strip(
            session,
            keys,
            payload,
            after_saved=_after_saved_collection(strip, payload.language),
            same_session=same_session,
            owner=owner,
        )

    def close() -> None:
        if isValid(window) and window.save_strip is strip:
            window.save_strip = None
        if isValid(canvas):
            canvas._state.set_hover_suppressed(False)
        if same_session():
            scroll.sticky = sticky
            if following:
                scroll.follow()
            window.refresh()
            canvas.repaint()
            canvas._actions.place_line_actions()

    return _mount(strip, window.mount_editor, save, edit, close, active)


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


def adjust_session_page_sentence(
    page: SessionPage, sentence_id: str
) -> SaveStripWidget | None:
    """Reopen the Save Strip in Adjust mode for a saved sentence in History."""
    return open_session_page_strip(page, sentence_id=sentence_id)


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
