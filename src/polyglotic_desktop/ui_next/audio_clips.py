"""Local recording controls shared by the caption strip and Settings."""

from collections.abc import Callable
from functools import partial

from PySide6.QtCore import QDateTime, QLocale, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QMenu,
    QMessageBox,
    QPushButton,
    QToolButton,
    QWidget,
)

from polyglotic_desktop.core.listening.clip_limits import RECENT_SECONDS
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ui_next.kit.controls import Card, SwitchRow
from polyglotic_desktop.ui_next.kit.line_actions import key_tooltip


def _tr(text: str) -> str:
    return QApplication.translate("AudioClips", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("AudioClips", text, None, n)


def first_notice() -> str:
    return pc_or_mac(
        _tr("Recordings stay on this PC."), _tr("Recordings stay on this Mac.")
    )


def recording_stopped_notice(*, low_space: bool = False) -> str:
    if low_space:
        return _tr(
            "Recording stopped. Free up disk space, then press Record again. "
            "Any saved audio is still there."
        )
    return _tr("Recording stopped.")


class RecordButton(QToolButton):
    """Record/Stop for one caption source: what it records goes to History."""

    label_changed = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("caption_window.band.record")
        self.setProperty("record", True)
        self.setCheckable(True)
        self.source = ""
        self._shortcut = ""
        self._unavailable_reason = ""
        self.toggled.connect(lambda _on: self._label())
        self._label()

    def set_source(self, name: str) -> None:
        """Name the source Record captures, for its tooltip and reader."""
        self.source = name
        self._label()

    def set_shortcut(self, keys: str) -> None:
        """Show the active Record hotkey in the button's tooltip."""
        if keys != self._shortcut:
            self._shortcut = keys
            self._label()

    def _label(self) -> None:
        recording = self.isChecked()
        text = _tr("Stop") if recording else _tr("Record")
        if self.source:
            tip = (
                _tr("Stop recording {source}")
                if recording
                else _tr("Record {source} to History")
            ).format(source=self.source)
        else:
            tip = _tr("Stop recording") if recording else _tr("Record to History")
        mark = "● " if recording else "○ "
        if self.text() != mark + text:
            self.setText(mark + text)
            self.label_changed.emit()
        shown_tip = self._unavailable_reason or key_tooltip(tip, self._shortcut)
        self.setAccessibleName(self._unavailable_reason or tip)
        self.setToolTip(shown_tip)

    def explain_unavailable(self, reason: str) -> None:
        if reason != self._unavailable_reason:
            self._unavailable_reason = reason
            self.setEnabled(not reason)
            self._label()

    def show_mode(self, mode: str | None) -> None:
        self.setChecked(mode is not None)


class ClipSettings(Card):
    """Clipping's switch and the saved audio: Record's session audio
    lives in History, so only clips are listed here."""

    clipping_chosen = Signal(bool)
    play_wanted = Signal(str)
    delete_wanted = Signal(object)
    deletion_finished = Signal()

    def __init__(self) -> None:
        super().__init__(_tr("Audio clips"))
        self.recordings: Callable[[], list[Recording]] = list
        self.recording_available = False
        self.clipping = SwitchRow(
            _tr("Clipping"),
            _tr("A sentence you save keeps its audio."),
            "settings.clipping",
        )
        self.clipping.switch.toggled.connect(self.clipping_chosen)
        # an older profile's clips keep their names in Saved audio
        self.names = {
            ClipMode.SENTENCE: _tr("Saved sentences"),
            ClipMode.RECENT: _trn("Last %n minute(s)", RECENT_SECONDS // 60),
            ClipMode.SESSION: _tr("Whole session"),
        }
        self.add(self.clipping)
        self.manage = QPushButton(_tr("Saved audio"))
        self.menu = QMenu(self.manage)
        self.menu.aboutToShow.connect(self._fill)
        self.manage.setMenu(self.menu)
        self.add(self.manage)
        self.deletion_finished.connect(
            self.refresh_visibility, Qt.ConnectionType.QueuedConnection
        )
        self.refresh_visibility()

    def install_recordings(
        self,
        recordings: Callable[[], list[Recording]],
        delete: Callable[[str | None, Callable[[], None]], None],
    ) -> None:
        """Install the real store after startup and follow worker deletions."""
        self.recordings = recordings
        self.delete_wanted.connect(
            lambda session: delete(session, self.deletion_finished.emit)
        )
        self.refresh_visibility()

    def refresh_visibility(self) -> None:
        """Keep management available for clips from an older profile."""
        saved = bool(self.recordings())
        self.clipping.setVisible(self.recording_available)
        self.manage.setVisible(self.recording_available or saved)
        self.setVisible(self.recording_available or saved)

    def _fill(self) -> None:
        self.menu.clear()
        locale = QLocale()
        groups: dict[str, QMenu] = {}
        for clip in self.recordings():
            when = locale.toString(
                QDateTime.fromSecsSinceEpoch(int(clip.created)),
                QLocale.FormatType.ShortFormat,
            )
            if clip.session not in groups:
                group = self.menu.addMenu(when)
                groups[clip.session] = group
                group.addAction(
                    _tr("Delete session audio"), partial(self._delete, clip.session)
                )
                group.addSeparator()
            title = f"{when} · {clip.source} · {self.names[ClipMode(clip.mode)]} · {locale.formattedDataSize(clip.size)}"
            groups[clip.session].addAction(
                title, partial(self.play_wanted.emit, clip.key)
            )
        self.menu.addAction(
            _tr("Delete all audio"), partial(self._delete, None)
        ).setEnabled(bool(groups))

    def _delete(self, session: str | None) -> None:
        question = (
            _tr("Delete this session's audio?")
            if session
            else _tr("Delete all saved audio?")
        )
        if (
            QMessageBox.question(self, _tr("Audio clips"), question)
            == QMessageBox.StandardButton.Yes
        ):
            self.delete_wanted.emit(session)
