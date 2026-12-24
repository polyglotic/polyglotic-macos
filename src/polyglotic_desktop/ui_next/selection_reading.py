"""Read saved sentences in the PC's voice for their language (decision 0229).

The shared reader reports the words to highlight as playback advances.
Hush each sentence as it starts so an interruption never suppresses later
audio. Caption text stays on the PC and must never be logged.
"""

from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.read_aloud import ReadAloud, read_aloud
from polyglotic_desktop.os_words import on_linux, pc_or_mac
from polyglotic_desktop.ports.speaker import RECORDED, Reader, Sounding, Voice
from polyglotic_desktop.ui_next.views.sentences import SideAloud
from polyglotic_desktop.ui_next.views.speech import (
    MAC_SPEECH_SETTINGS,
    NORMAL,
    SPEECH_SETTINGS,
    voice_for,
)

SAID_NOW = QColor(255, 214, 102, 140)
"""Behind the word being read aloud, in a caption window or a transcript, over the
selection's blue."""
RECHECK_MS = 600
"""A side with no voice is asked about again this long after: the speaker
looks for voices behind (one just added in Windows' settings)."""


def _open(url: str) -> None:
    QDesktopServices.openUrl(QUrl(url))


class SelectionReading(QObject):
    """Reads a selection's side aloud, one at a time, app-wide. `changed`:
    what a Say it button shows may have; `lit`: `(owner, {line key:
    [Words]})`, the words being said now in `owner`'s window - empty when
    the reading is over."""

    changed = Signal()
    lit = Signal(object, object)
    _spoken = Signal(int, int, int, int)  # from the speaker's thread: queued
    _ended = Signal(int, bool)

    def __init__(
        self,
        reader: Reader,
        hush: Sounding | None = None,
        blocked: Callable[[], bool] = lambda: False,
        remember: Callable[[RowKind], None] = lambda _kind: None,
        open_url: Callable[[str], None] = _open,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.reader = reader
        self.hush = hush
        self._blocked = blocked
        # Continue recording the spoken side for settings shared with older builds.
        self._remember = remember
        self._open_url = open_url
        self._serial = 0
        self.reading: tuple[object, SideAloud, ReadAloud] | None = None
        """Whose side is being read, and its spoken form."""
        self._seen: tuple[Voice, ...] = ()
        self._recheck = QTimer(self, singleShot=True, interval=RECHECK_MS)
        self._recheck.timeout.connect(self._look_again)
        self._spoken.connect(self._on_spoken)
        self._ended.connect(self._on_ended)

    def voice(self, side: SideAloud) -> Voice | None:
        """The PC's voice for the side's language; with none, asked again
        shortly. Never a recorded voice: those say only a dictionary's
        words."""
        voices = self.reader.voices()
        self._seen = voices
        found = voice_for(
            tuple(v for v in voices if not v.id.startswith(RECORDED)), side.language
        )
        if found is None and not self._recheck.isActive():
            self._recheck.start()
        return found

    def reads(self, owner: object, side: SideAloud) -> bool:
        """Whether `side` of `owner`'s selection is being read now."""
        reading = self.reading
        return reading is not None and reading[0] is owner and reading[1] == side

    def toggle(self, owner: object, side: SideAloud, *, rate: float = NORMAL) -> None:
        """A click on a side's button: reads it, or stops it reading; with
        no voice, opens the OS's speech settings."""
        if self.reads(owner, side):
            self.stop()
            return
        voice = self.voice(side)
        if voice is None:
            self.add_voice()
            return
        if self._blocked():
            return  # dictation's key is held: the mic hears the PC
        made = read_aloud(side.stretches, side.language)
        if not made.chunks:
            return
        self._remember(side.kind)
        self._serial += 1
        serial = self._serial
        before = self.reading
        self.reading = (owner, side, made)
        if before is not None:  # its words lit no more
            self.lit.emit(before[0], {})
        self.reader.read(
            made.chunk_texts(),
            voice,
            max(0.5, min(2.0, float(rate))),
            self._sounding,
            lambda heard: self._ended.emit(serial, heard),
            lambda chunk, start, end: self._spoken.emit(serial, chunk, start, end),
        )
        self.changed.emit()

    def stop(self) -> None:
        """Stops the reading, if one is on (dictation starting, Esc)."""
        reading = self.reading
        if reading is None:
            return
        self.reading = None
        self._serial += 1  # what the speaker still tells is about the old one
        self.reader.stop()
        self.lit.emit(reading[0], {})
        self.changed.emit()

    def stop_for(self, owner: object) -> None:
        if self.reading is not None and self.reading[0] is owner:
            self.stop()

    def add_voice(self) -> None:
        """Windows' speech settings, where Add voices is; a Mac's Spoken
        Content, where Manage Voices is. Linux has no such page: its steps
        are in words."""
        if not on_linux():
            self._open_url(pc_or_mac(SPEECH_SETTINGS, MAC_SPEECH_SETTINGS))

    def _sounding(self, start: float, seconds: float) -> None:
        if self.hush is not None:
            self.hush(start, seconds)

    def _on_spoken(self, serial: int, chunk: int, start: int, end: int) -> None:
        reading = self.reading
        if serial != self._serial or reading is None:
            return
        owner, side, made = reading
        self.lit.emit(owner, side.lit(made.came_from(chunk, start, end)))

    def _on_ended(self, serial: int, heard: bool) -> None:
        reading = self.reading
        if serial != self._serial or reading is None:
            return
        self.reading = None
        self.lit.emit(reading[0], {})
        self.changed.emit()

    def _look_again(self) -> None:
        if self.reader.voices() != self._seen:
            self.changed.emit()
        elif not getattr(self.reader, "listed", True):
            self._recheck.start()
