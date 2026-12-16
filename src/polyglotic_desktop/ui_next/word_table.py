"""A list of words as a table (Words, polyglotic-hq project 109's section
7): one painted row per word - the headword over its reading, the short
meaning over the row's details, and the row's actions as buttons -
as tall as its rows, so the page scrolls and never the table. A row's
text is looked up when it first shows (`views.words.WordRows`), so a long
list costs no more to open than a short one. Painted at paint time in the
window's theme (`style.current()`), the text elided to its cell.

Click a word (or its meaning) to look it up, an action to do it; with the
keyboard, the arrows move between cells and Enter or Space does what a
click would. What's clicked is said (`acted`); the page does it.

**Several words at once** (polyglotic-hq 342; the user, 2026-11-15:
"should be a faster way to multiselect known words"): Shift-click a second
row to pick every row between it and the last one clicked, Ctrl-click to
add or take away one - neither does the cell's action; with the keyboard,
Shift and the arrows, Ctrl+Space and Ctrl+A; Esc lets them go. The rows
picked are shaded, and with two or more the page shows a `SelectionBar`
with what can be done to them all.
"""

from dataclasses import dataclass
from enum import StrEnum

from PySide6.QtCore import (
    QAbstractTableModel,
    QEvent,
    QItemSelection,
    QModelIndex,
    QPersistentModelIndex,
    QRect,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFocusEvent,
    QFont,
    QFontMetrics,
    QHelpEvent,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QToolTip,
    QWidget,
)

from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.core.shared.genders import gender_tag
from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.ui_next import fonts, list_keys, style
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.glyphs import paint as paint_glyph
from polyglotic_desktop.ui_next.language_tags import (
    details_row_height,
    paint_details_with_tag,
    pill_font,
)
from polyglotic_desktop.ui_next.line_actions import (
    LocalKeys,
    edited_mark,
    more_actions_text,
)
from polyglotic_desktop.ui_next.views.tone import SAVED_WORD_INK
from polyglotic_desktop.ui_next.views.words import MultiWordRows, WordText

ROW = 46
"""A word's row: the headword over its reading. This and the widths below
are at 100 % text size: each grows with the text (`style.px`)."""
WORD_WIDTH = 150
NARROW_WORD_WIDTH = 116
WIDE_TABLE = 600
LEAST_MEANING = 56
LEAST_WORD = 72
ACTION_WIDTH = 48
"""The icon columns stay fixed. At narrow widths the headword yields
space to the meaning until it reaches LEAST_WORD (354)."""
ACTION_GLYPH_PX = tunable(
    "saved_word_action_icon_px",
    16,
    "px",
    (12, 32),
    source="2884 saved word actions: readable beside two lines of text",
)
HEADWORD_PX = 17
CJK_FAMILIES = [
    "Microsoft YaHei UI",
    "Microsoft YaHei",
    *fonts.also("zh"),
    *style.UI_FAMILIES,
]
PAD = 10
# word_table.selection_row_repaint_limit: rows, 8..128. Above 32 changed rows
# a single viewport repaint beats per-row region unions.
SELECTION_ROW_REPAINT_LIMIT = 32


def _tr(text: str) -> str:
    return QApplication.translate("Words", text)


def _trn(text: str, n: int) -> str:
    """A count's text in the language's form for `n` (decision 0034)."""
    return QApplication.translate("Words", text, None, n)


def _known_button() -> str:
    """The Known column's button - not the status "Known": in Chinese one
    is "认识" (mark it), the other "已认识" (it is)."""
    return QApplication.translate("Words", "Known", "a button: mark the word known")


class Column(StrEnum):
    """What a column of a word table shows - or does, when clicked."""

    WORD = "word"  # the headword over its reading
    MEANING = "meaning"  # the short meaning over the row's details
    SAVE = "save"  # Save / Unsave bookmark toggle
    KNOWN = "known"  # Known toggle tick
    MORE = "more"  # more word actions


ROOT = QModelIndex()
"""A table's rows have no parent: the model's root."""

ACTIONS = (Column.SAVE, Column.KNOWN, Column.MORE)


@dataclass(frozen=True, slots=True)
class Item:
    """One row of a word table."""

    entry_id: EntryId
    details: str
    language: str
    note: str = ""
    saved: bool = False
    known: bool = False
    language_tag: str = ""


def note_mark() -> str:
    """Short closed-row indicator pill showing a saved word carries a note."""
    #: Short indicator pill on a closed Words row showing the word has a learner note
    return _tr("note")


class WordModel(QAbstractTableModel):
    """A word table's rows. The text of each is the dictionary's, looked up
    when the row is first painted (`WordRows`)."""

    columns = tuple(Column)

    def __init__(self, rows: MultiWordRows) -> None:
        super().__init__()
        self.words = rows
        self.items: list[Item] = []

    def set_items(self, items: list[Item]) -> None:
        self.beginResetModel()
        self.items = items
        self.endResetModel()

    def refresh_items(self, items: list[Item]) -> bool:
        """Update the existing rows after the table verifies their order and IDs.

        Emits ``dataChanged`` only across the narrow range of modified rows when
        individual rows differ, or once for the list when unchanged so callers
        re-read cached dictionary text without resetting the model.
        """
        previous = self.items
        self.items = items
        if not items:
            return False
        if items == previous:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(items) - 1, len(self.columns) - 1),
            )
            return False
        first = next(
            (
                i
                for i, (old, new) in enumerate(zip(previous, items, strict=True))
                if old != new
            ),
            0,
        )
        last = next(
            (
                i
                for i in range(len(items) - 1, first - 1, -1)
                if previous[i] != items[i]
            ),
            first,
        )
        self.dataChanged.emit(
            self.index(first, 0),
            self.index(last, len(self.columns) - 1),
        )
        return True

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = ROOT) -> int:
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = ROOT) -> int:
        return 0 if parent.isValid() else len(self.columns)

    def column(self, index: QModelIndex | QPersistentModelIndex) -> Column:
        return self.columns[index.column()]

    def text(self, index: QModelIndex | QPersistentModelIndex) -> WordText | None:
        item = self.items[index.row()]
        return self.words.text_for(item.language, item.entry_id)

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = 0) -> object:
        if not index.isValid():
            return None
        if role in (
            Qt.ItemDataRole.DisplayRole,
            Qt.ItemDataRole.AccessibleTextRole,
        ):
            return self.shown(index)
        if role == Qt.ItemDataRole.ToolTipRole:
            return self.shown(index) if self.column(index) in ACTIONS else ""
        return None

    def shown(self, index: QModelIndex | QPersistentModelIndex) -> str:
        """What a cell says: its words, or its action's."""
        item = self.items[index.row()]
        column = self.column(index)
        if column is Column.WORD:
            text = self.text(index)
            return text.headword if text else ""
        if column is Column.MEANING:
            text = self.text(index)
            meaning = text.meaning if text else ""
            return f"{meaning}\n{note_mark()}" if item.note else meaning
        if column is Column.SAVE:
            return _tr("Remove") if item.saved else _tr("Save")
        if column is Column.KNOWN:
            return _tr("Mark unknown") if item.known else _known_button()
        return more_actions_text()


def _font(base: QFont, px: int, families: list[str] | None = None) -> QFont:
    font = QFont(base)
    font.setPixelSize(style.px(px))  # at Windows' text size
    if families:
        font.setFamilies(families)
    return font


def word_subline(language: str, text: WordText) -> str:
    """The dim secondary line under a word's headword in WordTable."""
    if not text.genders:
        return text.reading
    tag = gender_tag(language, text.genders)
    return f"{tag} · {text.reading}" if tag and text.reading else tag or text.reading


class WordDelegate(QStyledItemDelegate):
    """Paints a word table's cells in the window's theme, at paint time:
    text elided to its cell, an action as a quiet button."""

    def __init__(self, table: "WordTable") -> None:
        super().__init__(table)
        self.table = table
        self._style_key: tuple[object, float, str] | None = None
        self._paint_cache: tuple[object, ...] = ()

    def _resources(
        self,
    ) -> tuple[
        style.Theme,
        QFont,
        QFontMetrics,
        QFont,
        QFontMetrics,
        QFont,
        QFontMetrics,
        QFont,
        QFontMetrics,
        QFont,
        dict[str, QColor],
    ]:
        theme = style.current()
        scale = style.text_scale()
        base = self.table.font()
        key = (theme, scale, base.key())
        if key != self._style_key:
            headword = _font(base, HEADWORD_PX)
            cjk_headword = _font(base, HEADWORD_PX, CJK_FAMILIES)
            reading = _font(base, 12)
            meaning = _font(base, 13)
            tag = pill_font(base)
            shade = QColor(theme["ACCENT"])
            shade.setAlphaF(0.18)
            colors = {
                "TEXT": QColor(theme["TEXT"]),
                "TEXT_DIM": QColor(theme["TEXT_DIM"]),
                "FOCUS": QColor(theme["FOCUS"]),
                "BORDER": QColor(theme["BORDER"]),
                "SURFACE": QColor(theme["SURFACE"]),
                "SURFACE_2": QColor(theme["SURFACE_2"]),
                "SURFACE_3": QColor(theme["SURFACE_3"]),
                "ACCENT": QColor(theme["ACCENT"]),
                "SAVED_WORD_INK": QColor(SAVED_WORD_INK),
                "SHADE": shade,
            }
            self._paint_cache = (
                theme,
                headword,
                QFontMetrics(headword),
                cjk_headword,
                QFontMetrics(cjk_headword),
                reading,
                QFontMetrics(reading),
                meaning,
                QFontMetrics(meaning),
                tag,
                colors,
            )
            self._style_key = key
        return self._paint_cache  # type: ignore[return-value]

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        return QSize(style.px(WORD_WIDTH), style.px(ROW))

    def helpEvent(
        self,
        event: QHelpEvent,
        view: QAbstractItemView,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        if (
            event.type() == QEvent.Type.ToolTip
            and index.isValid()
            and self.table.words.column(index) is Column.MEANING
        ):
            item = self.table.words.items[index.row()]
            text = self.table.words.text(index)
            meaning = text.meaning if text else ""
            room = max(0, option.rect.adjusted(PAD, 4, -PAD, -4).width())
            metrics = self._resources()[8]
            parts: list[str] = []
            if item.note:
                parts.append(f"{item.note}  {edited_mark()}")
            if meaning and metrics.horizontalAdvance(meaning) > room:
                parts.append(meaning)
            if parts:
                QToolTip.showText(event.globalPos(), "\n".join(parts), view)
            else:
                QToolTip.hideText()
            return True
        return super().helpEvent(event, view, option, index)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        model = self.table.words
        rect = QRect(option.rect)
        column = model.column(index)
        item = model.items[index.row()]
        state = option.state
        hovered = bool(state & QStyle.StateFlag.State_MouseOver)
        focused = self.table.hasFocus() and self.table.currentIndex() == index
        res = self._resources()
        colors = res[10]
        painter.save()
        if self.table.row_shaded(index.row()):
            painter.fillRect(rect, colors["SHADE"])
        if column in ACTIONS:
            self._button(painter, rect, column, hovered, focused, item, res[0], colors)
        elif column is Column.WORD:
            self._word(painter, rect, model.text(index), item, hovered, focused, res)
        else:
            text = model.text(index)
            meaning = text.meaning if text else ""
            self._meaning(painter, rect, meaning, item, focused, res)
        painter.restore()

    def _word(
        self,
        painter: QPainter,
        rect: QRect,
        text: WordText | None,
        item: Item,
        hovered: bool,
        focused: bool,
        res: tuple[object, ...],
    ) -> None:
        colors: dict[str, QColor] = res[10]  # type: ignore[assignment]
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        inner = rect.adjusted(2, 3, -4, -3)
        if hovered or focused:
            painter.setPen(colors["FOCUS"] if focused else Qt.PenStyle.NoPen)
            painter.setBrush(colors["SURFACE_2"])
            painter.drawRoundedRect(inner, 6, 6)
        left = inner.left() + 6
        if text is None:
            return
        if item.language == "zh":
            headword, metrics = res[3], res[4]
        else:
            headword, metrics = res[1], res[2]
        width = inner.right() - left - 4
        painter.setFont(headword)  # type: ignore[arg-type]
        painter.setPen(colors["TEXT"])
        top = QRect(left, inner.top() + 1, width, metrics.height())  # type: ignore[attr-defined]
        painter.drawText(
            top,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            metrics.elidedText(text.headword, Qt.TextElideMode.ElideRight, width),  # type: ignore[attr-defined]
        )
        reading, small = res[5], res[6]
        painter.setFont(reading)  # type: ignore[arg-type]
        painter.setPen(colors["TEXT_DIM"])
        subline = word_subline(item.language, text)
        below = QRect(left, top.bottom() + 1, width, small.height())  # type: ignore[attr-defined]
        painter.drawText(
            below,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            small.elidedText(subline, Qt.TextElideMode.ElideRight, width),  # type: ignore[attr-defined]
        )

    def _meaning(
        self,
        painter: QPainter,
        rect: QRect,
        meaning: str,
        item: Item,
        focused: bool,
        res: tuple[object, ...],
    ) -> None:
        theme: style.Theme = res[0]  # type: ignore[assignment]
        colors: dict[str, QColor] = res[10]  # type: ignore[assignment]
        if focused:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(colors["FOCUS"])
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(2, 3, -2, -3), 6, 6)
        inner = rect.adjusted(PAD, 4, -PAD, -4)
        font, metrics = res[7], res[8]
        width = max(0, inner.width())
        details_font = res[5]
        note_pill = note_mark() if item.note else ""
        tag_font = res[9] if (item.language_tag or note_pill) else details_font
        details_h = details_row_height(
            item.details,
            item.language_tag,
            details_font,  # type: ignore[arg-type]
            tag_font,  # type: ignore[arg-type]
            note_pill=note_pill,
        )
        height = metrics.height() + details_h  # type: ignore[attr-defined]
        y = inner.top() + max(0, (inner.height() - height) // 2)
        painter.setFont(font)  # type: ignore[arg-type]
        painter.setPen(colors["TEXT"])
        painter.drawText(
            QRect(inner.left(), y, width, metrics.height()),  # type: ignore[attr-defined]
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            metrics.elidedText(meaning, Qt.TextElideMode.ElideRight, width),  # type: ignore[attr-defined]
        )
        y += metrics.height()  # type: ignore[attr-defined]
        if details_h:
            paint_details_with_tag(
                painter,
                QRect(inner.left(), y, width, details_h),
                item.details,
                item.language,
                item.language_tag,
                details_font,  # type: ignore[arg-type]
                tag_font,  # type: ignore[arg-type]
                theme,
                note_pill=note_pill,
            )

    def _button(
        self,
        painter: QPainter,
        rect: QRect,
        column: Column,
        hovered: bool,
        focused: bool,
        item: Item,
        theme: style.Theme,
        colors: dict[str, QColor],
    ) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        active = False
        ink = colors["TEXT_DIM"]
        if column is Column.SAVE:
            active = item.saved
            glyph = Glyph.SAVE_FILLED if active else Glyph.SAVE
            if active:
                ink = colors["SAVED_WORD_INK"]
        elif column is Column.KNOWN:
            active = item.known
            glyph = Glyph.CHECK
            if active:
                ink = colors["ACCENT"]
        else:
            glyph = Glyph.MORE
        surface = rect.adjusted(3, 5, -3, -5)
        surface.setHeight(min(surface.height(), style.px(28)))
        surface.moveCenter(rect.center())
        painter.setPen(colors["FOCUS" if focused else "BORDER"])
        bg = "SURFACE_3" if active else "SURFACE_2" if hovered or focused else "SURFACE"
        painter.setBrush(colors[bg])
        painter.drawRoundedRect(surface, 6, 6)
        size = style.px(ACTION_GLYPH_PX.value)
        box = QRectF(0, 0, size, size)
        box.moveCenter(QRectF(rect).center())
        paint_glyph(painter, glyph, box, ink)


class WordTable(QTableView):
    """A list of words, one painted row each, as tall as its rows (the page
    scrolls, not the table). Click a word to look it up, an action to do
    it; with the keyboard, the arrows move between cells and Enter or
    Space does what a click would."""

    acted = Signal(str, str, QRect)
    """(the column, the entry ID, the cell on the screen)."""
    picked_changed = Signal(int)
    """How many rows are picked now (342): a bar shows from two."""
    remove_wanted = Signal(object)
    """Selected entry IDs to remove with Delete / Mac Backspace (1424)."""

    def __init__(
        self,
        rows: MultiWordRows,
        *,
        local_keys: LocalKeys | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("words.list")
        self._local_keys = local_keys or LocalKeys()
        self.show_single_selection = False
        self._jump_anchor: int | None = None
        self._selected_rows_cache: list[int] | None = []
        self._selected_row_count = 0
        self._suppress_picking = False
        self.words = WordModel(rows)
        self.setModel(self.words)
        self.setItemDelegate(WordDelegate(self))
        self.horizontalHeader().hide()
        self.verticalHeader().hide()
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.verticalHeader().setDefaultSectionSize(style.px(ROW))
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setFrameShape(QTableView.Shape.NoFrame)
        # rows picked together (342): Shift and Ctrl, by mouse or keyboard
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)

        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setTabKeyNavigation(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # rows picked are shaded by the delegate, not Qt's own highlight
        self.setStyleSheet(
            "QTableView { background: transparent; border: none;"
            " selection-background-color: transparent; }"
        )
        header = self.horizontalHeader()
        header.setMinimumSectionSize(36)
        for i, column in enumerate(self.words.columns):
            header.setSectionResizeMode(
                i,
                QHeaderView.ResizeMode.Stretch
                if column is Column.MEANING
                else QHeaderView.ResizeMode.Fixed,
            )
        self._size_columns(actions=True)
        self.clicked.connect(self._clicked)
        self.selectionModel().selectionChanged.connect(self._picking)
        self.fit()

    def _size_columns(self, *, actions: bool = False) -> None:
        header = self.horizontalHeader()
        wide = self.width() >= style.px(WIDE_TABLE)
        preferred = style.px(WORD_WIDTH if wide else NARROW_WORD_WIDTH)
        room = self.width() - self._reserved_width()
        word_width = max(style.px(LEAST_WORD), min(preferred, room))
        action_width = style.px(ACTION_WIDTH)
        for i, column in enumerate(self.words.columns):
            if column is Column.WORD and header.sectionSize(i) != word_width:
                header.resizeSection(i, word_width)
            elif (
                actions and column in ACTIONS and header.sectionSize(i) != action_width
            ):
                header.resizeSection(i, action_width)

    def _reserved_width(self) -> int:
        return len(ACTIONS) * style.px(ACTION_WIDTH) + style.px(LEAST_MEANING)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            # the window restyled - at another text size, perhaps
            row_h = style.px(ROW)
            if self.verticalHeader().defaultSectionSize() != row_h:
                self.verticalHeader().setDefaultSectionSize(row_h)
            target_h = max(1, len(self.words.items)) * row_h
            if self.minimumHeight() != target_h or self.maximumHeight() != target_h:
                self.setFixedHeight(target_h)
            self._size_columns(actions=True)

    def showEvent(self, event: QShowEvent) -> None:
        self._size_columns()
        super().showEvent(event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        if event.size().width() != event.oldSize().width():
            self._size_columns()  # the word column's width follows the table's
        super().resizeEvent(event)

    def set_items(self, items: list[Item]) -> None:
        """The rows. Words picked stay picked where they're still listed:
        the list is shown again as captions come in, and a learner picking
        words shouldn't lose them to it (342)."""
        before, after = (
            [i.entry_id for i in rows] for rows in (self.words.items, items)
        )
        if before == after:
            changed = self.words.refresh_items(items)
            self.fit()
            if changed:
                self.picked_changed.emit(self._selected_row_count)
            return
        was_enabled = self.updatesEnabled()
        self.setUpdatesEnabled(False)
        self._suppress_picking = True
        try:
            count = list_keys.reset_table_selection(
                self,
                set(self.picked_entries()),
                before,
                lambda: self.words.set_items(items),
                after,
            )
            self._selected_rows_cache = None
            self._selected_row_count = count
            self.fit()
        finally:
            self._suppress_picking = False
            self.setUpdatesEnabled(was_enabled)
        self.picked_changed.emit(count)

    def fit(self) -> None:
        """As tall as its rows: the page scrolls, never the table."""
        target = max(1, len(self.words.items)) * style.px(ROW)
        if self.minimumHeight() != target or self.maximumHeight() != target:
            self.setFixedHeight(target)
        has_items = bool(self.words.items)
        if self.isHidden() == has_items:
            self.setVisible(has_items)

    def sizeHint(self) -> QSize:
        return QSize(style.px(320), self.height())

    def minimumSizeHint(self) -> QSize:
        width = style.px(LEAST_WORD) + self._reserved_width()
        return QSize(max(style.px(240), width), self.height())

    def _clicked(self, index: QModelIndex) -> None:
        if list_keys.table_click_acts(
            show_single_selection=self.show_single_selection,
            is_action=self.words.column(index) in ACTIONS,
        ):
            self.act(index)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if list_keys.handle_word_table_double_click(
            self,
            event,
            show_single_selection=self.show_single_selection,
            is_action=lambda idx: self.words.column(idx) in ACTIONS,
            on_activate=self.act,
        ):
            return
        super().mouseDoubleClickEvent(event)

    # -- rows picked together (342) ---------------------------------------------------

    def _sync_selection_cache(self) -> list[int]:
        rows = sorted(i.row() for i in self.selectionModel().selectedRows())
        self._selected_rows_cache = rows
        self._selected_row_count = len(rows)
        return rows

    def row_shaded(self, row: int) -> bool:
        """Whether `row` is painted with the theme's selection tint."""
        return (
            self.show_single_selection or self._selected_row_count > 1
        ) and self.selectionModel().isRowSelected(row)

    def copy_selected(self) -> bool:
        """Copy selected words (or the current row) to the clipboard."""
        return list_keys.copy_table_entries(
            self,
            self.picked_entries(),
            [item.entry_id for item in self.words.items],
            self.words.words.text,
        )

    def picked_entries(self) -> list[EntryId]:
        """The entries of the rows picked, top to bottom."""
        rows = (
            self._selected_rows_cache
            if self._selected_rows_cache is not None
            else self._sync_selection_cache()
        )
        return [self.words.items[r].entry_id for r in rows if r < len(self.words.items)]

    def let_go(self) -> None:
        """No row picked any more."""
        self.clearSelection()

    def _picking(self, new: QItemSelection, old: QItemSelection) -> None:
        if self._suppress_picking:
            return
        was_multi = self._selected_row_count > 1
        count = len(self._sync_selection_cache())
        now_multi = count > 1
        if not self.show_single_selection and was_multi != now_multi:
            self.viewport().update()
        else:
            changed = {idx.row() for idx in new.indexes()} | {
                idx.row() for idx in old.indexes()
            }
            if len(changed) > SELECTION_ROW_REPAINT_LIMIT:
                self.viewport().update()
            elif changed:
                vw = self.viewport().width()
                for row in changed:
                    self.viewport().update(
                        QRect(0, self.rowViewportPosition(row), vw, self.rowHeight(row))
                    )
        self.picked_changed.emit(count)

    def act(self, index: QModelIndex) -> None:
        """What a click on cell `index` does: said by `acted`."""
        if not index.isValid():
            return
        column = self.words.column(index)
        if column is Column.MEANING:
            index = index.siblingAtColumn(self.words.columns.index(Column.WORD))
        cell = self.visualRect(index)
        on_screen = QRect(self.viewport().mapToGlobal(cell.topLeft()), cell.size())
        entry = self.words.items[index.row()].entry_id
        self.acted.emit(column.value, str(entry), on_screen)

    def _emit_remove(self) -> None:
        if entries := self.picked_entries():
            self.remove_wanted.emit(entries)

    def _emit_edit(self) -> None:
        cur = self.currentIndex()
        if cur.isValid():
            self.act(cur.siblingAtColumn(self.words.columns.index(Column.MEANING)))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        handled, self._jump_anchor = list_keys.handle_word_table_key(
            self,
            event,
            self._jump_anchor,
            on_copy=self.copy_selected,
            on_remove=self._emit_remove,
            on_edit=self._emit_edit if self.show_single_selection else None,
            rename_key=self._local_keys.window_action(self, event)
            is WindowAction.RENAME,
            on_activate=lambda: self.act(self.currentIndex()),
            on_clear=self.let_go,
        )
        if handled:
            event.accept()
            return
        if not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self._jump_anchor = None
        super().keyPressEvent(event)
        if (
            event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down)
            and self.currentIndex().isValid()
        ):
            list_keys.ensure_row_visible(self, self.visualRect(self.currentIndex()))

    def focusInEvent(self, event: QFocusEvent) -> None:
        if not self.currentIndex().isValid() and self.words.items:
            self.setCurrentIndex(self.words.index(0, 0))
        super().focusInEvent(event)

    def item(self, entry_id: str) -> Item | None:
        for item in self.words.items:
            if item.entry_id == entry_id:
                return item
        return None


class SelectionBar(QWidget):
    """What can be done to several words picked in a list at once (342):
    how many, a button for each action, and "Clear". Hidden until two or
    more are picked; the page gives it the actions that make sense for its
    list and does them (`chosen`)."""

    chosen = Signal(str)
    """An action's key, as given to `add`."""

    def __init__(self, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(name)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(8)
        self.count = QLabel(self)
        self.count.setObjectName("Dim")
        self.row.addWidget(self.count)
        self.row.addStretch(1)
        self.buttons: dict[str, QPushButton] = {}
        self.clear = self._button("", _tr("Clear"), "quiet")
        self.row.addWidget(self.clear)
        self.hide()

    def add(self, key: str, text: str, kind: str = "") -> QPushButton:
        """An action, before "Clear"."""
        button = self._button(key, text, kind)
        self.row.insertWidget(self.row.count() - 1, button)
        return button

    def _button(self, key: str, text: str, kind: str) -> QPushButton:
        button = QPushButton(text, self)
        button.setObjectName(f"{self.objectName()}.{key or 'clear'}")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        if kind:
            button.setProperty("kind", kind)
        button.clicked.connect(lambda _=False, k=key: self.chosen.emit(k))
        self.buttons[key] = button
        return button

    def show_count(self, count: int) -> None:
        """`count` words picked: said, and the bar shown from two."""
        self.count.setText(
            _tr("{count} selected").format(count=_trn("%Ln word(s)", count))
        )
        self.setVisible(count > 1)
