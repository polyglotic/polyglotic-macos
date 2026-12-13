"""An explicit release notice opens History through the ordinary launch."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel
from tests.shell import recorder

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.releases.identity import from_stamp
from polyglotic_desktop.ports.history import SessionHeader, SessionLine

OLD_SESSION = "synthetic-older-history"
BAD_PROFILE = b'{"changed"'


def probe(work: Path, case: str, *, reopening: bool = False) -> None:
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    data = work / "data"
    settings_path = data / "settings.json"
    archive_path = data / "history.db"
    before: list[bytes] = []
    approved = case not in {"absent", "unknown", "legacy-enabled"}
    focused = case in {"missing", "corrupt"}
    old_archive = focused or case in {"future-settings", "uncertain-archive-owner"}
    expected = case in {"approved", "legacy-enabled", "preview"} or (
        focused and reopening
    )
    initial = {
        "learning": "zh",
        "history_enabled": case == "legacy-enabled",
        "history_keep_for": -1,
        "changed": ["interface_text_size"],
        "raw_older_setting": {"preserved": True},
    }
    if case == "future-settings":
        initial["settings_version"] = 13

    def seed_profile(path, *, settings=None, **kwargs) -> None:
        if reopening:
            return
        seed(path, settings={**(settings or {}), **initial}, **kwargs)
        if case == "missing":
            settings_path.unlink()
        elif case == "corrupt":
            settings_path.write_bytes(BAD_PROFILE)
        if case == "future-settings":
            before.append(settings_path.read_bytes())
        if old_archive:
            now = datetime.now(UTC)
            at = now.isoformat()
            archive = SqliteHistory(archive_path, rules=Retention(), now=now)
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
            archive.close()
            before.append(archive_path.read_bytes())

    def install(main_mod, log, state, *, on_exec, **kwargs) -> None:
        assert on_exec is not None

        def inspect(app: QApplication) -> None:
            desktop = state["desktop"]
            interface = state["interface"]
            try:
                assert (interface.history_page is not None) is expected
                assert interface.windows.recording_available is expected
                assert (
                    interface.hub.settings.audio_clips.recording_available is expected
                )
                if focused and reopening:
                    archive = interface.history_archive
                    assert archive is not None
                    (line,) = archive.lines_after(OLD_SESSION, None, limit=2)
                    assert line.original == "Synthetic older text."

                account_copy: list[bool] = []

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
                assert account_copy == [expected]
                if focused and not reopening:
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
            except Exception as error:  # noqa: BLE001 - propagate out of an event callback
                errors.append(error)
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=inspect, **kwargs)

    stamp = {}
    if case == "preview":
        stamp["flavour"] = "preview"
    elif approved:
        stamp["history_notice"] = "3.5"
    elif case == "unknown":
        stamp["history_notice"] = "future"
    errors: list[Exception] = []
    with pytest.MonkeyPatch.context() as patches:
        patches.setattr(recorder, "seed_data_folder", seed_profile)
        patches.setattr(recorder, "_install_main_wrappers", install)
        patches.setattr(recorder.real_main, "_BUILD_IDENTITY", from_stamp(stamp))
        if case == "uncertain-archive-owner":
            check_identity = False
            real_stat = Path.stat

            def opened(path: Path, *, rules: Retention, now: datetime) -> SqliteHistory:
                nonlocal check_identity
                archive = SqliteHistory(path, rules=rules, now=now)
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
        outcome = recorder.run_scenario("normal_tray_quit", work)
    if errors:
        raise errors[0]
    assert outcome["exit_code"] == 0
    if not expected:
        if old_archive:
            assert archive_path.read_bytes() == before[-1]
        else:
            assert not archive_path.exists()
    if case == "future-settings":
        assert settings_path.read_bytes() == before[0]
    if focused:
        stored = json.loads(settings_path.read_bytes())
        assert stored["history_choice_notice"] == "3.5"
        assert "history_upgrade_hold" not in stored
        assert stored["history_enabled"] is False
        if case == "corrupt":
            (preserved,) = data.glob("settings.unreadable-*.json")
            assert preserved.read_bytes() == BAD_PROFILE
    if not focused:
        stored = json.loads(settings_path.read_bytes())
        assert stored["history_enabled"] is (case == "legacy-enabled")
        assert stored["raw_older_setting"] == {"preserved": True}


@pytest.mark.parametrize(
    "case",
    [
        "absent",
        "unknown",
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
    tmp_path: Path, case: str
) -> None:
    for action in (
        ("first", "restart") if case in {"missing", "corrupt"} else ("first",)
    ):
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "tests.shell.test_history_rollout_startup",
                str(tmp_path),
                case,
                action,
            ],
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
            capture_output=True,
            text=True,
            timeout=70,
            check=False,
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr


if __name__ == "__main__":
    probe(Path(sys.argv[1]), sys.argv[2], reopening=sys.argv[3] == "restart")
