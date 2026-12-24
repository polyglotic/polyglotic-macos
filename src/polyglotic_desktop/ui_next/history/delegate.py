"""List delegate painting day headings and session tiles for History."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import (
    QLocale,
    QModelIndex,
    QPersistentModelIndex,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTime,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QListWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from polyglotic_desktop.ui_next.kit import glyphs, style
from polyglotic_desktop.ui_next.kit.controls import GlyphButton
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.language_tags import tag_colours
from polyglotic_desktop.ui_next.views.contrast import readable_on
from polyglotic_desktop.ui_next.views.history_tiles import (
    TILE_GAP_Y_PX,
    TILE_PAD_X_PX,
    TILE_PAD_Y_PX,
    TILE_RADIUS_PX,
)

AUDIO_ROLE = Qt.ItemDataRole.UserRole + 1
_TITLE_PENCIL_GAP_PX = 4
_TITLE_PENCIL_REST_ALPHA = 0.45


def _tr(text: str) -> str:
    return QApplication.translate("HistoryPage", text)


@dataclass(frozen=True, slots=True)
class DayHeading:
    text: str
    first: bool = False


@dataclass(frozen=True, slots=True)
class SessionRow:
    time_range: str
    title: str
    live: bool
    length: str
    app: str
    languages: tuple[tuple[str, str], ...]
    counts: tuple[str, ...]
    note: str
    key_words: tuple[str, ...]
    pinned: bool = False
    collection_names: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RowMetrics:
    day_font: QFont
    title_font: QFont
    sub_font: QFont
    tag_font: QFont
    day_h: int
    title_h: int
    sub_h: int
    tag_h: int
    sub_row_h: int
    chip_h: int
    time_w: int


def tile_background(theme: style.Theme, *, active: bool) -> str:
    """Only active sessions rise above the continuous list surface."""
    return theme["SURFACE_2" if active else "SURFACE"]


def _card_rect(rect: QRect) -> QRect:
    gap = TILE_GAP_Y_PX.value
    return rect.adjusted(0, gap, 0, -gap)


def _ink(theme: style.Theme, token: str, bg: str) -> QColor:
    return QColor(readable_on(theme[token], bg))


def _draw_text(
    painter: QPainter,
    rect: QRect,
    text: str,
    font: QFont,
    color: QColor,
    fm: QFontMetrics | None = None,
) -> int:
    metrics = fm or QFontMetrics(font)
    shown = metrics.elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
    painter.setFont(font)
    painter.setPen(color)
    painter.drawText(
        rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, shown
    )
    return metrics.horizontalAdvance(shown)


def _draw_pill(
    painter: QPainter, rect: QRectF, text: str, font: QFont, bg: str, fg: str | QColor
) -> None:
    radius = min(10.0, rect.height() / 2)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(bg))
    painter.drawRoundedRect(rect, radius, radius)
    painter.setFont(font)
    painter.setPen(fg if isinstance(fg, QColor) else QColor(fg))
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)


def _font(base: QFont, px: int, weight: QFont.Weight | None = None) -> QFont:
    font = QFont(base)
    font.setPixelSize(style.px(px))
    if weight is not None:
        font.setWeight(weight)
    return font


class HistoryItemDelegate(QStyledItemDelegate):
    """Paints day headers and structured session tiles on a QListWidget."""

    def __init__(self, parent: QListWidget, *, show_edit_pencil: bool = True) -> None:
        super().__init__(parent)
        self.show_edit_pencil = show_edit_pencil
        self.editing_row: int | None = None
        self.editing_title_h = 0
        self.hovered_row: int | None = None
        self.actions_row: int | None = None
        self.actions_width = 0
        self.actions_bottom = 0
        self._rows: list[DayHeading | SessionRow] = []
        self._row_sizes: list[QSize] = []
        self._metrics_key: tuple[str, float, str] | None = None
        self._cached_metrics: RowMetrics | None = None

    def set_rows(self, rows: list[DayHeading | SessionRow], base: QFont) -> None:
        self._rows = rows
        m = self._metrics(base)
        base_h = (
            TILE_GAP_Y_PX.value * 2
            + TILE_PAD_Y_PX.value * 2
            + m.title_h
            + 4
            + m.sub_row_h
        )
        day_first, day_other = QSize(0, 4 + m.day_h + 6), QSize(0, 16 + m.day_h + 6)
        sess = (
            QSize(0, base_h),
            QSize(0, base_h + 4 + m.sub_h),
            QSize(0, base_h + 6 + m.chip_h),
            QSize(0, base_h + 4 + m.sub_h + 6 + m.chip_h),
        )
        self._row_sizes = [
            (day_first if r.first else day_other)
            if isinstance(r, DayHeading)
            else sess[(1 if r.note else 0) + (2 if r.key_words else 0)]
            for r in rows
        ]

    def title_height(self, base: QFont) -> int:
        return self._metrics(base).title_h

    def title_pencil_layout(
        self,
        row_rect: QRect,
        row: int,
        base: QFont,
        *,
        actions_width: int,
        pencil_size: QSize,
    ) -> tuple[str, QRect, QRect] | None:
        if not (0 <= row < len(self._rows)) or not isinstance(
            (data := self._rows[row]), SessionRow
        ):
            return None
        m = self._metrics(base)
        pad_x, pad_y = TILE_PAD_X_PX.value, TILE_PAD_Y_PX.value
        card = _card_rect(row_rect)
        body_x, body_right = card.left() + pad_x + m.time_w + 12, card.right() - pad_x
        title_right = (
            max(body_x, body_right - actions_width) if actions_width > 0 else body_right
        )
        max_w = max(
            0, title_right - body_x - (pencil_size.width() + _TITLE_PENCIL_GAP_PX)
        )
        fm = QFontMetrics(m.title_font)
        text = fm.elidedText(data.title, Qt.TextElideMode.ElideRight, max_w)
        w = min(max_w, fm.horizontalAdvance(text))
        y = card.top() + pad_y
        return (
            text,
            QRect(body_x, y, max(0, w + 2), m.title_h),
            QRect(
                body_x + w + _TITLE_PENCIL_GAP_PX,
                y + (m.title_h - pencil_size.height()) // 2,
                pencil_size.width(),
                pencil_size.height(),
            ),
        )

    def row_height(self, row: int) -> int:
        return self._row_sizes[row].height() if 0 <= row < len(self._row_sizes) else 0

    def _row_at(
        self, index: QModelIndex | QPersistentModelIndex
    ) -> DayHeading | SessionRow | None:
        return self._rows[index.row()] if 0 <= index.row() < len(self._rows) else None

    def _metrics(self, base: QFont) -> RowMetrics:
        locale = QLocale()
        key = (base.key(), style.text_scale(), locale.name())
        if self._cached_metrics is not None and self._metrics_key == key:
            return self._cached_metrics
        day_font = _font(base, 12, QFont.Weight.DemiBold)
        day_font.setCapitalization(QFont.Capitalization.AllUppercase)
        day_font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 105)
        title_font, sub_font, tag_font = (
            _font(base, 14, QFont.Weight.DemiBold),
            _font(base, 12),
            _font(base, 12, QFont.Weight.DemiBold),
        )
        sub_fm = QFontMetrics(sub_font)
        sub_h, tag_h = sub_fm.height(), QFontMetrics(tag_font).height() + 4
        sample = locale.toString(QTime(22, 55), QLocale.FormatType.ShortFormat)
        self._metrics_key = key
        self._cached_metrics = RowMetrics(
            day_font,
            title_font,
            sub_font,
            tag_font,
            QFontMetrics(day_font).height(),
            QFontMetrics(title_font).height(),
            sub_h,
            tag_h,
            max(sub_h, tag_h),
            sub_h + 6,
            max(style.px(92), sub_fm.horizontalAdvance(f"{sample}-{sample}") + 8),
        )
        return self._cached_metrics

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        row = index.row()
        if self.editing_row != row and 0 <= row < len(self._row_sizes):
            return self._row_sizes[row]
        explicit = index.data(Qt.ItemDataRole.SizeHintRole)
        if isinstance(explicit, QSize) and explicit.isValid():
            return explicit
        return (
            self._row_sizes[row]
            if 0 <= row < len(self._row_sizes)
            else super().sizeHint(option, index)
        )

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        data = self._row_at(index)
        if data is None:
            super().paint(painter, option, index)
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        theme, m = style.current(), self._metrics(option.font)
        if isinstance(data, DayHeading):
            pad_x = TILE_PAD_X_PX.value
            left, avail = (
                option.rect.left() + pad_x,
                max(0, option.rect.width() - 2 * pad_x),
            )
            _draw_text(
                painter,
                QRect(left, option.rect.bottom() - m.day_h - 4, avail, m.day_h + 2),
                data.text,
                m.day_font,
                _ink(theme, "TEXT_FAINT", theme["SURFACE"]),
            )
        else:
            self._paint_session(painter, option, index, data, theme, m)
        painter.restore()

    def _paint_session(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
        data: SessionRow,
        theme: style.Theme,
        m: RowMetrics,
    ) -> None:
        pad_x, pad_y = TILE_PAD_X_PX.value, TILE_PAD_Y_PX.value
        card = _card_rect(option.rect)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = (
            bool(option.state & QStyle.StateFlag.State_MouseOver)
            or index.row() == self.hovered_row
        )
        row_bg = tile_background(theme, active=selected or hovered)
        painter.setBrush(QColor(row_bg))
        edge = "FOCUS" if (option.state & QStyle.StateFlag.State_HasFocus) else "BORDER"
        painter.setPen(QPen(QColor(theme[edge]), 1) if selected else Qt.PenStyle.NoPen)
        r = float(TILE_RADIUS_PX.value)
        painter.drawRoundedRect(QRectF(card), r, r)
        meta_c = _ink(theme, "TEXT_DIM" if selected else "TEXT_FAINT", row_bg)
        dim_c = _ink(theme, "TEXT_DIM", row_bg)
        sub_fm = QFontMetrics(m.sub_font)
        time_x, y = card.left() + pad_x, card.top() + pad_y
        _draw_text(
            painter,
            QRect(time_x, y, m.time_w, m.title_h),
            data.time_range,
            m.sub_font,
            meta_c,
            sub_fm,
        )
        body_x, body_right = time_x + m.time_w + 12, card.right() - pad_x
        body_w = max(0, body_right - body_x)
        has_actions = self.actions_row == index.row() and self.actions_width > 0
        title_right = (
            max(body_x, body_right - self.actions_width) if has_actions else body_right
        )
        editing_here = self.editing_row == index.row()
        if not editing_here:
            laid = self.title_pencil_layout(
                option.rect,
                index.row(),
                option.font,
                actions_width=self.actions_width if has_actions else 0,
                pencil_size=QSize(
                    max(GlyphButton.TARGET, style.px(14) + 10),
                    max(GlyphButton.TARGET, m.title_h),
                ),
            )
            if laid is not None:
                title_text, title_rect, pencil_rect = laid
                painter.setFont(m.title_font)
                painter.setPen(_ink(theme, "TEXT", row_bg))
                painter.drawText(
                    title_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    title_text,
                )
                if (
                    self.show_edit_pencil
                    and not has_actions
                    and pencil_rect.right() <= title_right
                ):
                    side = style.px(13)
                    box = QRectF(0, 0, side, side)
                    box.moveCenter(QRectF(pencil_rect).center())
                    ink = QColor(dim_c)
                    ink.setAlphaF(_TITLE_PENCIL_REST_ALPHA)
                    glyphs.paint(painter, Glyph.EDIT, box, ink)
        y += (
            self.editing_title_h
            if editing_here and self.editing_title_h > 0
            else m.title_h
        ) + 4
        meta_right = (
            max(body_x, body_right - self.actions_width)
            if has_actions and self.actions_bottom > y
            else body_right
        )
        x = body_x

        def draw_meta(piece: str, colour: QColor) -> None:
            nonlocal x
            if piece and x < meta_right:
                x += (
                    _draw_text(
                        painter,
                        QRect(x, y, meta_right - x, m.sub_row_h),
                        piece,
                        m.sub_font,
                        colour,
                        sub_fm,
                    )
                    + 8
                )

        if data.live and x + 14 < meta_right:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme["SUCCESS"]))
            painter.drawEllipse(QRectF(x, y + (m.sub_row_h - 8) / 2, 8, 8))
            x += 14
        draw_meta(data.length, _ink(theme, "SUCCESS", row_bg) if data.live else meta_c)
        draw_meta(index.data(AUDIO_ROLE) or "", meta_c)
        draw_meta(data.app, dim_c)
        tag_fm = QFontMetrics(m.tag_font)
        for code, name in data.languages:
            pw = tag_fm.horizontalAdvance(name) + 14
            if x + pw > meta_right:
                break
            pill_bg, pill_fg = tag_colours(code, theme, row_bg)
            _draw_pill(
                painter,
                QRectF(x, y + (m.sub_row_h - m.tag_h) / 2, pw, m.tag_h),
                name,
                m.tag_font,
                pill_bg,
                pill_fg,
            )
            x += pw + 8
        for count in data.counts:
            draw_meta(count, meta_c)
        if data.pinned or data.collection_names:
            accent = _ink(theme, "ACCENT", row_bg)
            if data.pinned:
                draw_meta(_tr("Kept"), accent)
            if data.collection_names:
                side = style.px(12)
                if x + side + 4 < meta_right:
                    glyphs.paint(
                        painter,
                        Glyph.SHIELD,
                        QRectF(x, y + (m.sub_row_h - side) / 2, side, side),
                        accent,
                    )
                    x += side + 4
                draw_meta(_tr("Pinned"), accent)
        y += m.sub_row_h
        if data.note:
            y += 4
            _draw_text(
                painter,
                QRect(body_x, y, body_w, m.sub_h),
                data.note,
                m.sub_font,
                dim_c,
                sub_fm,
            )
            y += m.sub_h
        if data.key_words:
            y += 6
            cx = body_x
            chip_bg = theme["SURFACE_2" if theme.dark else "SURFACE"]
            if chip_bg == row_bg:
                chip_bg = theme["SURFACE_3" if theme.dark else "BG"]
            chip_fg = _ink(theme, "TEXT_DIM", chip_bg)
            for word in data.key_words:
                cw = sub_fm.horizontalAdvance(word) + 18
                if cx + cw > body_right:
                    break
                _draw_pill(
                    painter,
                    QRectF(cx, y, cw, m.chip_h),
                    word,
                    m.sub_font,
                    chip_bg,
                    chip_fg,
                )
                cx += cw + 6

    def updateEditorGeometry(
        self,
        editor: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        if not isinstance(self._row_at(index), SessionRow):
            super().updateEditorGeometry(editor, option, index)
            return
        m = self._metrics(option.font)
        pad_x, pad_y = TILE_PAD_X_PX.value, TILE_PAD_Y_PX.value
        card = _card_rect(option.rect)
        left = card.left() + pad_x + m.time_w + 12
        avail_w = max(80, card.right() - pad_x - left)
        h = min(
            max(editor.sizeHint().height(), m.title_h + 6),
            max(1, card.height() - pad_y),
        )
        editor.setGeometry(QRect(left, card.top() + pad_y, avail_w, h))
