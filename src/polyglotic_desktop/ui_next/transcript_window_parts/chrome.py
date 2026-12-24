"""Shared stylesheet, settings rail, app tag, and live playback helpers."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.ui_next.kit import style, wheel
from polyglotic_desktop.ui_next.render.live_pill import LivePill
from polyglotic_desktop.ui_next.transcript_canvas import YOU, TranscriptColors

if TYPE_CHECKING:
    from PySide6.QtGui import QPaintEvent

    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.core.listening.sources import SourceLabel
    from polyglotic_desktop.ports.speaker import ClipSpeaker, Sounding
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback


def _tr(text: str) -> str:
    return QApplication.translate("TranscriptWindow", text)


def not_saved(name: str) -> str:
    """What Save transcript as... says when the file couldn't be written."""
    return _tr(
        "Couldn't save {name}. It may be open in another program, or the "
        "folder may be read-only - close it or pick another folder, and "
        "try again."
    ).format(name=name)


def stylesheet(theme: style.Theme) -> str:
    """The window's own stylesheet - scoped to it, never the app's."""
    c = TranscriptColors.of(theme)
    ink = QColor(c.accent_text)
    key_ink = f"{ink.red()},{ink.green()},{ink.blue()}"
    return (
        style.stylesheet(theme)
        + f"""
QWidget#transcript_window {{ background: {c.background}; }}
QWidget#transcript_window\\.strip {{ border-bottom: 1px solid {c.border}; }}
QWidget#transcript_window\\.strip QToolButton {{ border-radius: 6px; padding: 3px 6px; }}
QToolButton::menu-indicator {{ image: none; width: 0; }}
QPushButton#transcript_window\\.back_to_live {{ background: {c.accent};
  border: none; border-radius: 10px; }}
QPushButton#transcript_window\\.back_to_live QLabel#live_pill\\.words {{
  color: {c.accent_text}; background: transparent; font-weight: 600; }}
QPushButton#transcript_window\\.back_to_live QLabel#live_pill\\.keycap {{
  color: rgba({key_ink},{LivePill.KEY_INK_ALPHA}); background: rgba({key_ink},24);
  border: 1px solid rgba({key_ink},95); border-radius: {LivePill.KEY_RADIUS_PX}px;
  padding: 0px 4px; font-weight: 400; }}
QLabel#transcript_window\\.notice {{ background: {c.surface}; border: 1px solid {c.border};
  border-radius: 9px; padding: 2px 12px; }}
QLabel[foot="true"] {{ color: {c.dim}; font-size: {style.px(12)}px; }}
QLineEdit#transcript_window\\.search {{ placeholder-text-color: {c.dim}; }}
QWidget#SessionHeading {{ border-bottom: 1px solid {c.border}; }}
QWidget#SessionHeading QLineEdit#PageTitle {{
  background: transparent; border: 1px solid transparent; padding: 1px 6px; }}
QWidget#SessionHeading QLineEdit#PageTitle:hover {{ background: {c.surface}; }}
QWidget#SessionHeading QLineEdit#PageTitle:focus {{ border-color: {c.focus}; }}
QToolButton[inlineEdit="true"] {{
  background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 2px; }}
QToolButton[inlineEdit="true"]:hover:enabled {{ background: {c.surface_2}; }}
QToolButton[inlineEdit="true"]:pressed:enabled {{ background: {c.surface_3}; }}
QToolButton[inlineEdit="true"]:focus {{ border-color: {c.focus}; }}
QWidget#SessionPlayback {{ background: {c.surface}; border-bottom: 1px solid {c.border}; }}
QPushButton#SessionPlay {{ background: {c.accent}; color: {c.accent_text};
  border-radius: 12px; min-width: {style.px(40)}px; padding: 4px 12px; }}
QWidget#SessionToolbar {{ background: {c.background}; border-bottom: 1px solid {c.border}; }}
QPushButton[sourceChip="true"] {{
  background: {c.surface}; color: {c.dim}; border: 1px solid {c.border};
  border-radius: 10px; padding: 4px 12px; }}
QPushButton[sourceChip="true"]:hover {{ background: {c.surface_2}; color: {c.text}; }}
QPushButton[sourceChip="true"]:checked {{
  background: {c.surface_3}; color: {c.text}; border-color: {c.accent}; }}
QPushButton[sourceChip="true"]:focus {{ border-color: {c.focus}; }}
QWidget#session_page\\.review_drawer {{ background: {c.surface}; border-bottom: 1px solid {c.border}; }}
QWidget#session_page\\.review_drawer[column="true"] {{
  background: {c.surface}; border-bottom: none; border-left: 1px solid {c.border}; }}
QWidget#session_page\\.review_panel, QWidget#session_page\\.review_body {{ background: {c.surface}; }}
QLabel[railTitle="true"] {{ font-size: {style.px(16)}px; font-weight: 700; color: {c.text}; }}
QLabel[sectionHeading="true"] {{ font-size: {style.px(13)}px; font-weight: 700; color: {c.text}; }}
QLabel[statValue="true"] {{ font-size: {style.px(18)}px; font-weight: 700; color: {c.text}; }}
QFrame[reviewStat="true"] {{ background: {c.surface_2}; border-radius: 9px; }}
QLabel[countPill="true"] {{
  background: {c.surface_3}; color: {c.dim}; border-radius: 8px;
  padding: 1px 7px; font-size: {style.px(11)}px; font-weight: 600; }}
QFrame[metaChip="true"] {{ background: {c.surface}; border-radius: 10px; }}
QFrame[sessionState="live"] {{
  background: {c.surface_2}; border: 1px solid {c.success}; border-radius: 10px; }}
QFrame[sessionState="live"] QLabel {{ color: {c.success}; font-weight: 600; font-size: {style.px(12)}px; }}
QFrame[sessionState="ended"] {{
  background: {c.surface_2}; border: 1px solid {c.border}; border-radius: 10px; }}
QFrame[sessionState="ended"] QLabel {{ color: {c.dim}; font-weight: 600; font-size: {style.px(12)}px; }}
QLabel[keycap="true"] {{
  color: {c.dim}; border: 1px solid {c.border}; border-radius: 4px;
  padding: 1px 6px; font-size: {style.px(11)}px; }}
QWidget#session_page\\.narrow_tabs {{
  background: {c.background}; border-bottom: 1px solid {c.border}; }}
QListWidget#session_page\\.saved_list, QListWidget#session_page\\.new_words_list {{
  background: transparent; border: none; padding: 0px; }}
QListWidget#session_page\\.saved_list::item, QListWidget#session_page\\.new_words_list::item {{
  background: {c.surface_2}; border-radius: 8px; padding: 6px 8px; }}
QListWidget#session_page\\.saved_list::item:hover, QListWidget#session_page\\.new_words_list::item:hover {{
  background: {c.surface_3}; }}
QFrame[keywordChip="true"] {{
  background: {c.surface_2}; border: 1px solid {c.border}; border-radius: 10px; }}
QToolButton[keywordRemove="true"] {{
  background: transparent; border: none; border-radius: 6px; padding: 0px; color: {c.dim}; }}
QToolButton[keywordRemove="true"]:hover {{ background: {c.surface_3}; color: {c.text}; }}
QToolButton[keywordRemove="true"]:focus {{ border: 1px solid {c.focus}; }}
ArchiveList {{ background: {c.background}; border: none; border-radius: 0px; padding: 0px; }}
QScrollArea#transcript_window\\.rail {{ background: {c.background}; border: none;
  border-left: 1px solid {c.border}; }}
QWidget#transcript_window\\.rail_column {{ background: {c.background}; }}
"""
    )


class SettingsRail(QScrollArea):
    """The transcript's settings: Languages and Look panels stacked vertically."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("transcript_window.rail")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        column_widget = QWidget()
        column_widget.setObjectName("transcript_window.rail_column")
        self.column = QVBoxLayout(column_widget)
        self.column.setContentsMargins(12, 12, 12, 12)
        self.column.setSpacing(12)
        self.column.addStretch(1)
        self.setWidget(column_widget)
        self.panels: list[QWidget] = []
        wheel.guard(self)

    def add_panel(self, panel: QWidget) -> None:
        """A panel under the others (each its own card)."""
        self.column.insertWidget(len(self.panels), panel)
        self.panels.append(panel)


class _AppTag(QWidget):
    """The app's colour dot and label, plus the mic mark when showing my speech."""

    def __init__(self, parent: QWidget, label: SourceLabel) -> None:
        super().__init__(parent)
        self.label = label
        self.mic = False
        self.color = "#e9ecf1"
        self._font = QFont()
        self._font.setFamilies(style.UI_FAMILIES)
        self._font.setPixelSize(style.px(13))
        self._font.setWeight(QFont.Weight.DemiBold)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(style.px(48))

    def restyle(self) -> None:
        self._font.setPixelSize(style.px(13))
        self.setMinimumWidth(style.px(48))
        self.updateGeometry()

    def show_label(self, label: SourceLabel, mic: bool, color: str) -> None:
        self.label, self.mic, self.color = label, mic, color
        self.setToolTip(
            _tr("{app} - shows my speech").format(app=label.name) if mic else label.name
        )
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        width = 16 + QFontMetrics(self._font).horizontalAdvance(self.label.name[:28])
        return QSize(width + (20 if self.mic else 0) + 4, style.px(26))

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.label.color))
        painter.drawEllipse(QRectF(2, self.height() / 2 - 4.5, 9, 9))
        painter.setPen(QColor(self.color))
        painter.setFont(self._font)
        metrics = QFontMetrics(self._font)
        room = self.width() - 16 - (20 if self.mic else 0)
        name = metrics.elidedText(self.label.name, Qt.TextElideMode.ElideRight, room)
        painter.drawText(
            QRectF(16, 0, room, self.height()), Qt.AlignmentFlag.AlignVCenter, name
        )
        if self.mic:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(YOU))
            x = 16 + metrics.horizontalAdvance(name) + 8
            mid = self.height() / 2
            painter.drawRoundedRect(QRectF(x, mid - 7, 6, 9), 3, 3)
            painter.drawRect(QRectF(x + 2.5, mid + 3, 1, 3))
            painter.drawRect(QRectF(x - 1, mid + 6, 8, 1))
        painter.end()


def live_playback(
    audio: RecordedSession,
    speaker: ClipSpeaker,
    sounding: Sounding,
    *,
    bind_volume: Callable[[SessionPlayback], None] | None = None,
) -> tuple[SessionPlayback, Callable[[RecordedSession], None]]:
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback

    player = SessionPlayback(audio, speaker, sounding)
    if bind_volume is not None:
        bind_volume(player)
    player.setObjectName("LiveRecording")
    player.timeline.setObjectName("LiveRecordingPosition")
    return player, player.update_audio
