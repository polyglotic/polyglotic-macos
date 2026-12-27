"""The shared caption canvas backed by one bounded page of archived lines."""

from __future__ import annotations

import re
import weakref
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from functools import lru_cache
from typing import overload

from PySide6.QtCore import QItemSelectionModel, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QMouseEvent, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QAbstractItemView, QScrollBar

from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import CaptionRow, RowKind
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.history import SessionLine
from polyglotic_desktop.ui_next.archive_presentation import (
    PLAYING_LINE_ROLE,
    PLAYING_WORD_ROLE,
    ArchivePresentation,
)
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.transcript_canvas import PAD, CaptionLineCanvas
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Line
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.views.scroll import Anchor, Placed, Scroll
from polyglotic_desktop.ui_next.views.sentences import forget_unsaved


class ArchiveLines(Sequence[Line]):
    def __init__(self, line_at: Callable[[int], Line]) -> None:
        self.length = 0
        self.line_at = lru_cache(maxsize=160)(line_at)

    def __len__(self) -> int:
        return self.length

    @overload
    def __getitem__(self, index: int) -> Line: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[Line]: ...

    def __getitem__(self, index: int | slice) -> Line | Sequence[Line]:
        if isinstance(index, slice):
            return [self.line_at(row) for row in range(*index.indices(self.length))]
        if index < 0:
            index += self.length
        if not 0 <= index < self.length:
            raise IndexError(index)
        return self.line_at(index)


class ArchiveTranscript:
    def __init__(self, line_at: Callable[[int], Line]) -> None:
        self.lines = ArchiveLines(line_at)
        self.captions = CaptionLines((), None, keep=0)
        self.scroll = Scroll()
        self.scroll.sticky = True
        self.revision = 0
        self.search_pattern: re.Pattern[str] | None = None

    @property
    def text_size(self) -> float:
        return style.text_scale()

    def go_live(self) -> None:
        self.scroll.follow()


class ArchiveList(CaptionLineCanvas[ArchiveTranscript]):
    """Archive selection and paging on the same surface as live captions."""

    edge_reached = Signal(int)

    def __init__(
        self,
        row_at: Callable[[int], tuple[SessionLine, str, bool] | None],
        source_label: Callable[[int], str],
        presentation: ArchivePresentation | None,
        learner: Learner | None,
        look: CaptionLook | None,
        local_time: Callable[[str], datetime],
        *,
        grouped: bool,
        source_color: Callable[[int], str] | None = None,
    ) -> None:
        self_ref = weakref.ref(self)

        def _line_at_weak(index: int) -> Line:
            if (owner := self_ref()) is None:
                raise RuntimeError("ArchiveList destroyed")
            return owner._line_at(index)

        self.archive_view = ArchiveTranscript(_line_at_weak)
        super().__init__(self.archive_view, learner=learner, look=look)
        self._state.hover_pause_enabled = False
        self._paint.glides = False
        self._row_at = row_at
        self._local_time = local_time
        self._grouped = grouped
        self._source_label = source_label
        self._source_color = source_color or (lambda _index: "")
        self._presentation = presentation
        if presentation is not None:
            self.engine = presentation.layout
        self.rows = QStandardItemModel(self)
        self.selection = QItemSelectionModel(self.rows, self)
        self.line_clicked.connect(self._select_key)
        self.bar.valueChanged.connect(self._bar_changed)
        self._rows_by_key: dict[int, int] = {}

    def _line_at(self, index: int) -> Line:
        found = self._row_at(index)
        assert found is not None
        row, clock, as_heard = found
        line = (
            self._presentation.line(row, clock, as_heard)
            if self._presentation
            else None
        )
        label = self._source_label(index)
        label_color = self._source_color(index)
        caption_id = CaptionId(str(row.number))
        if line is not None:
            return replace(
                line, label=label, label_color=label_color, caption_id=caption_id
            )
        language = Language(row.spoken_language) if row.spoken_language else None
        original = (
            row.original
            if as_heard
            else row.edited_original or row.edited or row.original
        )
        translation = row.translation if as_heard else row.corrected_translation
        rows = [CaptionRow(original, RowKind.ORIGINAL, language, 0, True, ())]
        if translation:
            rows.append(
                CaptionRow(translation, RowKind.TRANSLATION, None, 0, False, ())
            )
        return Line(
            row.number,
            SourceId(row.source_id),
            row.by_you,
            tuple(rows),
            False,
            False,
            datetime.fromisoformat(row.at),
            caption_id=caption_id,
            label=label,
            label_color=label_color,
            heard=(language,) if language is not None else (),
        )

    def _heading_time(self, at: datetime) -> datetime:
        return self._local_time(at.isoformat())

    def _show_you(self, line: Line) -> bool:
        return super()._show_you(line) and not self._grouped

    def _align_top(self) -> bool:
        return True

    def _placed(self) -> list[Placed[Line]]:
        placed = super()._placed()
        if placed and placed[0].top > 0:
            top = placed[0].top
            return [replace(row, top=row.top - top) for row in placed]
        return placed

    def replace_page(self, rows_by_key: dict[int, int]) -> None:
        self._rows_by_key = rows_by_key
        self.archive_view.lines.length = len(rows_by_key)
        self.focused_line = None
        self.anchor = self.head = None
        self.hovered = self._input.hovered_link = self.hovered_line = None
        self.invalidate_lines()
        self.go_to_oldest()

    def bookmark(
        self, row: SessionLine, sentence: SavedSentence, learner: Learner
    ) -> None:
        key = (SourceId(row.source_id), CaptionId(str(row.number)))
        if key in self._saved_occurrences:
            return
        owner = learner.of(row.spoken_language or None)
        for vocabulary in dict.fromkeys((owner.vocabulary, learner.vocabulary)):
            if vocabulary.sentence(sentence.id) is not None:
                self._saved_occurrences[key] = (vocabulary, sentence.id)
                break

    def refresh_bookmarks(self) -> None:
        forget_unsaved(self._saved_occurrences)
        self._actions.place_line_actions()

    def find_pattern(self, query: str) -> None:
        self.archive_view.search_pattern = (
            re.compile(re.escape(query), re.IGNORECASE) if query else None
        )
        self.update()

    def invalidate_lines(self) -> None:
        self.archive_view.lines.line_at.cache_clear()
        self.archive_view.revision += 1
        self.update()

    def set_presentation(
        self, presentation: ArchivePresentation | None, look: CaptionLook
    ) -> None:
        """Apply updated presentation and word-link settings to this archive view."""
        self._presentation = presentation
        self.set_look(look)
        if presentation is not None:
            self.engine = presentation.layout
        self.invalidate_lines()

    def _bar_changed(self, value: int) -> None:
        if not self._state.syncing:
            self.edge_reached.emit(value)

    def verticalScrollBar(self) -> QScrollBar:
        return self.bar

    def viewport(self) -> ArchiveList:
        return self

    def count(self) -> int:
        return self.rows.rowCount()

    def item(self, row: int) -> QStandardItem:
        return self.rows.item(row)

    def currentRow(self) -> int:
        return self.selection.currentIndex().row()

    def currentItem(self) -> QStandardItem:
        return self.rows.itemFromIndex(self.selection.currentIndex())

    def _select_key(self, key: int) -> None:
        row = self._rows_by_key.get(key)
        if row is not None:
            self.setCurrentRow(row)

    def setCurrentRow(self, row: int) -> None:
        self.selection.setCurrentIndex(
            self.rows.index(row, 0), QItemSelectionModel.SelectionFlag.ClearAndSelect
        )
        self.focused_line = (
            self.archive_view.lines[row].key if 0 <= row < self.count() else None
        )
        self.update()

    def setCurrentItem(self, item: QStandardItem) -> None:
        self.setCurrentRow(item.row())

    def line_at(self, y: float) -> Line | None:
        for row in self._placed():
            if (
                row.top + PAD
                <= y
                < row.top + PAD + self._height(row.line) + self._gap()
            ):
                return row.line
        return None

    def visualItemRect(self, item: QStandardItem) -> QRect:
        key = item.data(Qt.ItemDataRole.UserRole)
        for current in self._placed():
            if current.line.key == key:
                rect = QRectF(
                    PAD, PAD + current.top, self._width(), self._height(current.line)
                )
                return rect.toAlignedRect()
        return QRect()

    def time_rect(self, item: QStandardItem) -> QRect:
        """Return the clickable timestamp rect in ``item``'s heading."""
        key = item.data(Qt.ItemDataRole.UserRole)
        for current in self._placed():
            if current.line.key == key:
                heading = self._paint.heading(current.line)
                text_line = heading.layout.lineAt(0)
                time_len = len(self._heading_stamp(current.line.started_at))
                cursor_pos = text_line.cursorToX(time_len)
                width = (
                    float(cursor_pos[0])
                    if isinstance(cursor_pos, tuple)
                    else float(cursor_pos)  # type: ignore[arg-type]
                )
                return QRectF(
                    PAD, PAD + current.top, width, heading.height
                ).toAlignedRect()
        return QRect()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        super().mouseMoveEvent(event)
        if self._state.hover_suppressed or self.recorded_listen is None:
            return
        pos = event.position()
        line = self.line_at(pos.y())
        if line is None:
            return
        row = self._rows_by_key.get(line.key)
        item = self.item(row) if row is not None else None
        if item is not None and self.time_rect(item).contains(pos.toPoint()):
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def scrollToItem(
        self,
        item: QStandardItem,
        hint: QAbstractItemView.ScrollHint = QAbstractItemView.ScrollHint.EnsureVisible,
    ) -> None:
        key = item.data(Qt.ItemDataRole.UserRole)
        if hint == QAbstractItemView.ScrollHint.PositionAtCenter:
            self.show_line(key, anchor=0.5)
        else:
            rect = self.visualItemRect(item)
            if rect.isEmpty() or not self.rect().contains(rect):
                self.archive_view.scroll.anchor = Anchor(key, 0.0)
                self.update()

    def doItemsLayout(self) -> None:
        self._state.sync_bar(self.lines, self._placed())
        self.update()

    def scrollToTop(self) -> None:
        self.go_to_oldest()

    def _words_said_now(self, line: Line) -> list[Words] | None:
        """Read playback from the timed History row wherever it is painted."""
        row = self._rows_by_key.get(line.key)
        item = self.item(row) if row is not None else None
        if item is None:
            return None
        span = item.data(PLAYING_WORD_ROLE)
        if span:
            return (
                self._presentation.playing_words(line, span)
                if self._presentation is not None
                else [Words(RowKind.ORIGINAL, 0, *span)]
            )
        if item.data(PLAYING_LINE_ROLE) and line.rows and line.rows[0].text:
            return [Words(RowKind.ORIGINAL, 0, 0, len(line.rows[0].text))]
        return None

    def is_bookmarked(self, line: Line) -> bool:
        row = self._rows_by_key.get(line.key)
        item = self.item(row) if row is not None else None
        return bool(
            item is not None and item.data(Qt.ItemDataRole.UserRole + 1)
        ) or super().is_bookmarked(line)

    def _listening(self, line: Line) -> bool:
        row = self._rows_by_key.get(line.key)
        item = self.item(row) if row is not None else None
        return bool(
            item is not None and item.data(PLAYING_LINE_ROLE)
        ) or super()._listening(line)
