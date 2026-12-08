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
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ui_next.controls import Card, Combo
from polyglotic_desktop.ui_next.os_words import pc_or_mac


def _tr(text: str) -> str:
    return QApplication.translate("AudioClips", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("AudioClips", text, None, n)


def first_notice() -> str:
    return pc_or_mac(
        _tr("Recordings stay on this PC."), _tr("Recordings stay on this Mac.")
    )


def recording_stopped_notice() -> str:
    return _tr("Recording stopped.")


class RecordButton(QToolButton):
    recent = Signal()
    menu_changed = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("caption_window.band.record")
        self.setCheckable(True)
        self.setText("○")
        self.setAccessibleName(_tr("Record audio"))
        self.setToolTip(_tr("Record audio"))
        self.setStyleSheet("QToolButton:checked { color: #ff5050; }")
        self.toggled.connect(lambda on: self.setText("●" if on else "○"))
        self.recent_menu = QMenu(self)
        minutes = RECENT_SECONDS // 60
        self.recent_menu.addAction(
            _trn("Clip the last %n minute(s)", minutes), self.recent.emit
        )

    def show_mode(self, mode: str | None) -> None:
        self.setChecked(mode is not None)
        menu = self.recent_menu if mode == ClipMode.RECENT else None
        if self.menu() is not menu:
            self.setMenu(menu)  # type: ignore[arg-type]  # Qt accepts a null menu to detach it.
            # A split popup reserves and frames an arrow even after its menu is
            # detached. Only split the ring when Recent supplies that content.
            self.setPopupMode(
                QToolButton.ToolButtonPopupMode.MenuButtonPopup
                if menu is not None
                else QToolButton.ToolButtonPopupMode.DelayedPopup
            )
            self.menu_changed.emit()


class ClipSettings(Card):
    mode_chosen = Signal(str)
    play_wanted = Signal(str)
    delete_wanted = Signal(object)
    deletion_finished = Signal()

    def __init__(self) -> None:
        super().__init__(_tr("Audio clips"))
        self.recordings: Callable[[], list[Recording]] = list
        self.recording_available = False
        self.mode = Combo()
        self.mode.setAccessibleName(_tr("Record audio"))
        self.names = {
            ClipMode.SENTENCE: _tr("Saved sentences"),
            ClipMode.RECENT: _trn("Last %n minute(s)", RECENT_SECONDS // 60),
            ClipMode.SESSION: _tr("Whole session"),
        }
        for choice, name in self.names.items():
            self.mode.addItem(name, choice.value)
        self.mode.activated.connect(
            lambda _: self.mode_chosen.emit(self.mode.currentData())
        )
        self.add(self.mode)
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
        self.mode.setVisible(self.recording_available)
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
