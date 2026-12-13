"""Qt keyboard, selection, clipboard and Undo helpers for Words lists and tile
grids (polyglotic-hq 1424).

Pure selection and undo state live in `ui_next/views/list_selection.py`; this
module connects them to Qt widgets, scroll areas and toasts so `saved_sentences`,
`word_table` and `words_page` stay small.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PySide6.QtCore import (
    QEvent,
    QItemSelection,
    QItemSelectionModel,
    QModelIndex,
    QObject,
    QRect,
    Qt,
)
from PySide6.QtGui import QGuiApplication, QKeyEvent, QKeySequence, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QScrollArea,
    QTableView,
    QWidget,
)

from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.ui_next.copying import TYPING, copied_to_clipboard
from polyglotic_desktop.ui_next.line_actions import LocalKeys
from polyglotic_desktop.ui_next.os_words import on_a_mac
from polyglotic_desktop.ui_next.toast import show_toast
from polyglotic_desktop.ui_next.views.list_selection import (
    UNDO_TOAST_SEC,
    WORDS_PAGE_STEP,
    WORDS_UNDO_DEPTH,
    ListSelection,
    NavKey,
    UndoEntry,
    UndoStack,
    restore_sentence,
    restore_word,
    sentences_copy_text,
    words_copy_text,
)
from polyglotic_desktop.ui_next.views.words import WordText

__all__ = [
    "UNDO_TOAST_SEC",
    "WORDS_PAGE_STEP",
    "WORDS_UNDO_DEPTH",
    "ListSelection",
    "NavKey",
    "RowClickFilter",
    "SelectionSnapshot",
    "UndoEntry",
    "UndoStack",
    "apply_row_selection",
    "attach_row_clicks",
    "capture_selection",
    "capture_table_cursor",
    "copy_sentences_to_clipboard",
    "copy_table_entries",
    "copy_words_to_clipboard",
    "ensure_row_visible",
    "focus_is_typing",
    "handle_sentence_list_key",
    "handle_word_table_key",
    "handle_words_page_key",
    "is_copy_key",
    "is_delete_key",
    "is_select_all_key",
    "is_typing_widget",
    "is_undo_key",
    "jump_table_row",
    "remove_saved_words_with_undo",
    "reset_table_selection",
    "restore_sentence",
    "restore_table_selection",
    "restore_word",
    "select_table_rows",
    "sentences_copy_text",
    "set_widget_selected",
    "show_owner_tab",
    "words_copy_text",
]

_QT_TO_NAV: dict[int, NavKey] = {
    int(Qt.Key.Key_Up): NavKey.UP,
    int(Qt.Key.Key_Down): NavKey.DOWN,
    int(Qt.Key.Key_Left): NavKey.LEFT,
    int(Qt.Key.Key_Right): NavKey.RIGHT,
    int(Qt.Key.Key_Home): NavKey.HOME,
    int(Qt.Key.Key_End): NavKey.END,
    int(Qt.Key.Key_PageUp): NavKey.PAGE_UP,
    int(Qt.Key.Key_PageDown): NavKey.PAGE_DOWN,
}


def is_typing_widget(widget: QWidget | None) -> bool:
    """Whether `widget` accepts typed text, so list shortcuts must not fire."""
    return isinstance(widget, TYPING)


def focus_is_typing() -> bool:
    """Whether keyboard focus is currently in a text field."""
    return is_typing_widget(QApplication.focusWidget())


def is_delete_key(event: QKeyEvent, *, mac: bool | None = None) -> bool:
    """Delete everywhere, and Backspace on a Mac; never on auto-repeat."""
    if event.isAutoRepeat():
        return False
    other = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
    if other != Qt.KeyboardModifier.NoModifier:
        return False
    key = event.key()
    if key == Qt.Key.Key_Delete:
        return True
    is_mac = on_a_mac() if mac is None else mac
    return is_mac and key == Qt.Key.Key_Backspace


def is_copy_key(event: QKeyEvent) -> bool:
    """Ctrl+C (Cmd+C on macOS), ignoring auto-repeat."""
    return event.matches(QKeySequence.StandardKey.Copy) and not event.isAutoRepeat()


def is_undo_key(event: QKeyEvent) -> bool:
    """Ctrl+Z (Cmd+Z on macOS), ignoring auto-repeat."""
    return event.matches(QKeySequence.StandardKey.Undo) and not event.isAutoRepeat()


def is_select_all_key(event: QKeyEvent) -> bool:
    """Ctrl+A (Cmd+A on macOS), ignoring auto-repeat."""
    return (
        event.matches(QKeySequence.StandardKey.SelectAll) and not event.isAutoRepeat()
    )


def _is_activate_key(event: QKeyEvent) -> bool:
    if event.isAutoRepeat():
        return False
    other = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
    return other == Qt.KeyboardModifier.NoModifier and event.key() in (
        Qt.Key.Key_Return,
        Qt.Key.Key_Enter,
    )


def _label_has_selection() -> bool:
    focus = QApplication.focusWidget()
    return isinstance(focus, QLabel) and focus.hasSelectedText()


def _combo_has_focus() -> bool:
    return isinstance(QApplication.focusWidget(), QComboBox)


def ensure_row_visible(owner: QWidget, target: QWidget | QRect) -> None:
    """Scroll the enclosing page so `target` stays in view."""
    area = owner.parentWidget()
    while area is not None and not isinstance(area, QScrollArea):
        area = area.parentWidget()
    if area is None:
        return
    if isinstance(target, QWidget):
        area.ensureWidgetVisible(target, 0, 24)
        return
    content = area.widget()
    if content is None or target.isNull():
        return
    top_left = owner.mapTo(content, target.topLeft())
    center_y = top_left.y() + target.height() // 2
    area.ensureVisible(top_left.x(), center_y, 0, max(24, target.height() // 2 + 12))


def set_widget_selected(widget: QWidget, on: bool) -> None:
    """Update a widget's `selected` stylesheet property without relayout."""
    if bool(widget.property("selected")) == on:
        return
    widget.setProperty("selected", on)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


class RowClickFilter(QObject):
    """Forwards left-clicks on child labels to a selectable row widget while
    preserving partial text drag-selection inside a label."""

    def __init__(self, row: QWidget, notify: Callable[[bool, bool], None]) -> None:
        super().__init__(row)
        self._row = row
        self._notify = notify

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            isinstance(event, QMouseEvent)
            and event.button() == Qt.MouseButton.LeftButton
        ):
            if event.type() == QEvent.Type.MouseButtonPress:
                mods = event.modifiers()
                shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
                ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
                self._notify(shift, ctrl)
                if watched is self._row or shift or ctrl:
                    self._row.setFocus(Qt.FocusReason.MouseFocusReason)
                    return True
            elif (
                event.type() == QEvent.Type.MouseButtonRelease
                and isinstance(watched, QLabel)
                and not watched.hasSelectedText()
            ):
                self._row.setFocus(Qt.FocusReason.MouseFocusReason)
        return super().eventFilter(watched, event)


@dataclass(slots=True)
class SelectionSnapshot:
    """Selection IDs and focus intent preserved across a row-list rebuild."""

    keep_ids: set[str]
    focus_id: str | None
    want_focus: bool


def capture_selection(
    rows: Sequence[QWidget],
    selection: ListSelection,
    id_of: Callable[[QWidget], str],
    pending_ids: Sequence[str] | None,
    pending_focus: bool,
) -> SelectionSnapshot:
    """Snapshot which item IDs should stay selected and focused across a rebuild."""
    had_focus = any(r.hasFocus() for r in rows)
    if pending_ids is not None:
        return SelectionSnapshot(
            set(pending_ids),
            pending_ids[0] if pending_ids else None,
            pending_focus or had_focus,
        )
    keep_ids = {id_of(rows[i]) for i in selection.selected if i < len(rows)}
    cur = selection.current
    focus_id = id_of(rows[cur]) if cur is not None and 0 <= cur < len(rows) else None
    return SelectionSnapshot(keep_ids, focus_id, had_focus)


def apply_row_selection(
    owner: QWidget,
    rows: Sequence[QWidget],
    selection: ListSelection,
    changed: set[int],
    set_selected: Callable[[QWidget, bool], None],
    *,
    focus_current: bool = True,
) -> None:
    """Apply O(len(changed)) visual selection updates and focus the active row."""
    for i in changed:
        if 0 <= i < len(rows):
            set_selected(rows[i], i in selection.selected)
    cur = selection.current
    if focus_current and cur is not None and 0 <= cur < len(rows):
        row = rows[cur]
        row.setFocus(Qt.FocusReason.OtherFocusReason)
        ensure_row_visible(owner, row)


def handle_sentence_list_key(
    owner: QWidget,
    event: QKeyEvent,
    rows: Sequence[QWidget],
    selection: ListSelection,
    undo: UndoStack,
    set_selected: Callable[[QWidget, bool], None],
    *,
    on_stop_speech: Callable[[], None],
    on_copy: Callable[[], bool],
    on_remove: Callable[[list[int]], None],
    on_play: Callable[[int], None],
    columns: int = 1,
    copy_key: bool | None = None,
) -> bool:
    """Handle keyboard actions for a selectable sentence list or tile grid."""
    if focus_is_typing():
        return False
    if event.key() == Qt.Key.Key_Escape:
        if selection.has_selection:
            apply_row_selection(
                owner,
                rows,
                selection,
                selection.clear(),
                set_selected,
                focus_current=False,
            )
            return True
        on_stop_speech()
        return True
    if is_undo_key(event):
        return undo.undo()
    if is_select_all_key(event) and rows:
        apply_row_selection(
            owner, rows, selection, selection.select_all(len(rows)), set_selected
        )
        return True
    if (
        is_copy_key(event) if copy_key is None else copy_key
    ) and not _label_has_selection():
        return on_copy()
    if is_delete_key(event) and selection.has_selection:
        indices = [i for i in selection.ordered() if i < len(rows)]
        if indices:
            on_remove(indices)
        return True
    if not _combo_has_focus():
        if _is_activate_key(event):
            cur = selection.current
            if cur is not None and 0 <= cur < len(rows):
                on_play(cur)
                return True
        nav = _QT_TO_NAV.get(event.key())
        other = event.modifiers() & ~(
            Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.KeypadModifier
        )
        if nav is not None and other == Qt.KeyboardModifier.NoModifier:
            extend = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            target, changed = selection.step(
                nav, len(rows), extend=extend, columns=columns
            )
            if target is not None:
                apply_row_selection(
                    owner, rows, selection, changed, set_selected, focus_current=True
                )
                return True
    return False


def jump_table_row(
    table: QTableView, event: QKeyEvent, anchor_row: int | None
) -> tuple[bool, int | None]:
    """Handle Home/End/PageUp/PageDown (with Shift) for an un-scrolled QTableView."""
    model = table.model()
    if model is None or model.rowCount() <= 0:
        return False, anchor_row
    key = event.key()
    if key not in (
        Qt.Key.Key_Home,
        Qt.Key.Key_End,
        Qt.Key.Key_PageUp,
        Qt.Key.Key_PageDown,
    ):
        return False, anchor_row
    other = event.modifiers() & ~(
        Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.KeypadModifier
    )
    if other != Qt.KeyboardModifier.NoModifier:
        return False, anchor_row
    count = model.rowCount()
    current = table.currentIndex()
    cur_row = current.row() if current.isValid() else 0
    col = current.column() if current.isValid() else 0
    step = max(1, WORDS_PAGE_STEP.value)
    if key == Qt.Key.Key_Home:
        target = 0
    elif key == Qt.Key.Key_End:
        target = count - 1
    elif key == Qt.Key.Key_PageDown:
        target = min(count - 1, cur_row + step)
    else:
        target = max(0, cur_row - step)
    extend = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
    sel_model = table.selectionModel()
    flags = QItemSelectionModel.SelectionFlag
    if extend:
        base = anchor_row if anchor_row is not None else cur_row
        low, high = sorted((base, target))
        sel = QItemSelection(
            model.index(low, 0), model.index(high, model.columnCount() - 1)
        )
        sel_model.select(sel, flags.ClearAndSelect | flags.Rows)
        sel_model.setCurrentIndex(model.index(target, col), flags.NoUpdate)
        new_anchor: int | None = base
    else:
        sel_model.setCurrentIndex(
            model.index(target, col), flags.ClearAndSelect | flags.Rows
        )
        new_anchor = target
    ensure_row_visible(table, table.visualRect(model.index(target, col)))
    return True, new_anchor


def show_owner_tab(widget: QWidget, tab: int) -> None:
    """Switch the enclosing tabbed page to `tab` before restoring an item there."""
    parent: QWidget | None = widget
    while parent is not None:
        tabs = getattr(parent, "tabs", None)
        if tabs is not None and hasattr(tabs, "setCurrentIndex"):
            if tabs.currentIndex() != tab:
                tabs.setCurrentIndex(tab)
            return
        parent = parent.parentWidget()


def handle_words_page_key(
    event: QKeyEvent,
    tabs: object,
    undo: UndoStack,
    stop_speech: Callable[[], None],
) -> bool:
    """Handle page-level Ctrl+Z, Ctrl+Tab/Ctrl+Shift+Tab and Escape on WordsPage."""
    if not focus_is_typing() and is_undo_key(event) and undo.undo():
        return True
    if (
        event.key() == Qt.Key.Key_Tab
        and event.modifiers() & Qt.KeyboardModifier.ControlModifier
        and hasattr(tabs, "currentIndex")
        and hasattr(tabs, "count")
        and hasattr(tabs, "setCurrentIndex")
    ):
        step = -1 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
        tabs.setCurrentIndex((tabs.currentIndex() + step) % tabs.count())
        return True
    if event.key() == Qt.Key.Key_Escape:
        stop_speech()
        return True
    return False


def handle_word_table_key(
    table: QTableView,
    event: QKeyEvent,
    anchor_row: int | None,
    *,
    removable: bool,
    on_copy: Callable[[], bool],
    on_remove: Callable[[], None],
    on_edit: Callable[[], None] | None = None,
    rename_key: bool | None = None,
    on_activate: Callable[[], None] | None = None,
    on_clear: Callable[[], None] | None = None,
) -> tuple[bool, int | None]:
    """Handle table shortcuts (Ctrl+Space, Copy, Delete, Rename, jumps, Enter, Esc)."""
    held = event.modifiers()
    if event.key() == Qt.Key.Key_Space and held & Qt.KeyboardModifier.ControlModifier:
        current = table.currentIndex()
        if current.isValid():
            flags = table.selectionModel().SelectionFlag
            table.selectionModel().select(current, flags.Toggle | flags.Rows)
        return True, anchor_row
    if is_copy_key(event) and on_copy():
        return True, anchor_row
    if removable and is_delete_key(event):
        on_remove()
        return True, anchor_row
    if on_edit is not None and (
        rename_key
        if rename_key is not None
        else LocalKeys().window_action(table, event) is WindowAction.RENAME
    ):
        on_edit()
        return True, anchor_row
    handled, anchor_row = jump_table_row(table, event, anchor_row)
    if handled:
        return True, anchor_row
    if on_activate is not None and event.key() in (
        Qt.Key.Key_Return,
        Qt.Key.Key_Enter,
        Qt.Key.Key_Space,
    ):
        on_activate()
        return True, anchor_row
    if (
        on_clear is not None
        and event.key() == Qt.Key.Key_Escape
        and table.selectionModel().hasSelection()
    ):
        on_clear()
        return True, anchor_row
    return False, anchor_row


def table_click_acts(
    *,
    show_single_selection: bool,
    is_action: bool,
    modifiers: Qt.KeyboardModifier | None = None,
) -> bool:
    """Whether a plain click on a WordTable cell runs its action (1424)."""
    held = QApplication.keyboardModifiers() if modifiers is None else modifiers
    if held & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier):
        return False
    return not (show_single_selection and not is_action)


def handle_word_table_double_click(
    table: QTableView,
    event: QMouseEvent,
    *,
    show_single_selection: bool,
    is_action: Callable[[QModelIndex], bool],
    on_activate: Callable[[QModelIndex], None],
) -> bool:
    """Open a saved word's Word or Meaning cell on left double-click (1424).

    Reads the cell under the pointer rather than Qt's `doubleClicked`, which
    ignores double-clicks when the prior press landed on another cell.
    """
    index = table.indexAt(event.position().toPoint())
    if (
        show_single_selection
        and event.button() == Qt.MouseButton.LeftButton
        and not (
            event.modifiers()
            & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier)
        )
        and index.isValid()
        and not is_action(index)
    ):
        on_activate(index)
        event.accept()
        return True
    return False


def capture_table_cursor(
    table: QTableView, entries: Sequence[EntryId]
) -> tuple[EntryId | None, int]:
    """Capture the entry ID and column at `table.currentIndex()` before a reset."""
    cur = table.currentIndex()
    if cur.isValid() and 0 <= cur.row() < len(entries):
        return entries[cur.row()], cur.column()
    return None, 0


def restore_table_selection(
    table: QTableView,
    entries: Sequence[EntryId],
    picked: set[EntryId],
    current_entry: EntryId | None,
    current_col: int = 0,
) -> None:
    """Re-select surviving rows and keep `currentIndex()` valid after a reset."""
    model = table.model()
    if model is None or not entries:
        return
    sel_model = table.selectionModel()
    flags = QItemSelectionModel.SelectionFlag
    first_picked: int | None = None
    cur_row: int | None = None
    for row, entry_id in enumerate(entries):
        if entry_id in picked:
            sel_model.select(model.index(row, 0), flags.Select | flags.Rows)
            if first_picked is None:
                first_picked = row
        if entry_id == current_entry:
            cur_row = row
    target = cur_row if cur_row is not None else first_picked
    if target is not None:
        col = min(max(0, current_col), model.columnCount() - 1)
        sel_model.setCurrentIndex(model.index(target, col), flags.NoUpdate)


def reset_table_selection(
    table: QTableView,
    picked: set[EntryId],
    old_entries: Sequence[EntryId],
    apply_reset: Callable[[], None],
    new_entries: Sequence[EntryId],
) -> int:
    """Run `apply_reset` while keeping surviving selection and `currentIndex()`."""
    cur_entry, cur_col = capture_table_cursor(table, old_entries)
    apply_reset()
    restore_table_selection(table, new_entries, picked, cur_entry, cur_col)
    return len(table.selectionModel().selectedRows())


def select_table_rows(
    table: QTableView, rows: Sequence[int], *, focus: bool = False
) -> None:
    """Select `rows` in `table` and move its current index to the first of them."""
    model = table.model()
    if model is None:
        return
    count = model.rowCount()
    valid = [r for r in rows if 0 <= r < count]
    if not valid:
        table.clearSelection()
        return
    sel_model = table.selectionModel()
    flags = QItemSelectionModel.SelectionFlag
    sel_model.clearSelection()
    for row in valid:
        sel_model.select(model.index(row, 0), flags.Select | flags.Rows)
    first = model.index(valid[0], 0)
    sel_model.setCurrentIndex(first, flags.NoUpdate)
    if focus:
        table.setFocus(Qt.FocusReason.OtherFocusReason)
        ensure_row_visible(table, table.visualRect(first))


def attach_row_clicks(
    row: QWidget,
    children: Sequence[QWidget | None],
    notify: Callable[[bool, bool], None],
) -> RowClickFilter:
    """Install click forwarding on `row` and its non-button child labels."""
    watcher = RowClickFilter(row, notify)
    row.installEventFilter(watcher)
    for child in children:
        if child is not None:
            child.installEventFilter(watcher)
    return watcher


def copy_sentences_to_clipboard(
    owner: QWidget, sentences: Sequence[SavedSentence]
) -> bool:
    """Copy formatted sentences to the clipboard with a themed toast."""
    text = sentences_copy_text(sentences)
    if not text:
        return False
    QGuiApplication.clipboard().setText(text)
    show_toast(copied_to_clipboard(), owner)
    return True


def copy_words_to_clipboard(owner: QWidget, texts: Sequence[WordText | None]) -> bool:
    """Copy word headwords to the clipboard with a themed toast."""
    text = words_copy_text(texts)
    if not text:
        return False
    QGuiApplication.clipboard().setText(text)
    show_toast(copied_to_clipboard(), owner)
    return True


def copy_table_entries(
    table: QTableView,
    picked: Sequence[EntryId],
    all_entries: Sequence[EntryId],
    text_of: Callable[[EntryId], WordText | None],
) -> bool:
    """Copy picked rows (or the current row) of a WordTable to the clipboard."""
    entries = list(picked)
    if not entries and table.currentIndex().isValid():
        row = table.currentIndex().row()
        if 0 <= row < len(all_entries):
            entries = [all_entries[row]]
    return copy_words_to_clipboard(table, [text_of(e) for e in entries])


def show_removal_undo(
    owner: QWidget,
    undo: UndoStack,
    text: str,
    restore: Callable[[], None],
    finalize: Callable[[], None] | None = None,
    *,
    duration: float | None = None,
) -> None:
    entry = undo.push(restore, finalize)

    def expire() -> None:
        undo.finalize_through(entry)

    show_toast(
        text,
        owner,
        duration=UNDO_TOAST_SEC.value if duration is None else duration,
        action=lambda: undo.undo_entry(entry),
        expired=expire,
    )


def remove_saved_words_with_undo(
    owner: QWidget,
    table: QTableView,
    items_fn: Callable[[], Sequence[EntryId]],
    vocabulary: Vocabulary,
    entries: Sequence[EntryId],
    undo: UndoStack,
    toast_text: Callable[[int], str],
    refresh: Callable[[], None],
    *,
    keep_focus: bool = True,
    before_restore: Callable[[], None] | None = None,
    after_restore: Callable[[], None] | None = None,
) -> None:
    """Unsave `entries` as one undoable group and offer an Undo toast."""
    removed = [w for e in entries if (w := vocabulary.saved_word(e)) is not None]
    if not removed:
        return
    ids = {w.entry_id for w in removed}
    first_row = next((i for i, e in enumerate(items_fn()) if e in ids), 0)
    for word in removed:
        vocabulary.unsave(word.entry_id)
    refresh()
    shown = items_fn()
    if keep_focus and shown:
        select_table_rows(table, [min(first_row, len(shown) - 1)], focus=True)
    elif shown:
        table.setFocus(Qt.FocusReason.OtherFocusReason)
    else:
        owner.setFocus(Qt.FocusReason.OtherFocusReason)

    def restore() -> None:
        if before_restore is not None:
            before_restore()
        for word in removed:
            restore_word(vocabulary, word)
        refresh()
        select_table_rows(
            table, [i for i, e in enumerate(items_fn()) if e in ids], focus=True
        )
        if after_restore is not None:
            after_restore()

    show_removal_undo(owner, undo, toast_text(len(removed)), restore)
