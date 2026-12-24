"""Exercise the typing adapters with stand-ins for the OS calls.
The session fixture in conftest.py blocks real keyboard input.
"""

import sys
from collections.abc import Sequence

import pytest

from polyglotic_desktop.platform.macos import text_input as macos


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="the Windows module loads user32 as it's imported: Windows only",
)
def test_windows_typing_reaches_the_injected_sender() -> None:
    from polyglotic_desktop.platform.windows import text_input as windows

    sent: list[str] = []

    def send(count: int, events: object, size: int) -> int:
        typed = [events[i].u.ki for i in range(count)]  # type: ignore[index]
        sent.append("".join(chr(k.wScan) for k in typed if not k.dwFlags & 2))
        return count

    assert windows.type_text("你好 a", send) is True
    assert sent == ["你好 a"]


def test_macos_typing_reaches_the_injected_sender() -> None:
    posted: list[Sequence[macos.Piece]] = []

    def post(typed: Sequence[macos.Piece]) -> int:
        posted.append(typed)
        return len(typed)

    assert macos.type_text("你好", post) is True
    assert posted == [[(ord("你"),), (ord("好"),)]]
