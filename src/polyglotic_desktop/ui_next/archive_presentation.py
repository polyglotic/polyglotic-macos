"""Display the word links and known reading languages in a kept caption."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from functools import lru_cache
from math import ceil

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QListWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
)

from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import (
    CaptionRow,
    LinkDetail,
    LinkedWords,
    RowKind,
    WordLinks,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.ports.history import SessionLine
from polyglotic_desktop.ui_next import reading_lines, style
from polyglotic_desktop.ui_next.caption_layout import (
    LINK_GAP_PX,
    LINK_PX,
    CaptionLayout,
    Ink,
    LaidLine,
)
from polyglotic_desktop.ui_next.caption_marks import CaptionMarks, Panel
from polyglotic_desktop.ui_next.transcript_window import TranscriptColors, _style_for
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.lookup import Learner


def _span(value: object, limit: int) -> tuple[int, int] | None:
    if isinstance(value, list) and len(value) == 2:
        start, end = value
        if type(start) is int and type(end) is int and 0 <= start < end <= limit:
            return start, end
    return None


def _links(
    row: SessionLine, detail: LinkDetail
) -> tuple[tuple[LinkedWords, ...], tuple[LinkedWords, ...]]:
    try:
        entries = json.loads(row.links_json)
    except (TypeError, ValueError, RecursionError):
        return (), ()
    if not isinstance(entries, list):
        return (), ()
    original, translation = [], []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        a = _span(entry.get("original"), len(row.original))
        b = _span(entry.get("translation"), len(row.translation))
        key = entry.get("key", True)
        if a is None or b is None or type(key) is not bool:
            continue
        if key or detail is LinkDetail.MOST:
            original.append(LinkedWords(*a, index, key))
            translation.append(LinkedWords(*b, index, key))
    return tuple(original), tuple(translation)


class ArchivePresentation:
    def __init__(
        self, look: CaptionLook, learner: Learner | None, colors: TranscriptColors
    ) -> None:
        self.detail = look.link_detail
        self.links = look.word_links in (WordLinks.COLOURS, WordLinks.ARROWS) and (
            look.word_link_coverage is not LinkChoice.OFF
        )
        self.read_languages = look.reading_lines if learner is not None else ()
        readings = (
            reading_lines.source_of(
                learner, look.reading_past, look.respelling_past, look.japanese_reading
            )
            if learner is not None and self.read_languages
            else None
        )
        self.layout = CaptionLayout(
            replace(
                _style_for(look),
                link_room=self.links,
                arrows=self.links and look.word_links is WordLinks.ARROWS,
                link_px=LINK_PX[look.link_line],
                link_gap=LINK_GAP_PX[look.link_gap],
            ),
            lines_kept=120,
            readings=readings,
        )
        self.marks = CaptionMarks(learner)
        self.marks.set_look(
            look.word_links,
            Panel(colors.background, colors.text, colors.translation),
            coverage=look.word_link_coverage,
        )
        self.ink = Ink(
            QColor(colors.text),
            QColor(colors.translation),
            QColor(colors.faint),
            panel=colors.background,
            said_in_link_colours=look.said_in_link_colours,
            translation_in_link_colours=look.translation_in_link_colours,
        )
        self.line = lru_cache(maxsize=160)(self._line)

    def _line(self, row: SessionLine, clock: str, as_heard: bool) -> Line | None:
        if not as_heard and (
            row.edited_original or row.edited or row.edited_translation
        ):
            return None
        original, translation = _links(row, self.detail) if self.links else ((), ())
        language = Language(row.spoken_language) if row.spoken_language else None
        if (
            not original
            and reading_lines.language_of(language) not in self.read_languages
        ):
            return None
        rows = [CaptionRow(row.original, RowKind.ORIGINAL, language, 0, True, original)]
        if row.translation:
            rows.append(
                CaptionRow(
                    row.translation, RowKind.TRANSLATION, None, 0, False, translation
                )
            )
        return Line(
            row.number,
            SourceId(row.source_id),
            row.by_you,
            tuple(rows),
            False,
            False,
            datetime.fromisoformat(row.at),
            label=clock,
            heard=(language,) if language is not None else (),
        )


PLAYING_LINE_ROLE = Qt.ItemDataRole.UserRole + 2
EDITED_COPY_ROLE = Qt.ItemDataRole.UserRole + 3


class ArchiveLineDelegate(QStyledItemDelegate):
    """Paint a kept row, retaining the list's selection and navigation."""

    def __init__(
        self,
        view: QListWidget,
        row_at: Callable[[int], tuple[SessionLine, str, bool] | None],
        presentation: ArchivePresentation | None,
    ) -> None:
        super().__init__(view)
        self.view = view
        self.row_at = row_at
        self.presentation = presentation

    def _laid(
        self, index: QModelIndex | QPersistentModelIndex
    ) -> tuple[Line, LaidLine] | None:
        if self.presentation is None or index.data(EDITED_COPY_ROLE):
            return None
        row = self.row_at(index.row())
        if row is None:
            return None
        line = self.presentation.line(*row)
        if line is None:
            return None
        width = max(1, self.view.viewport().width() - 32)
        return line, self.presentation.layout.laid(line, width, style.text_scale())

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        found = self._laid(index)
        if found is None:
            return super().sizeHint(option, index)
        return QSize(1, ceil(found[1].height) + 10)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        if index.data(PLAYING_LINE_ROLE):
            marker = QColor(style.current()["NAV_HOME"])
            fill = QColor(marker)
            fill.setAlphaF(style.SIDEBAR_PILL_ALPHA)
            painter.fillRect(option.rect, fill)
            painter.fillRect(
                QRect(option.rect.x(), option.rect.y(), 3, option.rect.height()), marker
            )
        found = self._laid(index)
        if found is None:
            super().paint(painter, option, index)
        else:
            assert self.presentation is not None
            base = QStyleOptionViewItem(option)
            self.initStyleOption(base, index)
            base.text = ""
            self.view.style().drawControl(
                QStyle.ControlElement.CE_ItemViewItem, base, painter, self.view
            )
            painter.save()
            painter.setClipRect(option.rect, Qt.ClipOperation.IntersectClip)
            self.presentation.layout.paint(
                painter,
                *found,
                QPointF(option.rect.x() + 8, option.rect.y() + 5),
                self.presentation.ink,
                self.presentation.marks,
            )
            painter.restore()
        if not index.data(Qt.ItemDataRole.UserRole + 1):
            return
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(option.palette.text())
        painter.drawEllipse(
            option.rect.right() - 12, option.rect.center().y() - 3, 6, 6
        )
        painter.restore()
