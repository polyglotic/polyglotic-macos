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
    changed = False
    if strip.width() != width or strip.minimumWidth() != width:
        strip.setFixedWidth(width)
        changed = True
    if layout.spacing() != 6:
        layout.setSpacing(6)
        changed = True
    if strip.translation_view.minimumHeight() != strip.translation_height:
        strip.translation_view.setFixedHeight(strip.translation_height)
        changed = True
    for label in (strip.hint_label, strip.note_label):
        if label.isHidden():
            label.show()
            changed = True
    if changed:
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
    lazy = LazyStripWindow(
        lines,
        lambda raw: build_strip_line_from_caption_line(
            raw,
            speaker=window._speaker,
            line_for=window.line_for,
            archive_row_for=window.archive_row_for,
            caption_of=window.view.caption,
        ),
    )
    state = lazy_selection(lazy, index_by_key, len(lines), line_key, char_selection)
    if state is None:
        return None

    anchor = state.end_word.line_key
    strip = SaveStripWidget(
        state,
        window,
        line_speaker=window.line_speaker,
        exact_translator=getattr(window, "exact_translator", None),
    )
    window.save_strip = strip
    from polyglotic_desktop.ui_next.caption import interactions

    interactions.unhover_word(window)
    if window.card is not None:
        window.card.dismiss_for(window)
    if window.cursor().shape() == Qt.CursorShape.PointingHandCursor:
        window.setCursor(Qt.CursorShape.ArrowCursor)
    # Take over a hover pause without moving a learner who scrolled back.
    window._hold_timer.stop()
    window._holding = False
    held, window._mouse_anchor = window._mouse_anchor, None
    scroll = window.view.scroll
    if held is not None and scroll.anchor == held:
        was_following, old_sticky = True, False
    else:
        was_following, old_sticky = _pause_scroll(scroll, anchor)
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

        window._line_bookmarks.save_strip(session, occurrence_keys, payload, at=at)

    def on_resized() -> None:
        if isValid(window) and isValid(strip) and window.save_strip is strip:
            place_strip_in_caption_window(window, strip, anchor)

    def on_closed() -> None:
        if not isValid(strip):
            return
        for signal, slot in connections:
            with contextlib.suppress(RuntimeError, TypeError):
                signal.disconnect(slot)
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
    for signal, slot in connections:
        signal.connect(slot)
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
        for signal, slot in connections:
            with contextlib.suppress(RuntimeError, TypeError):
                signal.disconnect(slot)
        strip.hide()
        strip.setParent(None)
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


def open_transcript_window_strip(
    window: TranscriptWindow,
    *,
    line_key: int | None = None,
    char_selection: tuple[int, int, int, int] | None = None,
) -> SaveStripWidget | None:
    """Open the Save Strip inside the transcript's inline editor slot."""
    return _open_transcript(
        window, window.list, window.transcript, line_key, char_selection
    )


def open_side_panel_strip(
    panel: SidePanel,
    *,
    line_key: int | None = None,
    char_selection: tuple[int, int, int, int] | None = None,
    adjust: Line | None = None,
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
    )


def _open_transcript(
    window: TranscriptWindow | SidePanel,
    canvas: CaptionLineCanvas[Any],
    model: Transcript | PanelTranscript,
    line_key: int | None,
    char_selection: tuple[int, int, int, int] | None,
    archive: SessionIndex | None = None,
    adjust: Line | None = None,
) -> SaveStripWidget | None:
    learner, editing = canvas.learner, canvas.editing
    if learner is None:
        return None
    window.close_save_strip()
    if editing is not None:
        editing.close_editor()
    panel = model if isinstance(model, PanelTranscript) else None
    host = editing._host if editing is not None else panel
    raw_lines = [line for line in model.all_lines if not line.live]
    if not raw_lines:
        return None
    index_by_key = {line.key: idx for idx, line in enumerate(raw_lines)}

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

    lazy = LazyStripWindow(
        raw_lines,
        lambda ln: build_strip_line_from_caption_line(
            raw_for(ln.key),
            speaker=canvas._speaker,
            edit_for=host.edit_for if host is not None else None,
            line_for=canvas.line_for,
            archive_row_for=archive_row,
            caption_of=model.captions.caption,
        ),
    )
    occurrences = canvas._saved_occurrences
    owner = occurrences.get(saved_key(adjust)) if adjust is not None else None
    if adjust is not None:
        if owner is None or (sentence := owner[0].sentence(owner[1])) is None:
            return None
        lo, hi = sentence_raw_range(
            raw_lines,
            sentence,
            adjust,
            raw_for=raw_for,
            line_for=canvas.line_for,
        )
        strip_lines = lazy.build_range(lo, hi)
        if not strip_lines:
            return None
        state = SaveStripState.from_saved_sentence(
            strip_lines,
            sentence,
            load_before=lazy.take_before,
            load_after=lazy.take_after,
        )
    else:
        selection = lazy_selection(
            lazy, index_by_key, len(raw_lines), line_key, char_selection
        )
        if selection is None:
            return None
        state = selection

    epoch = window._session_epoch
    bookmarks = canvas._bookmarks
    session = bookmarks.session
    scroll = model.scroll
    following, sticky = _pause_scroll(
        scroll, state.start_word.line_key, canvas.take_hover_hold()
    )
    canvas.set_hover_suppressed(True)
    strip = window.save_strip = SaveStripWidget(
        state,
        window,
        line_speaker=canvas.line_speaker,
        exact_translator=getattr(window, "exact_translator", None),
    )
    window.refresh()

    def same_session() -> bool:
        return (
            isValid(window)
            and isValid(canvas)
            and session is bookmarks.session
            and window._session_epoch == epoch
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
            session, keys, payload, same_session=same_session, owner=owner
        )

    def close() -> None:
        if isValid(window) and window.save_strip is strip:
            window.save_strip = None
        if isValid(canvas):
            canvas.set_hover_suppressed(False)
        if same_session():
            scroll.sticky = sticky
            if following:
                scroll.follow()
            window.refresh()
            canvas.repaint()
            canvas._place_line_actions()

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
) -> SaveStripWidget | None:
    """Open the Save Strip in Adjust mode (`Save changes` updates in place)."""
    if not strip_lines:
        return None
    state = SaveStripState.from_saved_sentence(strip_lines, sentence)
    strip = SaveStripWidget(
        state,
        parent,
        line_speaker=line_speaker,
    )

    def commit(payload: StripSavePayload) -> None:
        on_saved(commit_strip_save(vocabulary, payload))

    return _mount(strip, mount, commit, on_lines_edited, on_closed, lambda: True)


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
) -> SaveStripWidget | None:
    """Use the loaded archive window for a new selection and durable refs for edits."""
    learner = page._learner
    if learner is None:
        return None
    page.close_save_strip()
    if page.editor.isVisible():
        page._cancel_edit()
    canvas = page.transcript
    if sentence_id is not None:
        sentence = page._sentences.get(sentence_id)
        if sentence is None:
            return None
        vocab = learner.of(sentence.spoken_language or None).vocabulary
        if vocab.sentence(sentence.id) is None:
            vocab = learner.vocabulary
        lines = session_context_lines(sentence, page.archive)
        if not lines or vocab.sentence(sentence.id) is None:
            return None
        state = SaveStripState.from_saved_sentence(lines, sentence)
    else:
        group = page._group
        if group is None:
            lazy_session = LazyStripWindow(page._lines, build_strip_line_from_session)
            selection = lazy_selection(
                lazy_session,
                page._indexes_by_number,
                len(page._lines),
                line_key,
                char_selection,
            )
        else:
            anchor = line_key
            if char_selection:
                # Drag bounds are in reading order even when the press was at the end.
                anchor = canvas.anchor[0] if canvas.anchor else char_selection[0]
            if anchor is None or anchor not in page._indexes_by_number:
                return None
            ref = group.ref(anchor)
            line_key = ref.line_number
            rows = [row for row in page._lines if row.session_id == ref.session_id]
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
            group_index = {
                group.ref(row.number).line_number: idx for idx, row in enumerate(rows)
            }
            lazy_group = LazyStripWindow(
                rows,
                lambda row: build_strip_line_from_session(
                    row.with_number(group.ref(row.number).line_number)
                ),
            )
            selection = lazy_selection(
                lazy_group, group_index, len(rows), line_key, char_selection
            )
        if selection is None:
            return None
        state = selection

    canvas.set_hover_suppressed(True)
    strip = page.save_strip = SaveStripWidget(
        state, page._save_strip_host, line_speaker=canvas.line_speaker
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
        updated = commit_strip_save(store, payload)
        if not active():
            return
        page._sentences[updated.id] = updated
        for key, entry in list(canvas._saved_occurrences.items()):
            if entry == (store, updated.id):
                del canvas._saved_occurrences[key]
        canvas._bookmarks.changed.emit()
        if active():
            page._selected(canvas.currentRow())

    def mount(widget: SaveStripWidget) -> None:
        page._save_strip_slot.addWidget(widget)
        page._save_strip_host.show()

    def close() -> None:
        if isValid(canvas):
            canvas.set_hover_suppressed(False)
        if active():
            page.save_strip = None
            page._save_strip_host.hide()

    return _mount(strip, mount, save, edit, close, active)


def archive_bookmarks(page: SessionPage) -> dict[LineRef, SavedSentence]:
    """Bind trimmed saves by durable line bounds, older copies by heard text."""
    loaded: dict[str, list[int]] = {}
    for row in page._lines:
        ref = page._ref_for_number(row.number)
        loaded.setdefault(ref.session_id, []).append(ref.line_number)
    for numbers in loaded.values():
        numbers.sort()
    result = {}
    for sentence in page._sentences.values():
        sid, start = sentence.session_id, sentence.line_number
        if sid is None or start is None:
            continue
        end = _parse_line_number(sentence.end_line_id)
        if end is None:
            number = page._sentence_number(sentence)
            if (
                number not in page._indexes_by_number
                or page._line(number).original.strip()
                != sentence.heard_original.strip()
            ):
                continue
            end = start
        numbers = loaded.get(sid, [])
        if not numbers or start > end:
            continue
        group = page._group
        if group and any(group.number(sid, n) is None for n in (start, end)):
            continue
        if (
            not group
            and page._window_complete
            and (
                start not in page._indexes_by_number
                or end not in page._indexes_by_number
            )
        ):
            continue
        for number in numbers[bisect_left(numbers, start) : bisect_right(numbers, end)]:
            result[LineRef(sid, number)] = sentence
    return result
