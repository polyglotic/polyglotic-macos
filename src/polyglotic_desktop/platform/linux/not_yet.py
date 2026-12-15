"""Linux adapters for unavailable key state, foreground tracking and typing."""

from collections.abc import Callable


def type_nothing(_text: str) -> bool:
    """`TypeText`: nothing typed (slice 8)."""
    return False


def no_keys(_name: str) -> bool:
    """`KeyState`: nothing read held."""
    return False


class NoForegroundWatch:
    """`ForegroundWatch`: not watched (the caption windows are above every
    window anyway: `on_top.py`)."""

    def __init__(self, _changed: Callable[[], None]) -> None:
        pass

    def start(self) -> bool:
        return False

    def stop(self) -> None:
        pass
