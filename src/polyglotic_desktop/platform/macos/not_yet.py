"""macOS adapters for features the Mac build lacks."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from polyglotic_desktop.platform.speech_detection import Audio


class NoSound:
    """`SoundOut`: Home's sample isn't played aloud on a Mac yet."""

    def play(self, _audio: "Audio", _rate: int) -> bool:
        return False

    def stop(self) -> None:
        pass


def same_name(name: str) -> str:
    """The Dock identifies the app by its bundle, so keep its name for the log."""
    return name
