"""Bind a caption surface to the shared reader and line speaker."""

from collections.abc import Callable, Iterable

from PySide6.QtCore import QObject, Slot
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid

from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.history import LineRef
from polyglotic_desktop.ui_next.line_karaoke import CanvasLineKaraoke, LineSpeaker
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.sentences import SavedLines


class SurfacePlaybackBinder(QObject):
    def __init__(
        self,
        parent: QWidget,
        *,
        lines: Callable[[], Iterable[Line]],
        saved: SavedLines,
        line_for: Callable[[], Callable[[CaptionId], LineRef | None]],
        links_active: Callable[[], bool],
        apply_words: Callable[[dict[int, list[Words]]], None],
        changed: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self._surface = parent
        self._apply_words = apply_words
        self._changed = changed
        self.reader: SelectionReading | None = None
        self.speaker: LineSpeaker | None = None
        self.karaoke = CanvasLineKaraoke(
            self,
            lines=lines,
            saved=saved,
            line_for=line_for,
            links_active=links_active,
            apply_words=self._paint,
        )
        parent.destroyed.connect(self.stop)

    def _paint(self, words: dict[int, list[Words]]) -> None:
        if isValid(self._surface):
            self._apply_words(words)

    @Slot(object, object)
    def _lit(self, owner: object, words: dict[int, list[Words]]) -> None:
        if owner is self._surface and self.sender() is self.reader:
            self._paint(words)

    @Slot()
    def _sync(self) -> None:
        if isValid(self._surface) and self.sender() is self.speaker:
            self._changed()

    def bind_reader(self, reader: SelectionReading | None) -> None:
        if self.reader is reader:
            return
        if self.reader is not None and isValid(self.reader):
            self.reader.stop_for(self._surface)
            self.reader.lit.disconnect(self._lit)
        self.reader = reader
        if reader is not None:
            reader.lit.connect(self._lit)

    def bind_speaker(self, speaker: LineSpeaker | None) -> None:
        if self.speaker is speaker:
            return
        if self.speaker is not None and isValid(self.speaker):
            self.speaker.stop_for(self._surface)
        self.speaker = speaker
        self.karaoke.bind(speaker, self._sync)
        if isValid(self._surface):
            self._changed()

    def stop_reading(self) -> None:
        if self.reader is not None and isValid(self.reader):
            self.reader.stop_for(self._surface)

    @Slot()
    def stop(self) -> None:
        self.stop_reading()
        if self.speaker is not None and isValid(self.speaker):
            self.speaker.stop_for(self._surface)
