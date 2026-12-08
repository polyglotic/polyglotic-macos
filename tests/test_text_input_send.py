"""The real paste and typing path runs under test (polyglotic-hq 1784, from
1722 F6): each platform's `text_input` sends through the OS unless it's
handed a stand-in, and behaves the same in a test run as in the app - no
`PYTEST_CURRENT_TEST` check left in them. These hand each one a stand-in
for the OS call and see it reached; `tests/conftest.py`'s
`_nothing_typed_for_real` keeps every other test from typing for real."""

import sys
from collections.abc import Sequence

import pytest

from polyglotic_desktop.platform.linux import text_input as linux
from polyglotic_desktop.platform.macos import text_input as macos


def test_linux_paste_reaches_the_injected_sender() -> None:
    pasted: list[int] = []

    def send(window: int) -> bool:
        pasted.append(window)
        return True

    assert linux.paste(0x2A00007, send) is True
    assert pasted == [0x2A00007]
    assert linux.paste(0, send) is False  # no window had the keyboard
    assert pasted == [0x2A00007]


def test_a_linux_paste_without_a_stand_in_sends_nothing_in_a_test_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def x11() -> object:
        raise AssertionError("reached the PC's X11 display")

    monkeypatch.setattr(linux, "_xlib", x11)
    assert linux.paste(0x2A00007) is False


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="the Windows module loads user32 as it's imported: Windows only",
)
def test_windows_paste_reaches_the_injected_sender() -> None:
    """Windows types (Unicode key events) where Linux pastes."""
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
