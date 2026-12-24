"""One painted row per word, with the headword over its reading, the short
meaning over the row's details, and the row's actions as buttons -
as tall as its rows, so the page scrolls and never the table. A row's
text is looked up when it first shows (`views.words.WordRows`), so a long
list costs no more to open than a short one. Painted at paint time in the
window's theme (`style.current()`), the text elided to its cell.

Click a word (or its meaning) to look it up, an action to do it; with the
keyboard, the arrows move between cells and Enter or Space does what a
click would. What's clicked is said (`acted`); the page does it.

**Several words at once**: Shift-click a second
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
    QPainter,
    QPixmap,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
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
from polyglotic_desktop.ui_next.kit import fonts, list_keys, style
from polyglotic_desktop.ui_next.kit.form import fill, named
from polyglotic_desktop.ui_next.kit.form import row as hbox
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.glyphs import paint as paint_glyph
from polyglotic_desktop.ui_next.kit.line_actions import (
    LocalKeys,
    edited_mark,
    more_actions_text,
)
from polyglotic_desktop.ui_next.language_tags import (
    TAG_GAP,
    TAG_PAD_X,
    details_row_height,
    paint_details_with_tag,
    pill_font,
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
space to the meaning until it reaches LEAST_WORD."""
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
        changed = [
            i
            for i, (old, new) in enumerate(zip(previous, items, strict=True))
            if old != new
        ]
        first, last = (changed[0], changed[-1]) if changed else (0, 0)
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


def _draw_elided(
    painter: QPainter, rect: QRect, metrics: QFontMetrics, text: str
) -> None:
    painter.drawText(
        rect,
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        metrics.elidedText(text, Qt.TextElideMode.ElideRight, rect.width()),
    )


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


@dataclass(frozen=True, slots=True)
class _PaintCache:
    theme: style.Theme
    headword: QFont
    headword_m: QFontMetrics
    cjk_headword: QFont
    cjk_headword_m: QFontMetrics
    reading: QFont
    reading_m: QFontMetrics
    meaning: QFont
    meaning_m: QFontMetrics
    tag: QFont
    tag_m: QFontMetrics
    pad_x: int
    gap: int
    btn_height: int
    glyph_size: int
    colors: dict[str, QColor]


class WordDelegate(QStyledItemDelegate):
    """Paints a word table's cells in the window's theme, at paint time:
    text elided to its cell, an action as a quiet button."""

    def __init__(self, table: "WordTable") -> None:
        super().__init__(table)
        self.table = table
        self._style_key: tuple[style.Theme, float] | None = None
        self._paint_cache: _PaintCache | None = None
        self._glyph_pixmaps: dict[tuple[Glyph, int, int, float], QPixmap] = {}

    def invalidate_cache(self) -> None:
        self._style_key = None
        self._paint_cache = None
        self._glyph_pixmaps.clear()

    def _resources(self) -> _PaintCache:
        theme = style.current()
        scale = style.text_scale()
        if (
            self._paint_cache is None
            or self._style_key is None
            or self._style_key[1] != scale
            or self._style_key[0] != theme
        ):
            base = self.table.font()
            headword = _font(base, HEADWORD_PX)
            cjk_headword = _font(base, HEADWORD_PX, CJK_FAMILIES)
            reading = _font(base, 12)
            meaning = _font(base, 13)
            tag = pill_font(base)
            shade = QColor(theme["ACCENT"])
            shade.setAlphaF(0.18)
            colors = {
                k: QColor(theme[k])
                for k in (
                    "TEXT",
                    "TEXT_DIM",
                    "TEXT_FAINT",
                    "FOCUS",
                    "BORDER",
                    "SURFACE",
                    "SURFACE_2",
                    "SURFACE_3",
                    "ACCENT",
                )
            }
            colors["SAVED_WORD_INK"] = QColor(SAVED_WORD_INK)
            colors["SHADE"] = shade
            self._paint_cache = _PaintCache(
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
                QFontMetrics(tag),
                style.px(TAG_PAD_X),
                style.px(TAG_GAP),
                style.px(28),
                style.px(ACTION_GLYPH_PX.value),
                colors,
            )
            self._style_key = (theme, scale)
            self._glyph_pixmaps.clear()
        return self._paint_cache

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
            metrics = self._resources().meaning_m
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
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        focused = self.table.hasFocus() and self.table.currentIndex() == index
        res = self._resources()
        painter.save()
        if self.table.row_shaded(index.row()):
            painter.fillRect(rect, res.colors["SHADE"])
        if column in ACTIONS:
            self._button(painter, rect, column, hovered, focused, item, res)
        elif column is Column.WORD:
            self._word(painter, rect, model.text(index), item, hovered, focused, res)
        else:
            text = model.text(index)
            self._meaning(
                painter, rect, text.meaning if text else "", item, focused, res
            )
        painter.restore()

    def _word(
        self,
        painter: QPainter,
        rect: QRect,
        text: WordText | None,
        item: Item,
        hovered: bool,
        focused: bool,
        res: _PaintCache,
    ) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        inner = rect.adjusted(2, 3, -4, -3)
        if hovered or focused:
            painter.setPen(res.colors["FOCUS"] if focused else Qt.PenStyle.NoPen)
            painter.setBrush(res.colors["SURFACE_2"])
            painter.drawRoundedRect(inner, 6, 6)
        left = inner.left() + 6
        if text is None:
            return
        headword, metrics = (
            (res.cjk_headword, res.cjk_headword_m)
            if item.language == "zh"
            else (res.headword, res.headword_m)
        )
        width = inner.right() - left - 4
        painter.setFont(headword)
        painter.setPen(res.colors["TEXT"])
        top = QRect(left, inner.top() + 1, width, metrics.height())
        _draw_elided(painter, top, metrics, text.headword)
        painter.setFont(res.reading)
        painter.setPen(res.colors["TEXT_DIM"])
        below = QRect(left, top.bottom() + 1, width, res.reading_m.height())
        _draw_elided(painter, below, res.reading_m, word_subline(item.language, text))

    def _meaning(
        self,
        painter: QPainter,
        rect: QRect,
        meaning: str,
        item: Item,
        focused: bool,
        res: _PaintCache,
    ) -> None:
        if focused:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(res.colors["FOCUS"])
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(2, 3, -2, -3), 6, 6)
        inner = rect.adjusted(PAD, 4, -PAD, -4)
        width = max(0, inner.width())
        note_pill = note_mark() if item.note else ""
        if item.language_tag or note_pill:
            tag_font, tag_metrics = res.tag, res.tag_m
        else:
            tag_font, tag_metrics = res.reading, res.reading_m
        details_h = details_row_height(
            item.details,
            item.language_tag,
            res.reading,
            tag_font,
            note_pill=note_pill,
            details_metrics=res.reading_m,
            tag_metrics=tag_metrics,
        )
        mh = res.meaning_m.height()
        y = inner.top() + max(0, (inner.height() - (mh + details_h)) // 2)
        painter.setFont(res.meaning)
        painter.setPen(res.colors["TEXT"])
        _draw_elided(painter, QRect(inner.left(), y, width, mh), res.meaning_m, meaning)
        y += mh
        if details_h:
            paint_details_with_tag(
                painter,
                QRect(inner.left(), y, width, details_h),
                item.details,
                item.language,
                item.language_tag,
                res.reading,
                tag_font,
                res.theme,
                note_pill=note_pill,
                details_metrics=res.reading_m,
                tag_metrics=tag_metrics,
                pad_x=res.pad_x,
                gap=res.gap,
                faint_color=res.colors["TEXT_FAINT"],
            )

    def _glyph_pixmap(
        self, glyph: Glyph, size: int, ink: QColor, dpr: float
    ) -> QPixmap:
        key = (glyph, size, ink.rgba(), dpr)
        cached = self._glyph_pixmaps.get(key)
        if cached is not None:
            return cached
        side = max(1, round(size * dpr))
        pm = QPixmap(side, side)
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        with QPainter(pm) as pm_painter:
            pm_painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            paint_glyph(pm_painter, glyph, QRectF(0, 0, size, size), ink)
        if len(self._glyph_pixmaps) >= 64:
            self._glyph_pixmaps.clear()
        self._glyph_pixmaps[key] = pm
        return pm

    def _button(
        self,
        painter: QPainter,
        rect: QRect,
        column: Column,
        hovered: bool,
        focused: bool,
        item: Item,
        res: _PaintCache,
    ) -> None:
        colors = res.colors
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if column is Column.SAVE:
            active = item.saved
            glyph = Glyph.SAVE_FILLED if active else Glyph.SAVE
            ink = colors["SAVED_WORD_INK" if active else "TEXT_DIM"]
        elif column is Column.KNOWN:
            active = item.known
            glyph = Glyph.CHECK
            ink = colors["ACCENT" if active else "TEXT_DIM"]
        else:
            active = False
            glyph = Glyph.MORE
            ink = colors["TEXT_DIM"]
        surface = rect.adjusted(3, 5, -3, -5)
        surface.setHeight(min(surface.height(), res.btn_height))
        surface.moveCenter(rect.center())
        painter.setPen(colors["FOCUS" if focused else "BORDER"])
        bg = "SURFACE_3" if active else "SURFACE_2" if hovered or focused else "SURFACE"
        painter.setBrush(colors[bg])
        painter.drawRoundedRect(surface, 6, 6)
        size = res.glyph_size
        box = QRectF(0, 0, size, size)
        box.moveCenter(QRectF(rect).center())
        dpr = painter.device().devicePixelRatioF()
        painter.drawPixmap(box.topLeft(), self._glyph_pixmap(glyph, size, ink, dpr))


class WordTable(QTableView):
    """A list of words, one painted row each, as tall as its rows (the page
    scrolls, not the table). Click a word to look it up, an action to do
    it; with the keyboard, the arrows move between cells and Enter or
    Space does what a click would."""

    acted = Signal(str, str, QRect)
    """(the column, the entry ID, the cell on the screen)."""
    picked_changed = Signal(int)
    """How many rows are picked now: a bar shows from two."""
    remove_wanted = Signal(object)
    """Selected entry IDs to remove with Delete / Mac Backspace."""
    edit_note_wanted = Signal(object)

    def __init__(
        self,
        rows: MultiWordRows,
        *,
        local_keys: LocalKeys | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("words.list")
        self._local_keys = local_keys or LocalKeys()
        self._jump_anchor: int | None = None
        self._selected_rows_cache: list[int] | None = []
        self._selected_rows_set: set[int] = set()
        self._selected_row_count = 0
        self._suppress_picking = False
        self.words = WordModel(rows)
        self.setModel(self.words)
        self._delegate = WordDelegate(self)
        self.setItemDelegate(self._delegate)
        self.horizontalHeader().hide()
        self.verticalHeader().hide()
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.verticalHeader().setDefaultSectionSize(style.px(ROW))
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setFrameShape(QTableView.Shape.NoFrame)
        # rows picked together: Shift and Ctrl, by mouse or keyboard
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
            self._delegate.invalidate_cache()
            row_h = style.px(ROW)
            if self.verticalHeader().defaultSectionSize() != row_h:
                self.verticalHeader().setDefaultSectionSize(row_h)
            self.fit()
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
        words shouldn't lose them to it."""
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
        if not QApplication.keyboardModifiers() & (
            Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier
        ):
            self.act(index)

    # -- rows picked together ---------------------------------------------------

    def _sync_selection_cache(self) -> list[int]:
        rows = sorted(i.row() for i in self.selectionModel().selectedRows())
        self._selected_rows_cache = rows
        self._selected_rows_set = set(rows)
        self._selected_row_count = len(rows)
        return rows

    def row_shaded(self, row: int) -> bool:
        """Whether `row` is painted with the theme's selection tint."""
        if self._selected_row_count <= 1:
            return False
        if self._selected_rows_cache is None:
            self._sync_selection_cache()
        return row in self._selected_rows_set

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
        if was_multi != now_multi:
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
            self.edit_note_wanted.emit(self.words.items[cur.row()])

    def keyPressEvent(self, event: QKeyEvent) -> None:
        handled, self._jump_anchor = list_keys.handle_word_table_key(
            self,
            event,
            self._jump_anchor,
            on_copy=self.copy_selected,
            on_remove=self._emit_remove,
            on_edit=self._emit_edit,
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
        return next((i for i in self.words.items if i.entry_id == entry_id), None)


class SelectionBar(QWidget):
    """What can be done to several words picked in a list at once:
    how many, a button for each action, and "Clear". Hidden until two or
    more are picked; the page gives it the actions that make sense for its
    list and does them (`chosen`)."""

    chosen = Signal(str)
    """An action's key, as given to `add`."""

    def __init__(self, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(name)
        self.row = hbox(parent=self, spacing=8)
        self.count = named(QLabel(self), "Dim")
        self.buttons: dict[str, QPushButton] = {}
        self.clear = self._button("", _tr("Clear"), "quiet")
        fill(self.row, self.count, 1, self.clear)
        self.hide()

    def add(self, key: str, text: str, kind: str = "") -> QPushButton:
        """An action, before "Clear"."""
        button = self._button(key, text, kind)
        self.row.insertWidget(self.row.count() - 1, button)
        return button

    def _button(self, key: str, text: str, kind: str) -> QPushButton:
        props = {"kind": kind} if kind else {}
        button = named(
            QPushButton(text, self), f"{self.objectName()}.{key or 'clear'}", **props
        )
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda _=False, k=key: self.chosen.emit(k))
        self.buttons[key] = button
        return button

    def show_count(self, count: int) -> None:
        """`count` words picked: said, and the bar shown from two."""
        self.count.setText(
            _tr("{count} selected").format(count=_trn("%Ln word(s)", count))
        )
        self.setVisible(count > 1)
