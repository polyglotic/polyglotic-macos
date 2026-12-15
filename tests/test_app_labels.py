"""Local picker labels can be checked on any host without native capture APIs."""

from polyglotic_desktop.platform.linux import categories as linux
from polyglotic_desktop.platform.macos import categories as macos
from polyglotic_desktop.platform.windows import categories as windows
from polyglotic_desktop.ports.capture import SourceCategory


def test_shared_labels_match_windows_exactly() -> None:
    windows_labels = set(windows._KNOWN.values())
    for platform in (linux, macos):
        shared = {
            (category, label)
            for category, label, shared_with_windows in platform._KNOWN_APPS.values()
            if shared_with_windows
        }
        assert shared <= windows_labels, platform.__name__


def test_windows_recognises_listed_executables_even_in_a_game_folder() -> None:
    # An install folder is only a fallback. It mustn't turn a listed
    # browser or player into a game or affect its display label.
    for category, apps in windows._KNOWN_APPS.items():
        for exe, label in apps.items():
            path = rf"D:\SteamLibrary\steamapps\common\Mine\{exe.upper()}"
            assert windows.category_of(exe.upper(), path) is category
            assert windows.known_name(path) == label


def test_only_listed_windows_executables_have_a_known_label() -> None:
    assert windows.known_name("Discord.exe") == "Discord"
    assert (
        windows.known_name(r"C:\Program Files\Google\Chrome\chrome.exe")
        == "Google Chrome"
    )
    assert windows.known_name("VALORANT-Win64-Shipping.exe") == "Valorant"
    assert windows.known_name("notepad.exe") is None
    assert windows.known_name("MyPrivateGame.exe") is None
    assert (
        windows.category_of(
            "MyPrivateGame.exe",
            r"D:\SteamLibrary\steamapps\common\Mine\MyPrivateGame.exe",
        )
        is SourceCategory.GAME
    )
