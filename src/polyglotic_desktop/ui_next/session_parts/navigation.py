"""Windowing, paging, bookmarks, search/find, and key handling for SessionPage."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QSignalBlocker, Qt
from PySide6.QtGui import QColor, QKeyEvent, QStandardItem, QWheelEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QComboBox,
    QListWidget,
    QListWidgetItem,
)

from polyglotic_desktop.ports.history import LineRef
from polyglotic_desktop.ui_next.archive_presentation import (
    EDITED_COPY_ROLE,
    PLAYING_LINE_ROLE,
)
from polyglotic_desktop.ui_next.kit.copying import TYPING
from polyglotic_desktop.ui_next.session_parts.layout import two_line

if TYPE_CHECKING:
    from PySide6.QtCore import QObject

    from polyglotic_desktop.core.learning.sentences import SavedSentence
    from polyglotic_desktop.ports.history import SessionLine, SessionMark
    from polyglotic_desktop.ui_next.session_page import SessionPage


def _tr(text: str) -> str:
    return QApplication.translate("SessionPage", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("SessionPage", text, None, n)


def as_heard_only_match(row: SessionLine, query: str) -> bool:
    """True when ``query`` matches an edited row only in its as-heard text."""
    if not row.has_edit or not query:
        return False
    needle = query.casefold()
    in_heard = needle in row.original.casefold() or needle in row.translation.casefold()
    fixed_original = row.edited_original or row.edited or row.original
    in_fixed = (
        needle in fixed_original.casefold()
        or needle in row.corrected_translation.casefold()
    )
    return in_heard and not in_fixed


class SessionNavigation:
    """Owns transcript windowing, bookmarks, saved cards, search, and paging."""

    def __init__(
        self,
        page: SessionPage,
        *,
        saved_sentences: Sequence[SavedSentence] = (),
        saved_sentences_for: Callable[[str], Sequence[SavedSentence]] | None = None,
    ) -> None:
        self._page = page
        self.lines: list[SessionLine] = []
        self.window_complete = False
        self.indexes_by_number: dict[int, int] = {}
        self.marks: list[SessionMark] = []
        self.marked_lines: tuple[int, ...] = ()
        self.bookmarked_rows: dict[LineRef, SavedSentence] = {}
        self.saved_cards: dict[str, QListWidgetItem] = {}
        self.saved_from_marks = False
        self.center_line_on_show = False
        self.find_query = ""
        self.find_count = 0
        self.found_key: int | None = None
        self.sentences: dict[str, SavedSentence] = {
            sentence.id: sentence for sentence in saved_sentences
        }
        self.saved_sentences_for = saved_sentences_for

    def line(self, number: int) -> SessionLine:
        """Return the loaded ``SessionLine`` for ``number``."""
        return self.lines[self.indexes_by_number[number]]

    def select_source(self, source: str | None) -> None:
        """Filter a grouped session transcript to one source (or all sources)."""
        page = self._page
        if page._group is None:
            return
        page._group.select_source(source)
        with page._layout.line_navigation():
            self.replace_window(
                page._reader.lines_after(page.header.id, None, limit=page.WINDOW_LINES)
            )
            page.transcript.scrollToTop()
        self.find(page.find_box.text())

    def sentence_number(self, sentence: SavedSentence) -> int | None:
        """Map a saved sentence onto the session view's line-number space."""
        group = self._page._group
        if group is None or sentence.line_number is None or sentence.session_id is None:
            return sentence.line_number
        return group.number(sentence.session_id, sentence.line_number)

    def ref_for_number(self, number: int) -> LineRef:
        """Resolve a displayed line number back to its durable ``LineRef``."""
        page = self._page
        if page._group is not None:
            return page._group.ref(number)
        return LineRef(page.header.id, number)

    def add_saved(
        self,
        text: str,
        number: int | None,
        sentence_id: str | None = None,
    ) -> None:
        """Insert or update a saved-sentence card in the review list."""
        item = self.saved_cards.get(sentence_id) if sentence_id is not None else None
        if item is None:
            item = QListWidgetItem(self._page.saved)
            if sentence_id is not None:
                self.saved_cards[sentence_id] = item
        item.setText(text)
        item.setData(Qt.ItemDataRole.UserRole, number)

    def open_saved(self, item: QListWidgetItem) -> None:
        """Jump the transcript to the line referenced by a saved card."""
        number = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(number, int):
            self.open_at_line(number)

    def open_at_line(self, number: int) -> bool:
        """Select and tint an archive line without changing its durable identity."""
        page = self._page
        if page._group is not None and not page._group.visible(number):
            page.all_sources.setChecked(True)
            self.select_source(None)
        with page._layout.line_navigation():
            item = self.item_for_line(number)
            if item is None:
                return False
            item.setBackground(QColor("#fff1a8"))
            page.transcript.setCurrentItem(item)
            page.transcript.scrollToItem(item, QListWidget.ScrollHint.PositionAtCenter)
            if not page.transcript.isVisible():
                self.center_line_on_show = True
        return True

    def item_for_line(self, number: int) -> QStandardItem | None:
        """Return the model item for ``number``, loading its window slice if needed."""
        if number not in self.indexes_by_number:
            self.load_window(number)
        return self._page.transcript.item(self.indexes_by_number.get(number, -1))

    def load_window(self, number: int) -> None:
        """Replace the visible bounded slice with one containing ``number``."""
        window = self.window_at(number)
        if window is not None:
            lines, previous_at = window
            self.replace_window(lines, previous_at=previous_at, anchored=True)
            self._page.transcript.doItemsLayout()

    def window_at(self, number: int) -> tuple[list[SessionLine], str | None] | None:
        """Fetch a bounded slice centered around ``number`` plus its predecessor time."""
        page = self._page
        limit = min(page.WINDOW_LINES, page.LAYOUT_BATCH)
        before = limit // 2
        earlier = (
            page._reader.lines_before(page.header.id, number, limit=before)
            if before
            else []
        )
        later = page._reader.open_at(page.header.id, number, limit=limit - len(earlier))
        if not later or later[0].number != number:
            return None
        lines = earlier + later
        predecessor = page._reader.lines_before(
            page.header.id, lines[0].number, limit=1
        )
        return lines, predecessor[0].at if predecessor else None

    def replace_window(
        self,
        lines: list[SessionLine],
        *,
        previous_at: str | None = None,
        anchored: bool = False,
    ) -> None:
        """Paint a bounded durable slice while preserving its line identities."""
        page = self._page
        if page.save_strip is not None:
            page._editing.close_save_strip()
        self.lines = lines
        capacity = (
            min(page.WINDOW_LINES, page.LAYOUT_BATCH) if anchored else page.WINDOW_LINES
        )
        self.window_complete = previous_at is None and len(lines) < capacity
        self.indexes_by_number = {row.number: i for i, row in enumerate(lines)}
        page._playback.update_timings()
        marked = set(self.marked_lines)
        page.transcript.rows.clear()
        items = []
        for text, row in zip(page._layout.line_texts(previous_at), lines, strict=True):
            item = QStandardItem(text)
            items.append(item)
            item.setData(row.number, Qt.ItemDataRole.UserRole)
            if row.number in marked:
                item.setData(True, Qt.ItemDataRole.UserRole + 1)
            if row.number == page._playback.playing_line:
                item.setData(True, PLAYING_LINE_ROLE)
                page._playback.set_playing_word(item, row.number)
            if row.has_edit:
                item.setToolTip(_tr("Line as heard: {line}").format(line=row.original))
        page.transcript.rows.invisibleRootItem().appendRows(items)
        page.transcript.replace_page(self.indexes_by_number)
        self.register_bookmarks()

    def register_bookmarks(self) -> None:
        """Attach bookmark models and edited-copy markers to the loaded slice."""
        page = self._page
        if page._learner is None:
            return
        from polyglotic_desktop.ui_next.save_strip_hosts import archive_bookmarks

        self.bookmarked_rows = archive_bookmarks(page)
        for index, row in enumerate(self.lines):
            sentence = self.bookmarked_rows.get(self.ref_for_number(row.number))
            if sentence is not None:
                page.transcript.bookmark(row, sentence, page._learner)
            copy_edited = sentence is not None and sentence.edited and not row.has_edit
            item = page.transcript.item(index)
            if item is not None and bool(item.data(EDITED_COPY_ROLE)) != copy_edited:
                item.setData(copy_edited, EDITED_COPY_ROLE)
                page._playback.paint_line(item, row.number)

    def _try_open_editor(self, event: QKeyEvent) -> bool:
        if (
            event.key() == Qt.Key.Key_E
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
            and not isinstance(QApplication.focusWidget(), TYPING)
        ):
            self._page._editing.open_editor()
            event.accept()
            return True
        return False

    def _try_toggle_space(
        self, event: QKeyEvent, *, block_buttons: bool = False
    ) -> bool:
        del block_buttons
        blocked: tuple[type, ...] = (*TYPING, QComboBox)
        if (
            event.key() == Qt.Key.Key_Space
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
            and not event.isAutoRepeat()
            and not isinstance(QApplication.focusWidget(), blocked)
            and self._page.toggle_playback()
        ):
            event.accept()
            return True
        return False

    def handle_event_filter(
        self,
        watched: QObject,
        event: QEvent,
        fallback: Callable[[QObject, QEvent], bool],
    ) -> bool:
        """Handle editor keys, guarded E shortcut, and transcript edge paging."""
        page = self._page
        if (
            watched in page._editing.editor_widgets
            and isinstance(event, QKeyEvent)
            and event.type() == QEvent.Type.KeyPress
        ):
            if event.key() == Qt.Key.Key_Escape:
                page._editing.cancel_edit()
                event.accept()
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
                if mods == Qt.KeyboardModifier.ControlModifier:
                    page._editing.save_edit()
                    event.accept()
                    return True
            return fallback(watched, event)
        if watched in (page.saved, page.new_words, page.unknown_words):
            if isinstance(event, QKeyEvent) and event.type() == QEvent.Type.KeyPress:
                if page.playback is not None and page.playback.handle_arrow_key(event):
                    return True
                focused = QApplication.focusWidget()
                if (
                    event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                    and (event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier)
                    == Qt.KeyboardModifier.NoModifier
                    and not (
                        isinstance(focused, (TYPING, QAbstractButton))
                        and watched.isAncestorOf(focused)
                    )
                    and (item := watched.currentItem()) is not None
                    and bool(item.flags() & Qt.ItemFlag.ItemIsEnabled)
                ):
                    # Cocoa uses Return to edit a list item rather than
                    # activating it; emit itemActivated once on every OS.
                    watched.itemActivated.emit(item)
                    event.accept()
                    return True
                if self._try_toggle_space(event, block_buttons=True):
                    return True
            return fallback(watched, event)
        if (
            watched is getattr(page.playback, "play", None)
            and isinstance(event, QKeyEvent)
            and event.type() == QEvent.Type.KeyPress
            and self._try_toggle_space(event)
        ):
            return True
        if watched is not page.transcript or page._layout.navigating_line:
            return fallback(watched, event)
        direction = 0
        if isinstance(event, QKeyEvent) and event.type() == QEvent.Type.KeyPress:
            if page.playback is not None and page.playback.handle_arrow_key(event):
                return True
            if self._try_toggle_space(event) or self._try_open_editor(event):
                return True
            if event.key() == Qt.Key.Key_End and self.lines:
                return self.open_at_line(self.lines[-1].number)
            if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_PageUp):
                direction = -1
            elif event.key() in (Qt.Key.Key_Down, Qt.Key.Key_PageDown):
                direction = 1
        elif isinstance(event, QWheelEvent) and not (
            event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            delta = event.pixelDelta().y() or event.angleDelta().y()
            direction = (delta < 0) - (delta > 0)
        bar = page.transcript.verticalScrollBar()
        if direction < 0 and bar.value() == bar.minimum() and self.page_back():
            return True
        if direction > 0 and bar.value() == bar.maximum() and self.page_forward():
            return True
        return fallback(watched, event)

    def handle_key_press(
        self, event: QKeyEvent, fallback: Callable[[QKeyEvent], None]
    ) -> None:
        """Handle Space play/pause, arrow seeking, and E edit at the page level."""
        page = self._page
        if page.playback is not None and page.playback.handle_arrow_key(event):
            return
        if self._try_toggle_space(event, block_buttons=True) or self._try_open_editor(
            event
        ):
            return
        fallback(event)

    def load_adjacent_at_edge(self, value: int) -> None:
        """Load the previous or next slice when the scrollbar reaches either edge."""
        if self._page._layout.navigating_line:
            return
        bar = self._page.transcript.verticalScrollBar()
        if value == bar.minimum():
            self.page_back()
        elif value == bar.maximum():
            self.page_forward()

    def page_forward(self) -> bool:
        """Load the next archive slice after the current bottom line."""
        page = self._page
        if not self.lines:
            return False
        lines = page._reader.lines_after(
            page.header.id, self.lines[-1].number, limit=page.WINDOW_LINES
        )
        if not lines:
            return False
        bar = page.transcript.verticalScrollBar()
        with QSignalBlocker(bar):
            self.replace_window(lines, previous_at=self.lines[-1].at)
            page.transcript.doItemsLayout()
            bar.setValue(0)
        return True

    def page_back(self) -> bool:
        """Load the previous archive slice before the current top line."""
        page = self._page
        if not self.lines:
            return False
        lines = page._reader.lines_before(
            page.header.id,
            self.lines[0].number,
            limit=min(page.WINDOW_LINES, page.LAYOUT_BATCH),
        )
        if not lines:
            return False
        predecessor = page._reader.lines_before(
            page.header.id, lines[0].number, limit=1
        )
        bar = page.transcript.verticalScrollBar()
        with QSignalBlocker(bar):
            self.replace_window(
                lines, previous_at=predecessor[0].at if predecessor else None
            )
            page.transcript.doItemsLayout()
            self.window_complete = False
            last = page.transcript.item(len(lines) - 1)
            assert last is not None
            page.transcript.setCurrentItem(last)
            page.transcript.scrollToItem(last)
            bar.setValue(bar.maximum())
        return True

    def saved_numbers(self, sentences: Iterable[SavedSentence]) -> tuple[int, ...]:
        """Return deduplicated line numbers carrying saved sentences or marks."""
        numbers = (
            number
            for sentence in sentences
            if (number := self.sentence_number(sentence)) is not None
        )
        return tuple(dict.fromkeys((*numbers, *(mark.line for mark in self.marks))))

    def refresh_saved_marks(self) -> None:
        """Re-read saved lines after a save/unsave and repaint their edge marks."""
        page = self._page
        if self.saved_sentences_for is not None:
            members = (
                page._group.members if page._group is not None else (page.header.id,)
            )
            sentences = {
                sentence.id: sentence
                for member in members
                for sentence in self.saved_sentences_for(member)
            }
            removed = self.sentences.keys() - sentences.keys()
            for sentence_id in removed:
                card = self.saved_cards.pop(sentence_id, None)
                if card is not None:
                    page.saved.takeItem(page.saved.row(card))
            self.marks = [
                mark
                for mark in self.marks
                if mark.kind != "sentence" or mark.saved_id not in removed
            ]
            self.sentences = sentences
        for sentence in self.sentences.values():
            self.add_saved(
                two_line(sentence.original, sentence.translation),
                self.sentence_number(sentence),
                sentence.id,
            )
        page._saved_rail.sync_saved_visibility()
        page.saved_tab.setText(page._saved_tab_text(page.saved.count()))
        page._layout.sync_review_counts()
        marked = self.saved_numbers(self.sentences.values())
        marked_set = set(marked)
        for number, index in self.indexes_by_number.items():
            item = page.transcript.item(index)
            assert item is not None
            was_marked = bool(item.data(Qt.ItemDataRole.UserRole + 1))
            is_marked = number in marked_set
            if was_marked == is_marked:
                continue
            item.setData(is_marked, Qt.ItemDataRole.UserRole + 1)
        self.marked_lines = marked
        page._playback.sync_saved_markers()
        page.transcript.refresh_bookmarks()
        self.register_bookmarks()
        page.transcript.update()

    def step_saved(self, direction: int) -> None:
        """Step to the previous/next saved line, wrapping at either end."""
        if not self.marked_lines:
            return
        current = self._page.transcript.currentItem()
        number = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        try:
            at = self.marked_lines.index(number)
        except ValueError:
            at = -1 if direction > 0 else 0
        self.open_at_line(self.marked_lines[(at + direction) % len(self.marked_lines)])

    def show_find(self) -> None:
        """Reveal the transcript pane if needed and focus the search input."""
        page = self._page
        if not page._layout.split_review() and page._layout.saved_open:
            page._layout.show_tab(False)
        page.find_box.setFocus()

    def set_find_count(self, count: int, row: SessionLine | None, query: str) -> None:
        """Render the match count and optional as-heard-only qualifier."""
        label = _trn("%Ln line(s)", count)
        if row is not None and as_heard_only_match(row, query):
            label += " · " + _tr("in the line as heard")
        self._page.count.setText(label)
        self._page.count.setVisible(bool(query))

    def _show_find_hit(self, number: int | None, count: int, query: str) -> None:
        row = (
            self.line(number)
            if number is not None and self.open_at_line(number)
            else None
        )
        self.set_find_count(count, row, query)

    def find(self, query: str) -> None:
        """Search the session archive for ``query`` and jump to the first match."""
        page = self._page
        page.transcript.find_pattern(query)
        count, first = (
            page._reader.find_session_lines(page.header.id, query)
            if query
            else (0, None)
        )
        self.find_query, self.find_count, self.found_key = query, count, first
        self._show_find_hit(first, count, query)

    def find_next(self) -> None:
        """Advance to the next match for the active search query."""
        if self.found_key is None:
            return
        page = self._page
        found = page._reader.find_next_session_line(
            page.header.id, self.find_query, after=self.found_key
        )
        if found is None:
            _, found = page._reader.find_session_lines(page.header.id, self.find_query)
        if found is not None:
            self.found_key = found
            self._show_find_hit(found, self.find_count, self.find_query)
