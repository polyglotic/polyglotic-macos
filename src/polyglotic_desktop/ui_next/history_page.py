"""The kept-session index shown from Learning > History."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, ClassVar, Protocol, cast

from PySide6.QtCore import (
    QDate,
    QDateTime,
    QEvent,
    QLocale,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTime,
    QTimer,
    QTimeZone,
    Signal,
)
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QFocusEvent,
    QFont,
    QFontMetrics,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.learning.vocabulary import (
    Changed,
    Vocabulary,
    VocabularyChanged,
)
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared import LearningEvent
from polyglotic_desktop.ports.history import (
    DeletedSession,
    HistoryDeleteError,
    HistoryRestoreError,
    SessionHeader,
    SessionIndex,
)
from polyglotic_desktop.ui_next import glyphs, style
from polyglotic_desktop.ui_next.archive_presentation import display_source_name
from polyglotic_desktop.ui_next.controls import GlyphButton
from polyglotic_desktop.ui_next.explain import DescribedCombo
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.heard_card import duration as format_duration
from polyglotic_desktop.ui_next.history_groups import (
    GroupTranscript,
    archive_source_name,
    overlapping_ids,
    summarize,
)
from polyglotic_desktop.ui_next.history_tile_actions import HistoryTileActions
from polyglotic_desktop.ui_next.language_tags import spoken_tag_text, tag_colours
from polyglotic_desktop.ui_next.languages import language_name
from polyglotic_desktop.ui_next.line_actions import (
    LineSpeaker,
    LocalKeys,
    bind_window_keys,
)
from polyglotic_desktop.ui_next.list_keys import (
    focus_is_typing,
    is_delete_key,
    is_select_all_key,
    is_undo_key,
)
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.toast import current_toast, show_toast
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.contrast import readable_on
from polyglotic_desktop.ui_next.views.history_tiles import (
    TILE_ACTION_INSET_PX,
    TILE_GAP_Y_PX,
    TILE_PAD_X_PX,
    TILE_PAD_Y_PX,
    TILE_RADIUS_PX,
    is_live_session,
    plan_session_deletion,
)
from polyglotic_desktop.ui_next.views.list_selection import UNDO_TOAST_SEC
from polyglotic_desktop.ui_next.views.lookup import Learner

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.lookup_card import LookupCard
    from polyglotic_desktop.ui_next.selection_reading import SelectionReading
    from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow


_AUDIO_ROLE = Qt.ItemDataRole.UserRole + 1
_AudioRead = Future[tuple[set[str], set[str]]]
_TITLE_PENCIL_GAP_PX = 4
"""Logical pixels (range 2-10) between a History row's title text and inline edit pencil."""
_TITLE_PENCIL_REST_ALPHA = 0.45
"""Opacity (0-1, range 0.25-0.70) for the inline edit pencil on resting History rows."""


def _tr(text: str) -> str:
    return QApplication.translate("HistoryPage", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("HistoryPage", text, None, n)


def storage_failed_notice() -> str:
    return _tr("History could not finish saving this session.")


def delete_failed_notice() -> str:
    return _tr("Could not delete the session. Try again.")


class _HistoryLearner(Learner, Protocol):
    @property
    def every(self) -> Sequence[Learner]: ...


@dataclass(frozen=True, slots=True)
class _DayHeading:
    text: str
    first: bool = False


@dataclass(frozen=True, slots=True)
class _SessionRow:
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


@dataclass(frozen=True, slots=True)
class _RowMetrics:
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


def _tile_background(theme: style.Theme, *, active: bool) -> str:
    """A tile is the page until it's hovered, focused or chosen (1017's mock:
    `.sess:hover, .sess:focus-within`), so a long History isn't a stack of
    boxes."""
    if active:
        return theme["SURFACE_2"]
    return style.page_colour(theme)


class _HistoryItemDelegate(QStyledItemDelegate):
    """Paints day headers and structured session tiles on a QListWidget."""

    def __init__(self, parent: QListWidget) -> None:
        super().__init__(parent)
        self.editing_row: int | None = None
        self.editing_title_h: int = 0
        self.hovered_row: int | None = None
        self.actions_row: int | None = None
        self.actions_width: int = 0
        self.actions_bottom: int = 0
        self._rows: list[_DayHeading | _SessionRow] = []
        self._row_sizes: list[QSize] = []
        self._metrics_key: tuple[str, float, str] | None = None
        self._cached_metrics: _RowMetrics | None = None

    def set_rows(self, rows: list[_DayHeading | _SessionRow], base: QFont) -> None:
        self._rows = rows
        m = self._metrics(base)
        gap_y = TILE_GAP_Y_PX.value
        pad_y = TILE_PAD_Y_PX.value
        day_first = QSize(0, 4 + m.day_h + 6)
        day_other = QSize(0, 16 + m.day_h + 6)
        base_h = gap_y * 2 + pad_y * 2 + m.title_h + 4 + m.sub_row_h
        sess_sizes = (
            QSize(0, base_h),
            QSize(0, base_h + 4 + m.sub_h),
            QSize(0, base_h + 6 + m.chip_h),
            QSize(0, base_h + 4 + m.sub_h + 6 + m.chip_h),
        )
        self._row_sizes = [
            (day_first if row.first else day_other)
            if isinstance(row, _DayHeading)
            else sess_sizes[(1 if row.note else 0) + (2 if row.key_words else 0)]
            for row in rows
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
        """Compute elided title text, title rect, and inline pencil rect for ``row``."""
        if not (0 <= row < len(self._rows)):
            return None
        data = self._rows[row]
        if not isinstance(data, _SessionRow):
            return None
        m = self._metrics(base)
        gap_y = TILE_GAP_Y_PX.value
        pad_x = TILE_PAD_X_PX.value
        pad_y = TILE_PAD_Y_PX.value
        card = row_rect.adjusted(0, gap_y, 0, -gap_y)
        body_x = card.left() + pad_x + m.time_w + 12
        body_right = card.right() - pad_x
        title_right = (
            max(body_x, body_right - actions_width) if actions_width > 0 else body_right
        )
        pencil_slot = pencil_size.width() + _TITLE_PENCIL_GAP_PX
        max_title_w = max(0, title_right - body_x - pencil_slot)
        metrics = QFontMetrics(m.title_font)
        title_text = metrics.elidedText(
            data.title, Qt.TextElideMode.ElideRight, max_title_w
        )
        rendered_w = min(max_title_w, metrics.horizontalAdvance(title_text))
        y = card.top() + pad_y
        title_rect = QRect(body_x, y, max(0, rendered_w + 2), m.title_h)
        pencil_x = body_x + rendered_w + _TITLE_PENCIL_GAP_PX
        pencil_y = y + (m.title_h - pencil_size.height()) // 2
        pencil_rect = QRect(
            pencil_x, pencil_y, pencil_size.width(), pencil_size.height()
        )
        return title_text, title_rect, pencil_rect

    def row_height(self, row: int) -> int:
        if 0 <= row < len(self._row_sizes):
            return self._row_sizes[row].height()
        return 0

    def _row_at(
        self, index: QModelIndex | QPersistentModelIndex
    ) -> _DayHeading | _SessionRow | None:
        row = index.row()
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def _metrics(self, base: QFont) -> _RowMetrics:
        locale = QLocale()
        key = (base.key(), style.text_scale(), locale.name())
        if self._cached_metrics is not None and self._metrics_key == key:
            return self._cached_metrics
        day_font = QFont(base)
        day_font.setPixelSize(style.px(12))
        day_font.setWeight(QFont.Weight.DemiBold)
        # 1017's mock (`.day`): a day heading in capitals, spaced 0.05 em.
        day_font.setCapitalization(QFont.Capitalization.AllUppercase)
        day_font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 105)
        title_font = QFont(base)
        title_font.setPixelSize(style.px(14))
        title_font.setWeight(QFont.Weight.DemiBold)
        sub_font = QFont(base)
        sub_font.setPixelSize(style.px(12))
        tag_font = QFont(base)
        tag_font.setPixelSize(style.px(12))
        tag_font.setWeight(QFont.Weight.DemiBold)
        day_h = QFontMetrics(day_font).height()
        title_h = QFontMetrics(title_font).height()
        sub_metrics = QFontMetrics(sub_font)
        sub_h = sub_metrics.height()
        tag_h = QFontMetrics(tag_font).height() + 4
        sample = locale.toString(QTime(22, 55), QLocale.FormatType.ShortFormat)
        time_w = max(
            style.px(92), sub_metrics.horizontalAdvance(f"{sample}-{sample}") + 8
        )
        self._metrics_key = key
        self._cached_metrics = _RowMetrics(
            day_font=day_font,
            title_font=title_font,
            sub_font=sub_font,
            tag_font=tag_font,
            day_h=day_h,
            title_h=title_h,
            sub_h=sub_h,
            tag_h=tag_h,
            sub_row_h=max(sub_h, tag_h),
            chip_h=sub_h + 6,
            time_w=time_w,
        )
        return self._cached_metrics

    def sizeHint(
        self,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> QSize:
        row = index.row()
        if self.editing_row != row and 0 <= row < len(self._row_sizes):
            return self._row_sizes[row]
        explicit = index.data(Qt.ItemDataRole.SizeHintRole)
        if isinstance(explicit, QSize) and explicit.isValid():
            return explicit
        if 0 <= row < len(self._row_sizes):
            return self._row_sizes[row]
        return super().sizeHint(option, index)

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
        theme = style.current()
        m = self._metrics(option.font)
        rect = option.rect
        if isinstance(data, _DayHeading):
            pad_x = TILE_PAD_X_PX.value
            left = rect.left() + pad_x
            avail = max(0, rect.right() - left - pad_x)
            painter.setFont(m.day_font)
            painter.setPen(
                QColor(readable_on(theme["TEXT_FAINT"], style.page_colour(theme)))
            )
            text = QFontMetrics(m.day_font).elidedText(
                data.text, Qt.TextElideMode.ElideRight, avail
            )
            painter.drawText(
                QRect(left, rect.bottom() - m.day_h - 4, avail, m.day_h + 2),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                text,
            )
            painter.restore()
            return
        if isinstance(data, _SessionRow):
            self._paint_session(painter, option, index, data, theme, m)
        painter.restore()

    def _paint_session(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
        data: _SessionRow,
        theme: style.Theme,
        m: _RowMetrics,
    ) -> None:
        gap_y = TILE_GAP_Y_PX.value
        pad_x = TILE_PAD_X_PX.value
        pad_y = TILE_PAD_Y_PX.value
        radius = float(TILE_RADIUS_PX.value)
        card = option.rect.adjusted(0, gap_y, 0, -gap_y)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = (
            bool(option.state & QStyle.StateFlag.State_MouseOver)
            or index.row() == self.hovered_row
        )
        focused = bool(option.state & QStyle.StateFlag.State_HasFocus)
        row_bg = _tile_background(theme, active=selected or hovered)
        painter.setBrush(QColor(row_bg))
        if selected:
            border = QColor(theme["FOCUS"] if focused else theme["BORDER"])
            painter.setPen(QPen(border, 1))
        else:
            painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QRectF(card), radius, radius)
        meta_colour = QColor(
            readable_on(theme["TEXT_DIM" if selected else "TEXT_FAINT"], row_bg)
        )
        dim_colour = QColor(readable_on(theme["TEXT_DIM"], row_bg))
        text_colour = QColor(readable_on(theme["TEXT"], row_bg))
        time_x = card.left() + pad_x
        sub_metrics = QFontMetrics(m.sub_font)
        painter.setFont(m.sub_font)
        painter.setPen(meta_colour)
        time_text = sub_metrics.elidedText(
            data.time_range, Qt.TextElideMode.ElideRight, m.time_w
        )
        painter.drawText(
            QRect(time_x, card.top() + pad_y, m.time_w, m.title_h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            time_text,
        )
        body_x = time_x + m.time_w + 12
        body_right = card.right() - pad_x
        body_w = max(0, body_right - body_x)
        has_actions = self.actions_row == index.row() and self.actions_width > 0
        title_right = (
            max(body_x, body_right - self.actions_width) if has_actions else body_right
        )
        y = card.top() + pad_y
        editing_here = self.editing_row == index.row()
        title_h = (
            self.editing_title_h
            if editing_here and self.editing_title_h > 0
            else m.title_h
        )
        if not editing_here:
            painter.setFont(m.title_font)
            painter.setPen(text_colour)
            pencil_w = max(GlyphButton.TARGET, style.px(14) + 10)
            pencil_h = max(GlyphButton.TARGET, m.title_h)
            laid = self.title_pencil_layout(
                option.rect,
                index.row(),
                option.font,
                actions_width=self.actions_width if has_actions else 0,
                pencil_size=QSize(pencil_w, pencil_h),
            )
            if laid is not None:
                title_text, title_rect, pencil_rect = laid
                painter.drawText(
                    title_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    title_text,
                )
                if not has_actions and pencil_rect.right() <= title_right:
                    side = style.px(13)
                    box = QRectF(0, 0, side, side)
                    box.moveCenter(QRectF(pencil_rect).center())
                    rest_ink = QColor(readable_on(theme["TEXT_DIM"], row_bg))
                    rest_ink.setAlphaF(_TITLE_PENCIL_REST_ALPHA)
                    glyphs.paint(painter, Glyph.EDIT, box, rest_ink)
        y += title_h + 4
        meta_right = (
            max(body_x, body_right - self.actions_width)
            if has_actions and self.actions_bottom > y
            else body_right
        )
        x = body_x

        def draw_meta(piece: str, colour: QColor) -> None:
            nonlocal x
            if not piece or x >= meta_right:
                return
            avail = meta_right - x
            if avail <= 0:
                return
            shown = sub_metrics.elidedText(piece, Qt.TextElideMode.ElideRight, avail)
            width = sub_metrics.horizontalAdvance(shown)
            painter.setFont(m.sub_font)
            painter.setPen(colour)
            painter.drawText(
                QRect(x, y, min(width + 2, avail), m.sub_row_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                shown,
            )
            x += width + 8

        if data.live and x + 14 < meta_right:
            dot_y = y + (m.sub_row_h - 8) / 2
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme["SUCCESS"]))
            painter.drawEllipse(QRectF(x, dot_y, 8, 8))
            x += 14
        draw_meta(
            data.length,
            QColor(readable_on(theme["SUCCESS"], row_bg)) if data.live else meta_colour,
        )
        draw_meta(index.data(_AUDIO_ROLE) or "", meta_colour)
        draw_meta(data.app, dim_colour)
        tag_metrics = QFontMetrics(m.tag_font)
        pill_r = min(10.0, m.tag_h / 2)
        for code, name in data.languages:
            pw = tag_metrics.horizontalAdvance(name) + 14
            if x + pw > meta_right:
                break
            pill_bg, pill_fg = tag_colours(code, theme, row_bg)
            pill_rect = QRectF(x, y + (m.sub_row_h - m.tag_h) / 2, pw, m.tag_h)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pill_bg))
            painter.drawRoundedRect(pill_rect, pill_r, pill_r)
            painter.setFont(m.tag_font)
            painter.setPen(QColor(pill_fg))
            painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, name)
            x += pw + 8
        for count in data.counts:
            draw_meta(count, meta_colour)
        if data.pinned:
            draw_meta(_tr("Kept"), QColor(readable_on(theme["ACCENT"], row_bg)))
        y += m.sub_row_h
        if data.note:
            y += 4
            painter.setFont(m.sub_font)
            painter.setPen(dim_colour)
            note_text = sub_metrics.elidedText(
                data.note, Qt.TextElideMode.ElideRight, body_w
            )
            painter.drawText(
                QRect(body_x, y, body_w, m.sub_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                note_text,
            )
            y += m.sub_h
        if data.key_words:
            y += 6
            cx = body_x
            chip_bg = theme["SURFACE_2"] if theme.dark else theme["SURFACE"]
            if chip_bg == row_bg:
                chip_bg = theme["SURFACE_3"] if theme.dark else theme["BG"]
            chip_fg = QColor(readable_on(theme["TEXT_DIM"], chip_bg))
            chip_r = min(10.0, m.chip_h / 2)
            for word in data.key_words:
                cw = sub_metrics.horizontalAdvance(word) + 18
                if cx + cw > body_right:
                    break
                chip_rect = QRectF(cx, y, cw, m.chip_h)
                painter.setBrush(QColor(chip_bg))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(chip_rect, chip_r, chip_r)
                painter.setFont(m.sub_font)
                painter.setPen(chip_fg)
                painter.drawText(chip_rect, Qt.AlignmentFlag.AlignCenter, word)
                cx += cw + 6

    def updateEditorGeometry(
        self,
        editor: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        data = self._row_at(index)
        if not isinstance(data, _SessionRow):
            super().updateEditorGeometry(editor, option, index)
            return
        m = self._metrics(option.font)
        gap_y = TILE_GAP_Y_PX.value
        pad_x = TILE_PAD_X_PX.value
        pad_y = TILE_PAD_Y_PX.value
        card = option.rect.adjusted(0, gap_y, 0, -gap_y)
        left = card.left() + pad_x + m.time_w + 12
        avail_w = max(80, card.right() - pad_x - left)
        height = min(
            max(editor.sizeHint().height(), m.title_h + 6),
            max(1, card.height() - pad_y),
        )
        top = card.top() + pad_y
        editor.setGeometry(QRect(left, top, avail_w, height))


class HistoryPage(QWidget):
    """A cheap, item-view-backed list: Qt creates only visible row delegates."""

    BATCH_SIZE = 1000
    session_wanted = Signal(str)
    links_wanted = Signal(bool)
    latest_session_changed = Signal(object)
    _keep_finished = Signal(object)
    _delete_finished = Signal(object)
    _shared_display_cache: ClassVar[
        dict[
            tuple[SessionHeader, bool, bool, str, int, str],
            tuple[str, str, _SessionRow, str, str],
        ]
    ] = {}

    def __init__(
        self,
        archive: SessionIndex,
        *,
        saved_lines: Callable[[str], Sequence[int]] | None = None,
        vocabulary: Vocabulary | None = None,
        saved_sentences: Callable[[str], Sequence[SavedSentence]] | None = None,
        retention_changed: Callable[[Retention], None] | None = None,
        retention_display_changed: Callable[[KeepFor], None] | None = None,
        prepare_keep_existing: Callable[[], Future[bool]] | None = None,
        prepare_delete_existing: Callable[[], Future[bool]] | None = None,
        supersede_discard: Callable[[str], None] | None = None,
        retention: Retention | None = None,
        now: datetime | Callable[[], datetime] | None = None,
        zone: QTimeZone | None = None,
        start_captioning: Callable[[], None] | None = None,
        save_folder: SaveFolder | None = None,
        caption_look: Callable[[], CaptionLook] | None = None,
        learner: _HistoryLearner | None = None,
        card: LookupCard | None = None,
        say_it: SelectionReading | None = None,
        source_name: Callable[[str], str] | None = None,
        is_live: Callable[[str], bool] | None = None,
        open_live_session: Callable[[str], bool] | None = None,
        open_keep_settings: Callable[[], None] | None = None,
        local_keys: LocalKeys | None = None,
    ) -> None:
        super().__init__()
        self.archive = archive
        self._local_keys = local_keys or LocalKeys()
        self._save_folder = save_folder
        self._caption_look = caption_look
        self._learner = learner
        self._card = card
        self._say_it = say_it
        self._source_name = source_name or archive_source_name
        self._is_live = is_live
        self._open_live_session = open_live_session
        self._archive_dirty = False
        self.read_audio: Callable[[tuple[str, ...]], _AudioRead] | None = None
        self._audio_read: _AudioRead | None = None
        self._recorded_audio: set[str] = set()
        self._marked_audio: set[str] = set()
        self._audio_timer = QTimer(self, singleShot=True)
        self._audio_timer.timeout.connect(self._read_visible_audio)
        self._overlaps: dict[str, tuple[str, ...]] = {}
        self._caption_counts: dict[str, Counter[str]] = {}
        self._recent_headers: list[SessionHeader] | None = None
        self._members: dict[str, tuple[SessionHeader, ...]] = {}
        self.line_speaker: LineSpeaker | None = None
        self.playback_for: Callable[[str], SessionPlayback | None] = lambda _: None
        self.detach_deleted_session: Callable[[str], None] = lambda _: None
        self.finish_deleted_recording: Callable[[str], None] = lambda _: None
        self.finish_deleted_recording_on_close: Callable[[str], None] | None = None
        self._vocabulary = vocabulary
        self._saved_sentences = (
            vocabulary.sentences_saved_in if vocabulary is not None else saved_sentences
        )
        self._saved_lines = (
            vocabulary.saved_sentence_lines if vocabulary is not None else saved_lines
        )
        if vocabulary is not None:
            vocabulary.subscribe(self._learning_changed)
        self.session: SessionPage | None = None
        self._open_session_ids: frozenset[str] = frozenset()
        self._seen_reviews: set[str] = set()
        self._editing = False
        self._undo_session_ids: tuple[str, ...] = ()
        self._finish_undo: Callable[[bool], None] | None = None
        self._run_undo: Callable[[], None] | None = None
        self._finalize_undo_sentences: Callable[[], None] | None = None
        self._retention = retention or Retention()
        self._finite_choice_pending = self._retention.keep_for in (
            KeepFor.DAYS_7,
            KeepFor.DAYS_30,
        )
        self._retention_changed = retention_changed
        self._retention_display_changed = retention_display_changed
        self._prepare_keep_existing = prepare_keep_existing
        self.prepare_delete_existing = prepare_delete_existing
        self._supersede_discard = supersede_discard
        self._pending_keep: Future[bool] | None = None
        self._pending_delete: Future[bool] | None = None
        self._keep_deadline = QTimer(self)
        self._keep_deadline.setSingleShot(True)
        self._keep_deadline.setInterval(5_000)
        self._keep_deadline.timeout.connect(self._cancel_unclaimed_keep)
        self._keep_finished.connect(self._keep_existing_finished)
        self._delete_finished.connect(self._delete_existing_finished)
        self._clock = (
            (lambda: datetime.now(UTC))
            if now is None
            else now
            if callable(now)
            else lambda: now
        )
        self._zone = zone or QTimeZone.systemTimeZone()
        self._titles: dict[str, str] = {}
        self._rows_by_id: dict[str, int] = {}
        self._loaded_headers: list[SessionHeader] = []
        self._has_more = True
        self._display_day: QDate | None = None
        self._day_timer = QTimer(self)
        self._day_timer.setInterval(60_000)
        self._day_timer.timeout.connect(self._refresh_day)
        self._day_timer.start()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self._pages = QStackedWidget(self)
        self._pages.setObjectName("history.pages")
        root.addWidget(self._pages, 1)
        self._index_page = QWidget(self._pages)
        self._pages.addWidget(self._index_page)
        layout = QVBoxLayout(self._index_page)
        layout.setContentsMargins(24, 18, 24, 16)
        layout.setSpacing(8)
        title = QHBoxLayout()
        title.setSpacing(8)
        heading = QLabel(_tr("History"))
        heading.setObjectName("PageTitle")
        title.addWidget(heading, 0, Qt.AlignmentFlag.AlignVCenter)
        title.addStretch()
        self.kept = QLabel()
        self.kept.setProperty("role", "Faint")
        title.addWidget(self.kept, 0, Qt.AlignmentFlag.AlignVCenter)
        self.change = QPushButton(_tr("Change"))
        self.change.setProperty("kind", "ghost")
        self.change.setCursor(Qt.CursorShape.PointingHandCursor)
        title.addWidget(self.change, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(title)
        self.keep_for = DescribedCombo()
        choices = (
            (
                KeepFor.FOREVER,
                _tr("Until you delete them"),
                _tr(
                    "Nothing expires: every session, with its audio, stays in "
                    "History until you delete it."
                ),
            ),
            (
                KeepFor.ASK,
                _tr("Ask before quitting"),
                _tr(
                    "Sessions and their audio are kept while Polyglotic runs. "
                    "When you quit, you choose whether History keeps them."
                ),
            ),
            (
                KeepFor.NEVER,
                _tr("Don't keep"),
                _tr(
                    "New sessions and their audio aren't kept unless you press "
                    "Keep on one. You're asked about the ones already kept."
                ),
            ),
        )
        for value, words, note in choices:
            self.keep_for.add_choice(words, value, note)
        # Restore the saved choice before connecting the change handler.
        shown_choice = (
            KeepFor.FOREVER if self._finite_choice_pending else self._retention.keep_for
        )
        self.keep_for.setCurrentIndex(self.keep_for.findData(shown_choice))
        self._show_keep_choice()
        self.keep_for.hide()
        self.change.clicked.connect(
            open_keep_settings if open_keep_settings is not None else self.keep_for.show
        )
        keep_row = QHBoxLayout()
        keep_row.setContentsMargins(0, 0, 0, 0)
        keep_row.addStretch()
        keep_row.addWidget(self.keep_for)
        layout.addLayout(keep_row)
        self.keep_question = QWidget()
        self.keep_question.setObjectName("history.keep_question")
        self.keep_question.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        question = QHBoxLayout(self.keep_question)
        question.setContentsMargins(12, 8, 12, 8)
        question.setSpacing(8)
        question.addWidget(QLabel(_tr("Delete the sessions already kept?")))
        self.delete_existing = QPushButton(_tr("Delete them"))
        self.keep_existing = QPushButton(_tr("Keep them"))
        question.addWidget(self.delete_existing)
        question.addWidget(self.keep_existing)
        question.addStretch()
        self.keep_question.hide()
        layout.addWidget(self.keep_question)
        search_row = QHBoxLayout()
        search_row.setContentsMargins(0, 0, 0, 0)
        search_row.setSpacing(8)
        self.search = QLineEdit()
        self.search.setAccessibleName(_tr("Search history"))
        self.search.setPlaceholderText(
            _tr("Search names, notes, key words and transcript")
        )
        search_row.addWidget(self.search, 1)
        self.has_saved = QToolButton()
        self.has_saved.setObjectName("history.filter.has_saved")
        self.has_saved.setText(_tr("Has saved"))
        self.has_saved.setProperty("kind", "ghost")
        self.has_saved.setProperty("chip", True)
        self.has_saved.setCheckable(True)
        self.has_saved.setCursor(Qt.CursorShape.PointingHandCursor)
        search_row.addWidget(self.has_saved)
        layout.addLayout(search_row)
        meta_bar = QHBoxLayout()
        meta_bar.setContentsMargins(0, 0, 0, 0)
        meta_bar.setSpacing(8)
        self.space = QLabel()
        self.space.setObjectName("history.space_used")
        self.space.setProperty("role", "Faint")
        meta_bar.addWidget(self.space)
        meta_bar.addStretch()
        self.search_match = QLabel()
        self.search_match.setProperty("role", "Dim")
        self.search_match.hide()
        meta_bar.addWidget(self.search_match)
        layout.addLayout(meta_bar)
        self.list = QListWidget()
        self.list.setObjectName("HistoryList")
        self.list.setAccessibleName(_tr("Sessions"))
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setMouseTracking(True)
        self.list.viewport().setMouseTracking(True)
        self._delegate = _HistoryItemDelegate(self.list)
        self.list.setItemDelegate(self._delegate)
        self._hovered_row: int | None = None
        self._action_row: int | None = None
        self.tile_actions = HistoryTileActions(
            self.list.viewport(),
            on_open=self._open_tile,
            on_rename=self.rename_session,
            on_keep=self.toggle_keep_session,
            on_delete=self._delete_from_tile,
        )
        self._sync_local_keys()
        self._local_keys.watch(self, self._sync_local_keys)
        bind_window_keys(
            self._index_page,
            self._local_keys,
            {
                WindowAction.FIND: self._focus_search,
                WindowAction.RENAME: self._rename_by_key,
            },
        )
        self.tile_actions.escape_pressed.connect(self.list.setFocus)
        self.list.installEventFilter(self)
        self.list.viewport().installEventFilter(self)
        self.tile_actions.installEventFilter(self)
        for button in self.tile_actions.buttons:
            button.installEventFilter(self)
        layout.addWidget(self.list)
        QWidget.setTabOrder(self.change, self.search)
        QWidget.setTabOrder(self.search, self.has_saved)
        QWidget.setTabOrder(self.has_saved, self.list)
        QWidget.setTabOrder(self.list, self.tile_actions.rename_button)
        self.no_matches = QLabel(_tr("No matching sessions."))
        self.no_matches.setObjectName("history.no_matches")
        self.no_matches.setProperty("role", "Dim")
        self.no_matches.hide()
        layout.addWidget(self.no_matches)
        self.empty = QWidget()
        empty_layout = QVBoxLayout(self.empty)
        empty_layout.setContentsMargins(0, 12, 0, 0)
        empty_layout.setSpacing(10)
        empty_layout.addWidget(QLabel(_tr("Your captioned sessions will appear here.")))
        self.start_captioning = QPushButton(_tr("Start captioning"))
        self.start_captioning.setCursor(Qt.CursorShape.PointingHandCursor)
        empty_layout.addWidget(self.start_captioning, 0, Qt.AlignmentFlag.AlignLeft)
        empty_layout.addStretch()
        self.empty.hide()
        layout.addWidget(self.empty)
        if start_captioning is not None:
            self.start_captioning.clicked.connect(start_captioning)
        self.search.textChanged.connect(self._refilter)
        self.has_saved.toggled.connect(self._rebuild_rows)
        self.keep_for.currentIndexChanged.connect(self._keep_choice_changed)
        self.delete_existing.clicked.connect(self._delete_existing)
        self.keep_existing.clicked.connect(self._keep_existing)
        self.list.itemChanged.connect(self._renamed)
        self.list.itemDelegate().closeEditor.connect(self._editor_closed)
        self.list.itemActivated.connect(self._activate_session)
        self.list.currentItemChanged.connect(self._selection_changed)
        self.list.itemSelectionChanged.connect(self._selection_changed)
        self.list.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self.refresh()
        if self._finite_choice_pending:
            self.keep_question.show()

    def _pin_mode(self) -> bool:
        return self._finite_choice_pending or self.keep_for.currentData() is KeepFor.ASK

    def _is_kept(self, session_id: str | None) -> bool:
        members = self._members.get(session_id or "", ())
        return bool(members) and all(member.keep for member in members)

    def _can_keep(self, session_id: str | None) -> bool:
        members = self._members.get(session_id or "", ())
        return bool(members) and self._pin_mode()

    def _session_id_at(self, row: int | None) -> str | None:
        if row is None or not (0 <= row < self.list.count()):
            return None
        item = self.list.item(row)
        if item is None:
            return None
        session_id = item.data(Qt.ItemDataRole.UserRole)
        return str(session_id) if session_id else None

    def _select_first_session(self) -> None:
        for row in range(self.list.count()):
            if self._session_id_at(row) is not None:
                self.list.setCurrentRow(row)
                return

    def _active_action_row(self) -> int | None:
        if self._editing or self.list.isHidden():
            return None
        if (
            self.tile_actions.has_child_focus()
            and self._session_id_at(self._action_row) is not None
        ):
            return self._action_row
        if self._session_id_at(self._hovered_row) is not None:
            return self._hovered_row
        current = self.list.currentRow()
        if self._session_id_at(current) is not None:
            return current
        return None

    def _repaint_row(self, row: int | None) -> None:
        if row is not None and 0 <= row < self.list.count():
            self.list.viewport().update(self.list.visualItemRect(self.list.item(row)))

    def _clear_tile_actions(self, *, keep_target: bool = False) -> None:
        previous = self._delegate.actions_row
        self._action_row = None
        self._delegate.actions_row = None
        self._delegate.actions_width = 0
        self._delegate.actions_bottom = 0
        if not keep_target:
            self.tile_actions.session_id = None
        if not self.tile_actions.isHidden():
            self.tile_actions.hide()
        if not self.tile_actions.rename_button.isHidden():
            self.tile_actions.rename_button.hide()
        self._repaint_row(previous)

    def _sync_tile_actions(self) -> None:
        row = self._active_action_row()
        if row is None:
            if (
                self._action_row is not None
                or not self.tile_actions.isHidden()
                or not self.tile_actions.rename_button.isHidden()
            ):
                self._clear_tile_actions()
            return
        session_id = self._session_id_at(row)
        if session_id is None:
            self._clear_tile_actions()
            return
        previous = self._delegate.actions_row
        self._action_row = row
        theme = style.current()
        self.tile_actions.dress(_tile_background(theme, active=True))
        self.tile_actions.sync(
            session_id,
            can_keep=self._can_keep(session_id),
            kept=self._is_kept(session_id),
        )
        item = self.list.item(row)
        rect = self.list.visualItemRect(item)
        viewport_rect = self.list.viewport().rect()
        rename_btn = self.tile_actions.rename_button
        if self.list.isVisible():
            if rect.isEmpty() or not rect.intersects(viewport_rect):
                self._clear_tile_actions()
                return
            gap_y = TILE_GAP_Y_PX.value
            inset = TILE_ACTION_INSET_PX.value
            card = rect.adjusted(0, gap_y, 0, -gap_y)
            x = max(
                card.left() + inset, card.right() - inset - self.tile_actions.width()
            )
            # Centred on the title's line, as the mock's `.ops` sit by the name.
            title_h = self._delegate.title_height(self.list.font())
            centred = TILE_PAD_Y_PX.value + (title_h - self.tile_actions.height()) // 2
            y = card.top() + max(gap_y, centred)
            self.tile_actions.move(x, y)
            actions_width = self.tile_actions.width() + inset + 8
            self._delegate.actions_row = row
            self._delegate.actions_width = actions_width
            self._delegate.actions_bottom = y + self.tile_actions.height()
            laid = self._delegate.title_pencil_layout(
                rect,
                row,
                self.list.font(),
                actions_width=actions_width,
                pencil_size=rename_btn.sizeHint(),
            )
            if laid is not None:
                _, _, pencil_rect = laid
                rename_btn.setGeometry(pencil_rect)
        else:
            self._delegate.actions_row = row
            self._delegate.actions_width = self.tile_actions.width() + 16
            self._delegate.actions_bottom = 0
        if self.tile_actions.isHidden():
            self.tile_actions.show()
        self.tile_actions.raise_()
        if rename_btn.isHidden():
            rename_btn.show()
        rename_btn.raise_()
        if previous != row:
            self._repaint_row(previous)
        self._repaint_row(row)

    def _on_scroll(self, value: int) -> None:
        if self._action_row is not None or not self.tile_actions.isHidden():
            self._sync_tile_actions()
        self._load_more_at_end(value)
        self.refresh_audio()

    def archive_changed(self, session_id: str) -> None:
        """Coalesce writes while away. Ordinary extra lines need no list rebuild."""
        if session_id in self._rows_by_id and not self.search.text().strip():
            if self._is_live is not None and self._is_live(session_id):
                return
            # An earlier refresh can already include this queued commit.
            if self.archive.get_session(session_id) in self._members[session_id]:
                return
        self._archive_dirty = True
        if self.isVisible() and not self._editing:
            self._refresh_archive()

    def _refresh_archive(self) -> None:
        selected = self._selected_id()
        scroll = self.list.verticalScrollBar().value()
        self.refresh()
        self._restore_index(selected, scroll)

    def refresh_audio(self) -> None:
        if self.read_audio is not None and self.isVisible() and not self._editing:
            self._audio_timer.start(0)

    def forget_audio(self, session_id: str) -> None:
        # A read submitted before deletion may still report either recording.
        self._audio_read = None
        active = self._marked_audio - self._recorded_audio - {session_id}
        self._update_audio_marks(active, self._recorded_audio - {session_id})
        self.refresh_audio()

    def _read_visible_audio(self) -> None:
        if self.read_audio is None or not self.isVisible() or self._editing:
            return
        viewport = self.list.viewport().rect()
        first = self.list.indexAt(viewport.topLeft()).row()
        sessions: list[str] = []
        for row in range(max(0, first), self.list.count()):
            item = self.list.item(row)
            if self.list.visualItemRect(item).top() > viewport.bottom():
                break
            if session := item.data(Qt.ItemDataRole.UserRole):
                sessions.extend(member.id for member in self._members[session])
        if sessions:
            if self._audio_read is not None:
                self._audio_read.cancel()
            self._audio_read = self.read_audio(tuple(sessions))
            self._audio_read.add_done_callback(
                lambda result: QTimer.singleShot(
                    0, self, lambda: self._show_audio(result)
                )
            )

    def _show_audio(self, result: _AudioRead) -> None:
        if result is not self._audio_read or self._editing or not self.isVisible():
            return
        self._audio_read = None
        self._update_audio_marks(*result.result())

    def _update_audio_marks(self, active: set[str], recorded: set[str]) -> None:
        for session in active | recorded | self._marked_audio:
            row = self._rows_by_id.get(session)
            if row is None:
                continue
            item = self.list.item(row)
            ids = {h.id for h in self._members[session]}
            label = ""
            if ids & active:
                label = _tr("Recording")
            elif ids & recorded:
                label = _tr("Recorded audio")
            previous = item.data(_AUDIO_ROLE) or ""
            if label != previous:
                item.setData(_AUDIO_ROLE, label)
                suffix = " · " + previous if previous else ""
                text = item.text().removesuffix(suffix)
                item.setText(text + " · " + label if label else text)
        self._marked_audio = active | recorded
        self._recorded_audio = recorded

    def sizeHint(self) -> QSize:
        return QSize(960, 680)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._archive_dirty and not self._editing:
            self._refresh_archive()
        self.refresh_audio()
        if self._action_row is not None or self._selected_id() in self._rows_by_id:
            self._sync_tile_actions()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if (
            event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange)
            and self.session is not None
        ):
            self.session.set_theme(style.current())

    def _pointer_over_tile_controls(self) -> bool:
        return (self.tile_actions.isVisible() and self.tile_actions.underMouse()) or (
            self.tile_actions.rename_button.isVisible()
            and self.tile_actions.rename_button.underMouse()
        )

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if watched is self.list.viewport():
            if kind == QEvent.Type.MouseMove:
                pos = cast(QMouseEvent, event).position().toPoint()
                item = self.list.itemAt(pos)
                row = (
                    self.list.row(item)
                    if item is not None and item.data(Qt.ItemDataRole.UserRole)
                    else None
                )
                if row != self._hovered_row:
                    old = self._hovered_row
                    self._hovered_row = row
                    self._delegate.hovered_row = row
                    self._repaint_row(old)
                    self._repaint_row(row)
                    self._sync_tile_actions()
            elif kind == QEvent.Type.Leave:
                if not self._pointer_over_tile_controls():
                    old = self._hovered_row
                    self._hovered_row = None
                    self._delegate.hovered_row = None
                    self._repaint_row(old)
                    self._sync_tile_actions()
            elif kind == QEvent.Type.Resize:
                self.refresh_audio()
                if self._action_row is not None:
                    self._sync_tile_actions()
        elif (
            watched in (self.tile_actions, self.tile_actions.rename_button)
            and kind == QEvent.Type.Leave
        ):
            if (
                not self.list.viewport().underMouse()
                and not self._pointer_over_tile_controls()
            ):
                old = self._hovered_row
                self._hovered_row = None
                self._delegate.hovered_row = None
                self._repaint_row(old)
                self._sync_tile_actions()
        elif watched is self.session and kind == QEvent.Type.KeyPress:
            key_event = cast(QKeyEvent, event)
            if not focus_is_typing() and is_undo_key(key_event) and self.undo_delete():
                key_event.accept()
                return True
        elif watched is self.list:
            if kind == QEvent.Type.KeyPress:
                key_event = cast(QKeyEvent, event)
                if not self._editing and not focus_is_typing():
                    if is_undo_key(key_event) and self.undo_delete():
                        key_event.accept()
                        return True
                    if is_delete_key(key_event):
                        self.delete_current()
                        key_event.accept()
                        return True
                    if (
                        key_event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                        and (
                            key_event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
                        )
                        == Qt.KeyboardModifier.NoModifier
                        and (item := self.list.currentItem()) is not None
                        and bool(item.flags() & Qt.ItemFlag.ItemIsEnabled)
                    ):
                        # Cocoa uses Return to edit a list item rather than
                        # activating it; emit itemActivated once on every OS.
                        self.list.itemActivated.emit(item)
                        key_event.accept()
                        return True
            elif kind == QEvent.Type.FocusIn:
                focus_event = cast(QFocusEvent, event)
                if (
                    focus_event.reason() != Qt.FocusReason.MouseFocusReason
                    and self._selected_id() not in self._rows_by_id
                ):
                    self._select_first_session()
                self._sync_tile_actions()
            elif kind == QEvent.Type.FocusOut:
                self._sync_tile_actions()
        elif watched in self.tile_actions.buttons and kind in (
            QEvent.Type.FocusIn,
            QEvent.Type.FocusOut,
        ):
            self._sync_tile_actions()
        return super().eventFilter(watched, event)

    def _selection_changed(self) -> None:
        """Keep the active tile's action strip synchronized with selection."""
        self._sync_tile_actions()

    def _show_keep_choice(self) -> None:
        keep_for = self.keep_for.currentData()
        if self._finite_choice_pending:
            self.kept.setText(
                pc_or_mac(_tr("On this PC only"), _tr("On this Mac only"))
            )
            return
        policy = (
            _tr("Kept until you delete them")
            if keep_for is KeepFor.FOREVER
            else _tr("Ask before quitting")
            if keep_for is KeepFor.ASK
            else _tr("Not kept")
            if keep_for is KeepFor.NEVER
            else _trn("Kept for %n days", keep_for.value)
        )
        self.kept.setText(
            pc_or_mac(
                _tr("On this PC only · {policy}"),
                _tr("On this Mac only · {policy}"),
            ).format(policy=policy)
        )

    def discard_on_quit(self) -> bool:
        choice = QMessageBox(
            QMessageBox.Icon.Question,
            _tr("Keep these sessions in History?"),
            "",
            parent=self.window(),
        )
        choice.setObjectName("history.ask_before_quit")
        keep = choice.addButton(_tr("Keep them"), QMessageBox.ButtonRole.AcceptRole)
        discard = choice.addButton(
            _tr("Don't keep"), QMessageBox.ButtonRole.DestructiveRole
        )
        choice.setDefaultButton(keep)
        choice.setEscapeButton(keep)
        choice.exec()
        return choice.clickedButton() is discard

    def quit_with_failed_discard(self) -> bool:
        choice = QMessageBox(
            QMessageBox.Icon.Warning,
            _tr("History"),
            _tr(
                "The session could not be deleted and may still be in History after you quit."
            ),
            parent=self.window(),
        )
        choice.setObjectName("history.unresolved_discard_on_quit")
        cancel = choice.addButton(_tr("Cancel"), QMessageBox.ButtonRole.RejectRole)
        quit_anyway = choice.addButton(
            _tr("Quit anyway"), QMessageBox.ButtonRole.DestructiveRole
        )
        choice.setDefaultButton(cancel)
        choice.setEscapeButton(cancel)
        choice.exec()
        return choice.clickedButton() is quit_anyway

    def _learning_changed(self, event: LearningEvent | VocabularyChanged) -> None:
        """Repaint only the open transcript when its saved sentences change."""
        if (
            isinstance(event, VocabularyChanged)
            and event.what is Changed.SENTENCES
            and self.session is not None
        ):
            self.session.refresh_saved_marks()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._close_session()
        if self._vocabulary is not None:
            self._vocabulary.unsubscribe(self._learning_changed)
            self._vocabulary = None
        super().closeEvent(event)

    def _activate_session(self, item: QListWidgetItem) -> None:
        session_id = item.data(Qt.ItemDataRole.UserRole)
        if not session_id:
            return
        self._open_tile(str(session_id))

    def open_session(
        self,
        session_id: str,
        line: int | None = None,
        *,
        open_saved: bool = False,
        return_to: Callable[[], None] | None = None,
        replay_in: TranscriptWindow | None = None,
    ) -> bool:
        """Open a kept transcript, optionally at one durable line.

        ``return_to`` lets Words or a caption-window list restore its own page;
        without one, Back restores this index's selection and scroll.
        """
        header = self.archive.get_session(session_id)
        if header is None or (
            replay_in is not None
            and (line is None or header.source_id != str(replay_in.transcript.source))
        ):
            return False
        members: tuple[SessionHeader, ...] = (header,)
        group = None
        if replay_in is None:
            members = self._resolve_session_members(session_id, header)
            names = {member.id: self._display_source(member) for member in members}
            if len(members) > 1:
                group = GroupTranscript(self.archive, members, names)
                if line is not None:
                    line = group.number(session_id, line)
                    if line is None:
                        return False
                header = summarize(members, names, self._caption_counts)
            else:
                header = replace(header, source_id=names[header.id])
        is_live = any(is_live_session(member, self._is_live) for member in members)
        if (
            is_live
            and line is None
            and replay_in is None
            and not open_saved
            and self._open_live_session is not None
            and self._open_live_session(session_id)
        ):
            return True
        check = getattr(self.archive, "check", None)
        if check is not None:
            for member in members:
                check(member.id)
        selected = self._selected_id()
        scroll = self.list.verticalScrollBar().value()
        embed = replay_in is None and (
            self.parentWidget() is not None or self.isVisible()
        )
        owner = replay_in if replay_in is not None else self.window()
        playback = self.playback_for(session_id)
        if replay_in is not None and playback is None:
            return False
        playback_id = session_id
        if playback is None and group is not None:
            for member in members:
                if member.id != session_id and (other := self.playback_for(member.id)):
                    playback, playback_id = other, member.id
                    break
        session = SessionPage(
            self.archive,
            header,
            at_line=line,
            group=group,
            playback_session_id=playback_id,
            saved_lines=self._saved_lines,
            now=self._clock,
            zone=self._zone,
            owner=self._pages if embed else owner,
            as_window=not embed,
            session_state="live" if is_live else None,
            playback=playback,
            playback_for=self.playback_for if group is not None else None,
            delete_session=lambda: self._delete_open_session(session_id),
            save_folder=self._save_folder,
            look=self._caption_look() if self._caption_look is not None else None,
            learner=self._learner,
            card=self._card,
            say_it=self._say_it,
            line_speaker=self.line_speaker,
            saved_sentences=(
                tuple(
                    sentence
                    for member in members
                    for sentence in self._saved_sentences(member.id)
                )
                if self._saved_sentences is not None
                else ()
            ),
            saved_sentences_for=self._saved_sentences,
            open_saved=open_saved,
            review_seen=header.id in self._seen_reviews,
            local_keys=self._local_keys,
        )
        self._seen_reviews.add(header.id)
        if line is not None and (
            session.transcript.currentRow() < 0
            or (replay_in is not None and not session.play_recorded_line(line))
        ):
            session.close()
            session.deleteLater()
            return False

        def restore_origin() -> None:
            if self.session is not session:
                return
            session.removeEventFilter(self)
            self.session = None
            self._open_session_ids = frozenset()
            if self._pages.indexOf(session) >= 0:
                self._pages.removeWidget(session)
                self._pages.setCurrentWidget(self._index_page)
            session.deleteLater()
            self.refresh_audio()
            if return_to is not None:
                return_to()
            elif replay_in is None:
                self._restore_index(selected, scroll)
                if selected == session_id and selected in self._rows_by_id:
                    center = self.list.visualRect(self.list.currentIndex()).center()
                    if not self.list.viewport().rect().contains(center):
                        self.list.scrollToItem(self.list.currentItem())
                self.list.setFocus(Qt.FocusReason.OtherFocusReason)
            if replay_in is None and owner.isVisible():
                owner.raise_()
                owner.activateWindow()

        self._close_session()
        self.session = session
        self._open_session_ids = frozenset(member.id for member in members)
        session.installEventFilter(self)
        session.links_wanted.connect(self.links_wanted)
        session.pop_out_wanted.connect(lambda s=session: self._pop_out_session(s))
        session.closed.connect(restore_origin)
        if replay_in is not None:
            replay_in.show_recorded(session)
        elif embed:
            self._pages.addWidget(session)
            self._pages.setCurrentWidget(session)
            session.transcript.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            session.show()
            session.activateWindow()
        return True

    def _pop_out_session(self, session: SessionPage) -> None:
        if self.session is not session:
            return
        if self._pages.indexOf(session) >= 0:
            self._pages.removeWidget(session)
            self._pages.setCurrentWidget(self._index_page)
        session.pop_out()

    def mark_session_ended(self, session_id: str) -> bool:
        """Keep an open live SessionPage visible and mark it Ended."""
        if self.session is None or session_id not in self._open_session_ids:
            return False
        self.session.mark_ended()
        return True

    def use_say_it(self, reading: SelectionReading | None) -> None:
        self._say_it = reading
        if self.session is not None:
            self.session.transcript.use_say_it(reading)

    def _close_session(self) -> None:
        session, self.session = self.session, None
        self._open_session_ids = frozenset()
        if session is not None:
            session.removeEventFilter(self)
            if self._pages.indexOf(session) >= 0:
                self._pages.removeWidget(session)
                self._pages.setCurrentWidget(self._index_page)
            session.close()
            session.deleteLater()

    def _delete_open_session(self, session_id: str) -> None:
        self.delete_session(session_id)

    def follow_look(self, look: CaptionLook) -> None:
        """Follow caption look changes in any open SessionPage."""
        if self.session is not None:
            self.session.follow_look(look)

    def search_for(self, query: str) -> None:
        """Show kept sessions matching `query` without storing anything (2909)."""
        self._close_session()
        self.search.setText(query)
        self.search.setFocus(Qt.FocusReason.OtherFocusReason)

    def _restore_index(self, selected: str | None, scroll: int) -> None:
        bar = self.list.verticalScrollBar()
        with QSignalBlocker(bar):
            self._select_session(selected)
            bar.setValue(scroll)

    def _select_session(self, session_id: str | None) -> None:
        if (row := self._rows_by_id.get(session_id or "")) is not None:
            self.list.setCurrentRow(row)

    def _selected_id(self) -> str | None:
        return self._session_id_at(self.list.currentRow())

    def _selected_session_ids(self) -> tuple[str, ...]:
        rows = sorted({self.list.row(item) for item in self.list.selectedItems()})
        return tuple(
            session_id
            for row in rows
            if (session_id := self._session_id_at(row)) is not None
        )

    def _vocabularies(self) -> tuple[Vocabulary, ...]:
        found: list[Vocabulary] = []
        seen: set[int] = set()
        if self._vocabulary is not None:
            seen.add(id(self._vocabulary))
            found.append(self._vocabulary)
        if self._learner is not None:
            for each in self._learner.every:
                vocab = each.vocabulary
                if id(vocab) not in seen:
                    seen.add(id(vocab))
                    found.append(vocab)
        return tuple(found)

    def _open_tile(self, session_id: str) -> None:
        self.session_wanted.emit(session_id)
        self.open_session(session_id)

    def _sync_local_keys(self) -> None:
        self.tile_actions.set_rename_key(
            self._local_keys.window_key_label(WindowAction.RENAME)
        )

    def _focus_search(self) -> None:
        self.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search.selectAll()

    def _rename_by_key(self) -> bool:
        if self._editing or self._selected_id() is None:
            return False
        self.rename_current()
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        window_action = self._local_keys.window_action(self, event)
        if window_action is WindowAction.FIND:
            self._focus_search()
            event.accept()
            return
        if window_action is WindowAction.RENAME and self._rename_by_key():
            event.accept()
            return
        if not self._editing and not focus_is_typing():
            if is_undo_key(event) and self.undo_delete():
                event.accept()
                return
            if is_select_all_key(event) and self.list.isVisible():
                self.list.selectAll()
                event.accept()
                return
            if is_delete_key(event) and (
                self.list.hasFocus() or self.tile_actions.has_child_focus()
            ):
                self.delete_current()
                event.accept()
                return
        super().keyPressEvent(event)

    def rename_current(self) -> None:
        session_id = self._selected_id()
        if session_id is not None:
            self.rename_session(session_id)

    def rename_session(self, session_id: str) -> None:
        row = self._rows_by_id.get(session_id)
        if row is None:
            return
        item = self.list.item(row)
        if item is None or not item.data(Qt.ItemDataRole.UserRole):
            return
        if self.list.currentRow() != row:
            self.list.setCurrentRow(row)
        target_id = str(item.data(Qt.ItemDataRole.UserRole))
        self.list.blockSignals(True)
        item.setText(self._titles[target_id])
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        self.list.blockSignals(False)
        self._editing = True
        self.tile_actions.session_id = target_id
        self._clear_tile_actions(keep_target=True)
        self._delegate.editing_row = row
        self.list.editItem(item)
        editor = self.list.findChild(QLineEdit)
        if editor is not None:
            editor.setAccessibleName(_tr("Session name"))
            title_h = self._delegate.title_height(self.list.font())
            editor_h = max(editor.sizeHint().height(), title_h + 6)
            self._delegate.editing_title_h = editor_h
            base_h = self._delegate.row_height(row)
            extra = max(0, editor_h - title_h)
            hint = QSize(0, max(base_h + extra, editor_h + TILE_PAD_Y_PX.value * 2))
            self.list.blockSignals(True)
            item.setSizeHint(hint)
            self.list.blockSignals(False)
            self.list.doItemsLayout()

    def _renamed(self, item: QListWidgetItem) -> None:
        session_id = item.data(Qt.ItemDataRole.UserRole)
        if session_id and self._editing:
            # The editable text is only the name; the row is rebuilt once its editor closes.
            for member in self._members[session_id]:
                self.archive.update_session(member.id, title=item.text())

    def _editor_closed(self) -> None:
        """Rebuild the edited row whether the name was kept (Enter) or left (Esc)."""
        if not self._editing:
            return
        session_id = self._selected_id()
        self._editing = False
        self._delegate.editing_row = None
        self._delegate.editing_title_h = 0
        self.refresh()
        self._select_session(session_id)

    def _delete_from_tile(self, session_id: str) -> None:
        selected = self._selected_session_ids()
        if len(selected) > 1 and session_id in selected:
            self.delete_sessions(selected)
            return
        self.delete_sessions((session_id,))

    def delete_current(self) -> None:
        selected = self._selected_session_ids()
        if selected:
            self.delete_sessions(selected)
            return
        session_id = self._selected_id()
        if session_id is not None:
            self.delete_sessions((session_id,))

    def delete_session(self, session_id: str) -> None:
        self.delete_sessions((session_id,))

    def _confirm_delete_sessions(
        self, count: int, *, excluded_live: int = 0
    ) -> tuple[bool, bool]:
        title = (
            _tr("Delete this session?")
            if count == 1
            else _trn("Delete %n sessions?", count)
        )
        body = _tr(
            "Their transcripts and recordings will be deleted. "
            "Saved sentences and their audio stay."
        )
        parent = (
            self.session
            if self.session is not None and self.session.isVisible()
            else self.window()
        )
        choice = QMessageBox(QMessageBox.Icon.Warning, title, title, parent=parent)
        choice.setObjectName("history.confirm_delete_sessions")
        if excluded_live:
            body += "\n\n" + _tr("Live sessions can't be deleted and were left out.")
        choice.setInformativeText(body)
        checkbox = QCheckBox(
            _tr("Also delete saved sentences from these sessions, with their audio"),
            choice,
        )
        checkbox.setObjectName("history.confirm_delete_saved_sentences")
        checkbox.setChecked(False)
        choice.setCheckBox(checkbox)
        delete_button = choice.addButton(
            _tr("Delete"), QMessageBox.ButtonRole.DestructiveRole
        )
        cancel_button = choice.addButton(
            _tr("Cancel"), QMessageBox.ButtonRole.RejectRole
        )
        choice.setDefaultButton(cancel_button)
        choice.setEscapeButton(cancel_button)
        choice.exec()
        confirmed = choice.clickedButton() is delete_button
        delete_saved = checkbox.isChecked()
        choice.deleteLater()
        if parent.isVisible():
            parent.activateWindow()
        return confirmed, delete_saved

    def _resolve_session_members(
        self, session_id: str, header: SessionHeader | None = None
    ) -> tuple[SessionHeader, ...]:
        if members := self._members.get(session_id):
            return members
        if header is None:
            header = self.archive.get_session(session_id)
            if header is None:
                return ()
        ids = self._overlaps.get(session_id, ())
        return tuple(
            member
            for key in ids
            if (member := self.archive.get_session(key)) is not None
        ) or (header,)

    def delete_sessions(self, session_ids: Sequence[str]) -> None:
        if self._editing:
            self._editing = False
            self._delegate.editing_row = None
            self._delegate.editing_title_h = 0
        members_by_id = dict(self._members)
        for session_id in session_ids:
            if session_id not in members_by_id and (
                resolved := self._resolve_session_members(session_id)
            ):
                members_by_id.update(
                    dict.fromkeys(
                        (session_id, *(member.id for member in resolved)), resolved
                    )
                )
        plan = plan_session_deletion(session_ids, members_by_id, self._is_live)
        if not plan.members:
            if plan.excluded_live:
                show_toast(_tr("Live sessions can't be deleted."), self)
            return
        confirmed, delete_saved = self._confirm_delete_sessions(
            len(plan.members), excluded_live=plan.excluded_live
        )
        if not confirmed:
            return
        if self.session is not None and (
            self._open_session_ids & {member.id for member in plan.members}
        ):
            self._close_session()
        deleted: list[DeletedSession] = []
        for member in plan.members:
            if self._supersede_discard is not None:
                self._supersede_discard(member.id)
            try:
                snapshot = self.archive.delete_session_for_undo(member.id)
            except HistoryDeleteError:
                failed: list[DeletedSession] = []
                for item in deleted:
                    try:
                        self.archive.restore_session(item)
                    except HistoryRestoreError:
                        failed.append(item)
                deleted = failed
                if not deleted:
                    show_toast(delete_failed_notice(), self)
                break
            if snapshot is not None:
                deleted.append(snapshot)
        if deleted:
            removed_sentences: list[tuple[Vocabulary, SavedSentence]] = []
            if delete_saved:
                deleted_ids = {item.header.id for item in deleted}
                for vocab in self._vocabularies():
                    for sid in deleted_ids:
                        for sentence in vocab.sentences_saved_in(sid):
                            vocab.unsave_sentence(sentence.id, keep_clip=True)
                            removed_sentences.append((vocab, sentence))
            for item in deleted:
                self.detach_deleted_session(item.header.id)
            self.refresh()
            self._offer_delete_undo(tuple(deleted), tuple(removed_sentences))

    def undo_delete(self) -> bool:
        """Undo the latest session deletion batch if Undo is still open."""
        action = self._run_undo
        if action is None:
            return False
        action()
        return True

    def _offer_delete_undo(
        self,
        deleted: tuple[DeletedSession, ...],
        removed_sentences: tuple[tuple[Vocabulary, SavedSentence], ...] = (),
    ) -> None:
        previous_undo, self._finish_undo = self._finish_undo, None
        if previous_undo is not None:
            previous_undo(False)
        session_ids = tuple(item.header.id for item in deleted)
        self._undo_session_ids = session_ids
        settled = False

        def finalize_sentences() -> None:
            for vocab, sentence in removed_sentences:
                vocab.delete_sentence_clip(sentence.id)

        def finish(closing: bool = False) -> None:
            nonlocal settled
            if settled:
                return
            settled = True
            if self._undo_session_ids == session_ids:
                self._undo_session_ids = ()
            if self._finish_undo is finish:
                self._finish_undo = None
            if self._run_undo is undo:
                self._run_undo = None
            if self._finalize_undo_sentences is finalize_sentences:
                self._finalize_undo_sentences = None
            for item in deleted:
                if item.owns_audio_deletion:
                    if closing and self.finish_deleted_recording_on_close is not None:
                        self.finish_deleted_recording_on_close(item.header.id)
                    else:
                        self.finish_deleted_recording(item.header.id)
            finalize_sentences()

        def undo() -> None:
            nonlocal settled
            if self._undo_session_ids != session_ids:
                return
            settled = True
            self._undo_session_ids = ()
            if self._finish_undo is finish:
                self._finish_undo = None
            if self._run_undo is undo:
                self._run_undo = None
            if self._finalize_undo_sentences is finalize_sentences:
                self._finalize_undo_sentences = None
            if (active := current_toast()) is not None and active.text() == message:
                active.dismiss()
            failed: list[DeletedSession] = []
            for item in deleted:
                try:
                    self.archive.restore_session(item)
                except HistoryRestoreError:
                    failed.append(item)
            failed_ids = {item.header.id for item in failed}
            remaining_sentences: list[tuple[Vocabulary, SavedSentence]] = []
            for vocab, sentence in removed_sentences:
                if sentence.session_id in failed_ids:
                    remaining_sentences.append((vocab, sentence))
                else:
                    vocab.restore_sentence(sentence)
            self.refresh()
            if failed:
                self._offer_delete_undo(tuple(failed), tuple(remaining_sentences))

        self._finish_undo = finish
        self._run_undo = undo
        self._finalize_undo_sentences = finalize_sentences
        message = (
            _tr("Session deleted — Undo")
            if len(deleted) == 1
            else _trn("%n sessions deleted — Undo", len(deleted))
        )
        toast = show_toast(
            message,
            self,
            duration=UNDO_TOAST_SEC.value,
            action=undo,
            expired=finish,
        )

        def check_replaced_toast() -> None:
            if (
                self._undo_session_ids != session_ids
                or current_toast() is not toast
                or toast.text() != message
            ):
                finish()

        QTimer.singleShot(
            round(UNDO_TOAST_SEC.value * 1000), self, check_replaced_toast
        )

    def _finalize_pending_undo(self, *, closing: bool = False) -> None:
        had_undo = bool(self._undo_session_ids)
        finish_undo, self._finish_undo = self._finish_undo, None
        self._undo_session_ids = ()
        self._run_undo = None
        finalize_sentences, self._finalize_undo_sentences = (
            self._finalize_undo_sentences,
            None,
        )
        if finish_undo is not None:
            finish_undo(closing)
        elif finalize_sentences is not None:
            finalize_sentences()
        if (toast := current_toast()) and (
            had_undo or toast.text() == _tr("Session deleted — Undo")
        ):
            toast.dismiss()

    def prepare_delete_all(self) -> tuple[str, ...]:
        """Release the open player and close any pending session Undo."""
        self._close_session()
        session_ids, self._undo_session_ids = self._undo_session_ids, ()
        self._finish_undo = None
        self._run_undo = None
        finalize_sentences, self._finalize_undo_sentences = (
            self._finalize_undo_sentences,
            None,
        )
        if finalize_sentences is not None:
            finalize_sentences()
        if (toast := current_toast()) and session_ids:
            toast.dismiss()
        return session_ids

    def keep_current(self) -> None:
        session_id = self._selected_id()
        if session_id is not None:
            self.keep_session(session_id)

    def keep_session(self, session_id: str) -> None:
        members = self._members.get(session_id)
        if not members:
            return
        for member in members:
            if self._supersede_discard is not None:
                self._supersede_discard(member.id)
            self.archive.set_session_kept(member.id, True)
        self.refresh()
        self._select_session(session_id)

    def toggle_keep_session(self, session_id: str) -> None:
        members = self._members.get(session_id)
        if not members:
            return
        if all(member.keep for member in members):
            for member in members:
                self.archive.set_session_kept(member.id, False)
            self.refresh()
            self._select_session(session_id)
            return
        self.keep_session(session_id)

    def _refresh_pin_state(self) -> None:
        selected = self._selected_id()
        scroll = self.list.verticalScrollBar().value()
        self._rebuild_rows()
        if selected is not None:
            self._restore_index(selected, scroll)
        self._selection_changed()

    def _keep_choice_changed(self) -> None:
        if self._pending_keep is not None:
            return
        self._show_keep_choice()
        self._refresh_pin_state()
        choice = self.keep_for.currentData()
        if choice is None:
            return
        needs_confirmation = choice is KeepFor.NEVER and bool(
            self.archive.list_sessions(limit=1)
        )
        self.keep_question.setVisible(needs_confirmation)
        if not needs_confirmation and choice is not self._retention.keep_for:
            self._apply_retention(choice)

    def _apply_retention(self, keep_for: KeepFor) -> None:
        self._retention = Retention(keep_for, self._retention.never_keep_from)
        if self._retention_changed is not None:
            self._retention_changed(self._retention)
            return
        setter = getattr(self.archive, "set_retention", None)
        if setter is not None:
            setter(self._retention, datetime.now(UTC), delete_existing=False)

    def _delete_existing(self) -> None:
        if self._pending_delete is not None:
            return
        self._finalize_pending_undo()
        if self.prepare_delete_existing is not None:
            self._start_existing_action(self.prepare_delete_existing(), keep=False)
            return
        self._finish_existing_action(True, keep=False)

    def _delete_existing_finished(self, pending: Future[bool]) -> None:
        self._existing_action_finished(pending, keep=False)

    def _keep_existing(self) -> None:
        if self._pending_keep is not None:
            return
        if self._prepare_keep_existing is None:
            self._finish_existing_action(
                self.archive.set_all_sessions_kept(), keep=True
            )
            return
        self._start_existing_action(self._prepare_keep_existing(), keep=True)
        self._keep_deadline.start()

    def _start_existing_action(self, pending: Future[bool], *, keep: bool) -> None:
        if keep:
            self._pending_keep = pending
            finished = self._keep_finished
        else:
            self._pending_delete = pending
            finished = self._delete_finished
        self.keep_for.setEnabled(False)
        self.keep_existing.setEnabled(False)
        self.delete_existing.setEnabled(False)
        pending.add_done_callback(finished.emit)

    def choose_keep_for(self, choice: KeepFor) -> None:
        """Take Settings' duration route unless Keep is unresolved."""
        if self._pending_keep is None:
            self.keep_for.setCurrentIndex(self.keep_for.findData(choice))
        elif self._retention_display_changed is not None:
            self._retention_display_changed(self.keep_for.currentData())

    def _cancel_unclaimed_keep(self) -> None:
        pending = self._pending_keep
        if pending is not None:
            pending.cancel()  # A claimed transaction deliberately remains pending.

    def _keep_existing_finished(self, pending: Future[bool]) -> None:
        self._existing_action_finished(pending, keep=True)

    def _existing_action_finished(self, pending: Future[bool], *, keep: bool) -> None:
        current = self._pending_keep if keep else self._pending_delete
        if pending is not current:
            return
        if keep:
            self._keep_deadline.stop()
            self._pending_keep = None
        else:
            self._pending_delete = None
        self.keep_for.setEnabled(True)
        self.keep_existing.setEnabled(True)
        self.delete_existing.setEnabled(True)
        try:
            succeeded = not pending.cancelled() and pending.result()
        except Exception:  # noqa: BLE001 - Future carries worker failure
            succeeded = False
        self._finish_existing_action(succeeded, keep=keep)

    def finish_pending_keep_on_close(self) -> None:
        """Finish archive-backed widgets before the archive closes."""
        self._close_session()
        self._finalize_pending_undo(closing=True)
        pending = self._pending_keep
        if pending is not None and pending.done():
            self._keep_existing_finished(pending)
        pending_delete = self._pending_delete
        if pending_delete is not None and pending_delete.done():
            self._delete_existing_finished(pending_delete)

    def _finish_existing_action(self, succeeded: bool, *, keep: bool) -> None:
        if not succeeded:
            if not keep:
                return
            self.keep_for.blockSignals(True)
            self.keep_for.setCurrentIndex(
                self.keep_for.findData(self._retention.keep_for)
            )
            self.keep_for.blockSignals(False)
            self._show_keep_choice()
            self.keep_question.hide()
            if self._retention_display_changed is not None:
                self._retention_display_changed(self._retention.keep_for)
            return
        if not keep and self.prepare_delete_existing is None:
            self.archive.delete_unkept_sessions()
        choice = (
            KeepFor.FOREVER if keep and self._finite_choice_pending else KeepFor.NEVER
        )
        self._set_keep_choice(choice)
        self._apply_retention(choice)
        if not keep:
            self.refresh()

    def _set_keep_choice(self, choice: KeepFor) -> None:
        self.keep_question.hide()
        self._finite_choice_pending = False
        self.keep_for.blockSignals(True)
        self.keep_for.setCurrentIndex(self.keep_for.findData(choice))
        self.keep_for.blockSignals(False)
        self._show_keep_choice()
        self._refresh_pin_state()

    @staticmethod
    def _formatted_size(size: int) -> str:
        units = ((1_000_000_000, "GB"), (1_000_000, "MB"), (1_000, "kB"))
        divisor, unit = next(((n, word) for n, word in units if size >= n), units[-1])
        value = size / divisor
        decimals = 1 if value < 10 else 0
        return f"{QLocale().toString(value, 'f', decimals)} {unit}"

    def refresh(self) -> None:
        """Refresh the index, preserving previously browsed pages on a queued save."""
        depth = len(self._loaded_headers) if self._archive_dirty else 0
        self._archive_dirty = False
        intervals = self.archive.session_intervals()
        if self._is_live is not None:
            intervals = [
                item
                for item in intervals
                if item[2] is not None or self._is_live(item[0])
            ]
        self._overlaps = overlapping_ids(intervals)
        self._caption_counts.clear()
        self._recent_headers = None
        used = self.archive.space_used() if hasattr(self.archive, "space_used") else 0
        self.space.setText(
            pc_or_mac(
                _tr("The transcript database uses {size} on this PC"),
                _tr("The transcript database uses {size} on this Mac"),
            ).format(size=self._formatted_size(used))
        )
        self._refilter(depth=depth)

    def _refilter(self, *, depth: int = 0) -> None:
        query = self.search.text().strip()
        self._loaded_headers = self._read_headers(query)
        # Revisit full pages only, plus one if an insert displaced the selection.
        for _ in range(depth // self.BATCH_SIZE):
            if len(self._loaded_headers) == depth:
                selected = self._selected_id()
                if not selected or any(h.id == selected for h in self._loaded_headers):
                    break
            if not self._append_older(query):
                break
        heard, fixed = (
            self.archive.search_match_kinds(query) if query else (False, False)
        )
        match_words = (
            _tr("In the line as heard and the fix")
            if heard and fixed
            else _tr("In the line as heard")
            if heard
            else _tr("In the fix")
            if fixed
            else ""
        )
        self.search_match.setText(match_words)
        self.search_match.setVisible(bool(match_words))
        self._rebuild_rows()
        if not query:
            self.latest_session_changed.emit(
                self._loaded_headers[0] if self._loaded_headers else None
            )

    def _matches_header(self, header: SessionHeader, needle: str) -> bool:
        fields = (header.title, header.notes, header.key_words, header.source_id)
        parts = (*fields, self._display_source(header))
        return needle in " ".join(part for part in parts if part).casefold()

    def _read_headers(
        self, query: str, before: tuple[str, str] | None = None
    ) -> list[SessionHeader]:
        """Both archive readers return newest-first by timestamp and ID."""
        if before is None and self._recent_headers is not None:
            scanned = self._recent_headers
        else:
            scanned = self.archive.list_sessions(limit=self.BATCH_SIZE, before=before)
            if before is None:
                self._recent_headers = scanned
        if not query:
            self._has_more = len(scanned) == self.BATCH_SIZE
            return scanned.copy()
        search_batch = self.archive.search_sessions(
            query, limit=self.BATCH_SIZE, before=before
        )
        needle = query.casefold()
        by_id = {header.id: header for header in search_batch}
        for header in scanned:
            if header.id not in by_id and self._matches_header(header, needle):
                by_id[header.id] = header
        self._has_more = (
            len(by_id) > self.BATCH_SIZE
            or len(search_batch) == self.BATCH_SIZE
            or len(scanned) == self.BATCH_SIZE
        )
        if len(by_id) != len(search_batch):
            search_batch = sorted(
                by_id.values(), key=lambda h: (h.started_at, h.id), reverse=True
            )
        return search_batch[: self.BATCH_SIZE]

    def _display_source(self, header: SessionHeader) -> str:
        name = self._source_name(header.source_id)
        if name == header.source_id:
            return display_source_name(
                header.source_id, app_category=header.app_category
            )
        return display_source_name(name)

    def _grouped_headers(self) -> list[SessionHeader]:
        known = {header.id: header for header in self._loaded_headers}
        self._members.clear()
        groups: list[tuple[SessionHeader, ...]] = []
        for header in self._loaded_headers:
            if header.id in self._members:
                continue
            ids = self._overlaps.get(header.id, (header.id,))
            members = tuple(
                member
                for session_id in ids
                if (
                    member := known.get(session_id)
                    or self.archive.get_session(session_id)
                )
                is not None
            )
            groups.append(members)
            self._members.update(
                dict.fromkeys((member.id for member in members), members)
            )
        missing = tuple(key for key in self._members if key not in self._caption_counts)
        if missing:
            self._caption_counts.update(
                (session_id, Counter()) for session_id in missing
            )
            for session_id, code, count in self.archive.caption_language_counts(
                missing
            ):
                self._caption_counts[session_id][code] = count
        summaries = [
            summarize(
                members,
                {member.id: self._display_source(member) for member in members},
                self._caption_counts,
            )
            for members in groups
        ]
        return sorted(
            summaries, key=lambda header: (header.started_at, header.id), reverse=True
        )

    def _rebuild_rows(self) -> None:
        if self._audio_read is not None:
            self._audio_read.cancel()
            self._audio_read = None
        self._marked_audio.clear()
        self._titles.clear()
        self._rows_by_id.clear()
        previous_day = ""
        locale = QLocale()
        time_cache: dict[tuple[int, int], str] = {}
        day_cache: dict[int, tuple[str, str]] = {}
        duration_cache: dict[int, str] = {}
        language_cache: dict[str, tuple[tuple[str, str], ...]] = {}
        key_words_cache: dict[str, tuple[str, ...]] = {}
        today = self._on_clock(self._clock()).date()
        self._display_day = today
        display_context = (
            locale.name(),
            today.toJulianDay(),
            cast(bytes, self._zone.id().data()).decode("ascii", errors="replace"),
        )

        def short_time(at: QDateTime) -> str:
            time_key = (at.time().hour(), at.time().minute())
            if time_key not in time_cache:
                time_cache[time_key] = locale.toString(
                    QTime(*time_key), QLocale.FormatType.ShortFormat
                )
            return time_cache[time_key]

        rows: list[tuple[str, str | None, _DayHeading | _SessionRow]] = []
        only_saved = self.has_saved.isChecked()
        show_pin = self._pin_mode()
        for header in self._grouped_headers():
            if only_saved and not (header.saved_count or header.new_word_count):
                continue
            members = self._members.get(header.id, (header,))
            live = any(is_live_session(member, self._is_live) for member in members)
            pinned = bool(header.keep and show_pin)
            cache_key = (header, live, pinned, *display_context)
            display = self._shared_display_cache.get(cache_key)
            if display is None:
                started_dt = datetime.fromisoformat(header.started_at)
                local_started = self._on_clock(started_dt)
                local_day = local_started.date()
                julian = local_day.toJulianDay()
                if julian not in day_cache:
                    day_cache[julian] = (
                        local_day.toString(Qt.DateFormat.ISODate),
                        self._day_heading(local_day, today, locale),
                    )
                day, day_heading = day_cache[julian]
                start_text = short_time(local_started)
                if live:
                    time_range = start_text
                    length = _tr("Live now")
                elif header.ended_at is None:
                    time_range = start_text
                    length = ""
                else:
                    ended_dt = datetime.fromisoformat(header.ended_at)
                    local_ended = self._on_clock(ended_dt)
                    end_text = short_time(local_ended)
                    time_range = (
                        f"{start_text}-{end_text}"
                        if local_ended.date() != local_day or end_text != start_text
                        else start_text
                    )
                    minutes = header.duration_minutes
                    if not minutes:
                        seconds = (ended_dt - started_dt).total_seconds()
                        minutes = max(1, round(seconds / 60)) if seconds > 0 else 0
                    if minutes:
                        if minutes not in duration_cache:
                            duration_cache[minutes] = format_duration(minutes * 60)
                        length = duration_cache[minutes]
                    else:
                        length = ""
                if header.languages not in language_cache:
                    language_cache[header.languages] = self._language_tags(
                        header.languages
                    )
                tags = language_cache[header.languages]
                title = header.title or _tr("Untitled")
                word_count = header.new_word_count
                counts = tuple(
                    part
                    for part in (
                        _trn("%n saved", header.saved_count)
                        if header.saved_count
                        else "",
                        #: Words saved during the session. Each grouped session counts separately.
                        _trn("%n saved word(s)", word_count) if word_count else "",
                    )
                    if part
                )
                note = header.notes.strip()
                if header.key_words not in key_words_cache:
                    key_words_cache[header.key_words] = self._key_word_chips(
                        header.key_words
                    )
                key_words = key_words_cache[header.key_words]
                row_data = _SessionRow(
                    time_range=time_range,
                    title=title,
                    live=live,
                    length=length,
                    app=header.source_id,
                    languages=tags,
                    counts=counts,
                    note=note,
                    key_words=key_words,
                    pinned=pinned,
                )
                row_text = " · ".join(
                    filter(
                        None,
                        (
                            time_range,
                            title,
                            length,
                            header.source_id,
                            ", ".join(name for _, name in tags),
                            *counts,
                            _tr("Kept") if pinned else "",
                            note,
                            ", ".join(key_words),
                        ),
                    )
                )
                display = (day, day_heading, row_data, row_text, title)
                if len(self._shared_display_cache) >= 4096:
                    self._shared_display_cache.clear()
                self._shared_display_cache[cache_key] = display
            day, day_heading, row_data, row_text, title = display
            if day != previous_day:
                rows.append(
                    (day_heading, None, _DayHeading(day_heading, first=not rows))
                )
                previous_day = day
            rows.append((row_text, header.id, row_data))
            self._titles[header.id] = title
        self._hovered_row = None
        self._delegate.hovered_row = None
        self._clear_tile_actions()
        self._delegate.set_rows([row_data for _, _, row_data in rows], self.list.font())
        bar = self.list.verticalScrollBar()
        with QSignalBlocker(self.list), QSignalBlocker(bar):
            self.list.clear()
            self.list.addItems([text for text, _, _ in rows])
            for index, (_, session_id, _) in enumerate(rows):
                item = self.list.item(index)
                if session_id is None:
                    item.setFlags(Qt.ItemFlag.NoItemFlags)
                else:
                    item.setData(Qt.ItemDataRole.UserRole, session_id)
                    for member in self._members[session_id]:
                        self._rows_by_id[member.id] = index
            bar.setValue(0)
        has_rows = bool(rows)
        filtered = bool(self.search.text().strip()) or only_saved
        self.list.setVisible(has_rows)
        self.empty.setVisible(not has_rows and not filtered)
        self.no_matches.setVisible(not has_rows and filtered)
        # Preserve recorded audio through a rebuild. Never carry an active label past close.
        if self._recorded_audio:
            self._update_audio_marks(
                set(), self._recorded_audio.intersection(self._rows_by_id)
            )
        self.refresh_audio()
        self._selection_changed()

    def _append_older(self, query: str) -> bool:
        if not self._has_more or not self._loaded_headers:
            return False
        oldest = self._loaded_headers[-1]
        batch = self._read_headers(query, (oldest.started_at, oldest.id))
        self._loaded_headers.extend(batch)
        return bool(batch)

    def _load_more_at_end(self, value: int) -> None:
        """Fetch one bounded older batch when the learner reaches the list end."""
        if (
            value
            and value == self.list.verticalScrollBar().maximum()
            and self._append_older(self.search.text().strip())
        ):
            selected = self._selected_id()
            self._rebuild_rows()
            self._restore_index(selected, value)

    def _refresh_day(self) -> None:
        """Refresh relative headings after the named zone crosses midnight."""
        if self._on_clock(self._clock()).date() != self._display_day:
            self.refresh()

    @staticmethod
    def _language_tags(codes: str) -> tuple[tuple[str, str], ...]:
        return tuple(
            (code, spoken_tag_text(code) or language_name(code))
            for raw in codes.split(",")
            if (code := raw.strip())
        )

    @staticmethod
    def _key_word_chips(words: str) -> tuple[str, ...]:
        return tuple(word for raw in words.split(",") if (word := raw.strip()))

    @staticmethod
    def _day_heading(day: QDate, today: QDate, locale: QLocale | None = None) -> str:
        active = locale or QLocale()
        date_text = active.toString(day, QLocale.FormatType.LongFormat)
        if day == today:
            return _tr("Today · {date}").format(date=date_text)
        if day == today.addDays(-1):
            return _tr("Yesterday · {date}").format(date=date_text)
        return date_text

    def _on_clock(self, at: datetime) -> QDateTime:
        """Put an aware instant on the injected Qt zone on every platform."""
        utc = at.astimezone(UTC)
        return QDateTime.fromSecsSinceEpoch(int(utc.timestamp()), self._zone)
