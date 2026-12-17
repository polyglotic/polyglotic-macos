"""Windows' own answers to `ports/system.py` (`platform.windows.system`), and
`main.os_adapters` handing over the Windows adapters `main` imported
directly before decision 0038 - the same functions and classes, so nothing
changes on Windows."""

import sys
from pathlib import Path

import pytest

if sys.platform != "win32":
    pytest.skip("Windows only", allow_module_level=True)

from polyglotic_desktop.adapters.windows_credentials import (
    TARGET,
    WindowsCredentialStore,
)
from polyglotic_desktop.core.releases.identity import FLAVOURS, BuildFlavour
from polyglotic_desktop.main import os_adapters
from polyglotic_desktop.platform.windows import (
    apps,
    capture,
    error_box,
    hotkeys,
    keys,
    on_top,
    process,
    sound,
    startup,
    system,
    taskbar,
)


def test_windows_names() -> None:
    assert system.os_name(26200) == "windows-11"
    assert system.os_name(19045) == "windows-10"
    assert system.os_name() in ("windows-10", "windows-11")
    assert system.os_version().count(".") == 2  # 10.0.26200


def test_the_users_data_is_outside_the_install_folder(
    monkeypatch: pytest.MonkeyPatch, test_profile: Path
) -> None:
    r"""Velopack owns `%LOCALAPPDATA%\Polyglotic`; content stays outside it."""
    local, roaming = test_profile / "Local", test_profile / "Roaming"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(roaming))
    install_folder = local / "Polyglotic"
    folder = system.data_folder()

    assert folder == local / "Polyglotic Data"
    assert folder != install_folder
    assert not folder.is_relative_to(install_folder)
    assert not install_folder.is_relative_to(folder)
    assert system.settings_folder() == roaming / "Polyglotic"


@pytest.mark.parametrize("identity", FLAVOURS.values(), ids=FLAVOURS)
def test_every_identity_keeps_content_apart_from_velopacks_tree(
    identity: BuildFlavour,
    monkeypatch: pytest.MonkeyPatch,
    test_profile: Path,
) -> None:
    """A future identity-name change cannot put content in an install tree."""
    local = test_profile / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(system, "current", lambda: identity)

    content = system.data_folder()
    install = local / identity.pack_id

    assert content == local / f"{identity.data_folder} Data"
    assert content != install
    assert not content.is_relative_to(install)
    assert not install.is_relative_to(content)


def test_the_data_folder_without_appdata(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert system.data_folder() == Path.home() / "AppData" / "Local" / "Polyglotic Data"
    assert (
        system.settings_folder() == Path.home() / "AppData" / "Roaming" / "Polyglotic"
    )


def test_on_windows_main_gets_the_windows_adapters() -> None:
    found = os_adapters("win32")
    assert found.app_list is apps.WindowsAppList
    assert found.app_capture_support is capture.app_capture_support
    assert found.windows_build is system.windows_build
    assert found.app_capture is capture.AppCapture
    assert found.everything_else_capture is capture.EverythingElseCapture
    assert found.system_capture is capture.SystemCapture
    assert found.mic_capture is capture.MicCapture
    assert found.hotkeys is hotkeys.GlobalHotkeys
    assert found.sound_out is sound.PlayAloud  # the sample
    assert found.start_at_sign_in is startup.RunAtSignIn  # start with Windows
    assert found.keys is keys.held
    assert found.on_top is on_top.WindowsOnTop
    assert found.foreground_watch is on_top.ForegroundWatch
    assert found.light_taskbar is taskbar.light_taskbar
    assert found.taskbar_identity is taskbar.app_identity
    assert found.os_name is system.os_name
    assert found.os_version is system.os_version
    assert found.data_folder is system.data_folder
    assert found.settings_folder is system.settings_folder
    assert found.show_error is error_box.show_error
    assert found.seconds_since_launch is process.seconds_since_launch


def test_the_device_token_store_is_the_apps_unless_one_is_named() -> None:
    """`--credentials NAME` (tests, the harness) keeps a token apart."""
    stores = os_adapters("win32").credentials
    app_own, named = stores(None), stores("Polyglotic/test")
    assert isinstance(app_own, WindowsCredentialStore)
    assert isinstance(named, WindowsCredentialStore)
    assert (app_own._target, named._target) == (TARGET, "Polyglotic/test")
