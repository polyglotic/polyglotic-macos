"""Normal startup follows the profile across builds and restarts."""

from __future__ import annotations

import json
import os
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel
from tests.shell import recorder
from tests.shell.probe import run_probe

import polyglotic_desktop.main.boot as boot_module
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.releases.identity import from_stamp
from polyglotic_desktop.ports.history import SessionHeader, SessionLine

OLD_SESSION = "synthetic-older-history"
CHOICE_CASES = {"missing", "corrupt"}
OLD_ARCHIVE_CASES = CHOICE_CASES | {"future-settings", "uncertain-archive-owner"}
BAD_PROFILE = b'{"changed"'


def probe(work: Path, case: str, action: str, flavour: str) -> None:
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    data = work / "data"
    settings_path = data / "settings.json"
    archive_path = data / "history.db"
    before: list[bytes] = []
    needs_choice = case in CHOICE_CASES
    old_archive = case in OLD_ARCHIVE_CASES
    expected = case in {"approved", "legacy-enabled", "preview"} or (
        needs_choice and action == "restart"
    )
    initial = {
        "learning": "zh",
        "history_enabled": case == "legacy-enabled",
        "history_keep_for": -1,
        "changed": ["interface_text_size"],
        "raw_older_setting": {"preserved": True},
    }
    if case == "absent":
        # A disabled legacy profile with no retention choice stays closed.
        del initial["history_keep_for"]
    if case == "future-settings":
        initial["settings_version"] = 13

    def seed_profile(path, *, settings=None, **kwargs) -> None:
        if action in {"choose", "restart"}:
            if action == "choose":
                before.append(archive_path.read_bytes())
            return
        profile = None if needs_choice else {**(settings or {}), **initial}
        seed(path, settings=profile, **kwargs)
        if case == "corrupt":
            settings_path.write_bytes(BAD_PROFILE)
        if case == "future-settings":
            before.append(settings_path.read_bytes())
        if old_archive:
            before.append(archive_path.read_bytes())

    def install(main_mod, log, state, *, on_exec, **kwargs) -> None:
        assert on_exec is not None

        def inspect(app: QApplication) -> None:
            desktop = state["desktop"]
            interface = state["interface"]
            try:
                assert (interface.history_page is not None) is expected
                assert (interface.history is not None) is expected
                assert (interface.history_archive is not None) is expected
                assert interface.windows.recording_available is expected
                assert (
                    interface.hub.settings.audio_clips.recording_available is expected
                )
                if needs_choice and expected:
                    archive = interface.history_archive
                    assert archive is not None
                    assert archive.rules.keep_for is KeepFor.FOREVER
                    (line,) = archive.lines_after(OLD_SESSION, None, limit=2)
                    assert line.original == "Synthetic older text."

                def read_disclosure() -> None:
                    dialog = app.activeModalWidget()
                    if dialog is not None:
                        account_copy.append(
                            any(
                                label.accessibleName() == "kept_here"
                                for label in dialog.findChildren(QLabel)
                            )
                        )
                        dialog.close()

                QTimer.singleShot(0, read_disclosure)
                interface.hub.account.your_data.trigger()
                if needs_choice and not expected:
                    assert not interface.hub.settings.history_restart_note.isHidden()
                    if action == "defer":
                        desktop.settings.update(interface_text_size="larger")
                        return
                    desktop.show_window()
                    interface.hub.window.go_to("settings")
                    settings = interface.hub.settings
                    settings.show_section("keep_sessions")
                    choices = settings.keep_for
                    assert choices.isVisible()
                    assert choices.currentData() is KeepFor.FOREVER
                    choices.showPopup()
                    app.processEvents()
                    view = choices.view()
                    selected = choices.model().index(choices.currentIndex(), 0)
                    pos = view.visualRect(selected).center()
                    QTest.mouseClick(
                        view.viewport(), Qt.MouseButton.LeftButton, pos=pos
                    )
                    assert interface.history_archive is None
                    assert not interface.windows.recording_available
            except Exception as error:  # noqa: BLE001 - propagate out of an event callback
                errors.append(error)
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=inspect, **kwargs)

    build = from_stamp({} if flavour == "release" else {"flavour": flavour})
    assert build.stamp == flavour
    account_copy: list[bool] = []
    errors: list[Exception] = []
    with pytest.MonkeyPatch.context() as patches:
        recorder.recording_outputs(patches, persist_settings=True)
        patches.setattr(recorder, "seed_data_folder", seed_profile)
        patches.setattr(recorder, "_install_main_wrappers", install)
        patches.setattr(boot_module, "_BUILD_IDENTITY", build)
        if case == "uncertain-archive-owner":
            check_identity = False
            real_stat = Path.stat

            def opened(path: Path, *, rules: Retention) -> SqliteHistory:
                nonlocal check_identity
                archive = SqliteHistory(path, rules=rules)
                check_identity = True
                return archive

            def unreadable(
                path: Path, *, follow_symlinks: bool = True
            ) -> os.stat_result:
                nonlocal check_identity
                if check_identity and path == archive_path:
                    check_identity = False
                    raise PermissionError("synthetic History ownership check failure")
                return real_stat(path, follow_symlinks=follow_symlinks)

            patches.setattr(recorder.real_main, "SqliteHistory", opened)
            patches.setattr(Path, "stat", unreadable)
        outcome = recorder.run_scenario("normal_tray_quit", work, record_quit=False)
    if errors:
        raise errors[0]
    assert outcome["exit_code"] == 0
    assert account_copy == [expected]
    if expected:
        assert archive_path.is_file()
    elif old_archive:
        assert archive_path.read_bytes() == before[-1]
    else:
        assert not archive_path.exists()
    if case == "future-settings":
        assert settings_path.read_bytes() == before[0]
    stored = json.loads(settings_path.read_bytes())
    if action == "defer":
        assert stored["interface_text_size"] == "larger"
        assert stored["history_upgrade_hold"] is True
        assert "history_choice_notice" not in stored
    elif needs_choice:
        assert stored["history_choice_notice"] == "3.5"
        assert "history_upgrade_hold" not in stored
        assert stored["history_enabled"] is False
        if action == "choose":
            assert stored["interface_text_size"] == "larger"
        if case == "corrupt":
            (preserved,) = data.glob("settings.unreadable-*.json")
            assert preserved.read_bytes() == BAD_PROFILE
    else:
        assert stored["history_enabled"] is (case == "legacy-enabled")
        assert stored["raw_older_setting"] == {"preserved": True}


@pytest.fixture(scope="module")
def older_archive(
    recording_seed: Path, tmp_path_factory: pytest.TempPathFactory
) -> bytes:
    archive_path = tmp_path_factory.mktemp("old-rollout") / "history.db"
    archive_path.write_bytes((recording_seed / "history.db").read_bytes())
    at = datetime.now(UTC).isoformat()
    with closing(
        SqliteHistory(archive_path, rules=Retention(), existing=True)
    ) as archive:
        archive.add_lines(
            SessionHeader(
                OLD_SESSION,
                at,
                at,
                "other",
                "Old synthetic source",
                "",
                "",
                "",
                True,
            ),
            [SessionLine(OLD_SESSION, 1, at, "Synthetic older text.", "")],
        )
    return archive_path.read_bytes()


def write_older_archive(tmp_path: Path, older_archive: bytes) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "history.db").write_bytes(older_archive)


@pytest.mark.parametrize(
    "case",
    [
        "absent",
        "legacy-enabled",
        "approved",
        "preview",
        "missing",
        "corrupt",
        "future-settings",
        "uncertain-archive-owner",
    ],
)
def test_history_rollout_follows_the_release_stamp_and_original_profile(
    tmp_path: Path, case: str, older_archive: bytes
) -> None:
    flavour = "preview" if case == "preview" else "release"
    if case in OLD_ARCHIVE_CASES:
        write_older_archive(tmp_path, older_archive)
    for action in ("first", "restart") if case in CHOICE_CASES else ("first",):
        completed = run_probe(__file__, tmp_path, case, action, flavour)
        assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.parametrize("flavour", ["release", "preview"])
def test_release_and_preview_offer_the_same_history_on_normal_boot(
    tmp_path: Path, flavour: str, older_archive: bytes
) -> None:
    # A prior archive without its profile needs a choice, even after another save.
    write_older_archive(tmp_path, older_archive)
    for action in ("defer", "choose", "restart"):
        completed = run_probe(__file__, tmp_path, "missing", action, flavour)
        assert completed.returncode == 0, completed.stdout + completed.stderr


if __name__ == "__main__":
    probe(Path(sys.argv[1]), *sys.argv[2:])
