"""Transcript/session shell container, scoped stylesheet, live playback, and document save."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from polyglotic_desktop.ui_next.kit import style

if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.ports.speaker import ClipSpeaker, Sounding
    from polyglotic_desktop.ui_next.save_folder import SaveFolder
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback

_log = logging.getLogger(__name__)


def _tr_shell(text: str) -> str:
    return QApplication.translate("TranscriptWindow", text)


def not_saved(name: str) -> str:
    """What Save transcript as... says when the file couldn't be written."""
    return _tr_shell(
        "Couldn't save {name}. It may be open in another program, or the "
        "folder may be read-only - close it or pick another folder, and "
        "try again."
    ).format(name=name)


def stylesheet(theme: style.Theme) -> str:
    """The transcript/session shell stylesheet - scoped to it, never the app's."""
    from polyglotic_desktop.ui_next.transcript_canvas import TranscriptColors

    c = TranscriptColors.of(theme)
    return (
        style.stylesheet(theme)
        + f"""
QWidget#transcript_window {{ background: {c.background}; }}
QToolButton::menu-indicator {{ image: none; width: 0; }}
QLabel#transcript_window\\.notice {{ background: {c.surface}; border: 1px solid {c.border};
  border-radius: 9px; padding: 2px 12px; }}
QLabel[foot="true"] {{ color: {c.dim}; font-size: {style.px(12)}px; }}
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
"""
    )


def live_playback(
    audio: RecordedSession,
    speaker: ClipSpeaker,
    sounding: Sounding,
    *,
    bind_volume: Callable[[SessionPlayback], None] | None = None,
) -> tuple[SessionPlayback, Callable[[RecordedSession], None]]:
    """Build a live recording SessionPlayback widget and its update callback."""
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback

    player = SessionPlayback(audio, speaker, sounding)
    if bind_volume is not None:
        bind_volume(player)
    player.setObjectName("LiveRecording")
    player.timeline.setObjectName("LiveRecordingPosition")
    return player, player.update_audio


class TranscriptShell(QWidget):
    """Window or embedded container and tabs shared by live and kept transcripts."""

    def __init__(
        self,
        title: str,
        theme: style.Theme | None = None,
        *,
        owner: QWidget | None = None,
        as_window: bool = True,
    ) -> None:
        flags = Qt.WindowType.Window if as_window else Qt.WindowType.Widget
        super().__init__(owner, flags)
        self.setObjectName("transcript_window")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.apply_theme(theme or style.current())
        self.setWindowTitle(title)

    def apply_theme(self, theme: style.Theme) -> None:
        scale = style.text_scale()
        if (
            self.styleSheet()
            and getattr(self, "_applied_theme_scale", None) == scale
            and getattr(self, "theme", None) == theme
        ):
            return
        self.theme = theme
        self._applied_theme_scale = scale
        self.setStyleSheet(stylesheet(theme))

    def _transcript_tabs(
        self, show: Callable[[bool], None]
    ) -> tuple[QWidget, QPushButton, QPushButton]:
        tabs = QWidget(self)
        tabs.setObjectName("Segmented")
        row = QHBoxLayout(tabs)
        row.setContentsMargins(4, 4, 4, 4)
        row.setSpacing(4)
        transcript = QPushButton(_tr_shell("Transcript"), tabs)
        saved = QPushButton(tabs)
        for button in (transcript, saved):
            button.setCheckable(True)
            row.addWidget(button)
        tabs.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        transcript.clicked.connect(lambda: show(False))
        saved.clicked.connect(lambda: show(True))
        return tabs, transcript, saved

    @staticmethod
    def _saved_tab_text(count: int) -> str:
        return _tr_shell("Saved ({count})").format(count=count)

    def _save_document(
        self, folder: SaveFolder, write: Callable[[Path], None], formats: str
    ) -> bool:
        path, _ = QFileDialog.getSaveFileName(
            self, _tr_shell("Save transcript"), folder.start("transcript.txt"), formats
        )
        if not path:
            return False
        target = Path(path)
        try:
            write(target)
        except OSError:
            _log.warning("Could not write the transcript export")
            QMessageBox.warning(
                self, _tr_shell("Save transcript"), not_saved(target.name)
            )
            return False
        folder.saved(target)
        return True
