"""Run the packaged app's installation checks from source with sample dictionaries."""

import itertools
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication
from tests.budget_judge import Sampled, within
from tests.test_sqlite_dictionary import sample_dictionary_bytes

from polyglotic_desktop import main
from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.main import diagnostics
from polyglotic_desktop.main.diagnostics import check_install as run_check_install
from polyglotic_desktop.perf.budgets import START_FROM_SOURCE


def check_install(*args: Any, **kwargs: Any) -> int:
    return run_check_install(*args, services=main._diagnostic_services(), **kwargs)


def sample_dictionaries(folder: Path) -> Path:
    folder.mkdir()
    for name, contents in sample_dictionary_bytes():
        (folder / name).write_bytes(contents)
    return folder


def checked(
    tmp_path: Path,
    dictionaries: Path,
    temp: Path | None = None,
    data: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run `--check-install` offscreen in a fresh process with the supplied
    dictionaries and optional temporary folder. Use an empty profile unless
    the test supplies its own data.
    """
    report = tmp_path / "report.json"
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    if temp is not None:
        env.update(TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp))
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "polyglotic_desktop.main",
            "--check-install",
            str(report),
            "--dictionaries",
            str(dictionaries),
            "--data",
            str(data or tmp_path / "data"),
        ],
        env=env,
        capture_output=True,
        timeout=120,
        check=False,
    )
    return done.returncode, json.loads(report.read_text(encoding="utf-8"))


def left_in(temporary: Path) -> list[str]:
    """Include nested files so an open handle can be traced on Windows."""
    return sorted(
        path.relative_to(temporary).as_posix() for path in temporary.rglob("*")
    )


@pytest.mark.windows_only  # a whole check: the OS's launch clock
def test_everything_the_app_needs_is_built_and_reported(
    bundled_dictionaries: Path, tmp_path: Path
) -> None:
    code, found = checked(tmp_path, bundled_dictionaries)
    assert code == 0, found
    assert found["ok"] is True
    assert (found["version"], found["channel"]) == ("0.0.0", "win-x64-alpha")
    assert found["frozen"] is False
    assert found["programs_library_path"] == "the system's"
    assert found["dictionaries"] == ["cedict.sqlite", "ecdict.sqlite"]
    assert found["dictionaries_out"] == {}
    assert found["learning_set_aside"] == []
    assert found["speech_frames"] == 0  # a second of silence
    assert found["opus_bytes"] > 0
    assert found["feed_signature_check"] is True  # RFC 8032 test 1, and a refusal
    assert found["checkbox_tick"] is True  # The SVG plugin renders the tick.
    # Only source builds include simplemma (decision 0123).
    assert found["dictionary_pack"] == {**diagnostics.PACK_CHECKED, "simplemma": True}
    assert found["installer_packs"] == {}  # from source: none (decision 0124)
    assert found["lazy_exports"] == [
        "NativeSessionFilter",
        "WindowsSessionEnd",
        "offer_previous_crash",
        "relaunch_app",
    ]
    assert found["lazy_exports_failed"] == {}
    assert found["ready_seconds"] > 0
    assert found["windows"] == [
        "caption_window",
        "joined_window",
        "transcript",
        "lookup_card",
    ]


@pytest.mark.timing
@pytest.mark.windows_only  # a whole check: the OS's launch clock
@pytest.mark.real_fs(
    reason="spawns --check-install subprocess with temporary report/data dirs"
)
@pytest.mark.parametrize("with_tunables", [False, True], ids=["shipped", "override"])
def test_the_main_window_is_shown_within_its_budget(
    bundled_dictionaries: Path, tmp_path: Path, with_tunables: bool
) -> None:
    """Measure first paint after Python imports against the startup budget."""
    tries = itertools.count(1)

    def start() -> Sampled:
        folder = tmp_path / f"try-{next(tries)}"
        folder.mkdir()
        if with_tunables:
            data = folder / "data"
            data.mkdir()
            (data / "tunables.toml").write_text(
                "[dwell]\nread_least = 1.2\n", encoding="utf-8"
            )
        code, found = checked(folder, bundled_dictionaries)
        assert code == 0, found
        assert isinstance(found["window_seconds"], float)
        assert isinstance(found["ready_seconds"], float)
        assert 0 < found["window_seconds"] <= found["ready_seconds"]
        # Record process startup separately because it includes imports.
        assert found["launch_seconds"] > found["window_seconds"]
        return Sampled((found["window_seconds"] * 1000,))

    within(START_FROM_SOURCE, start)


@pytest.mark.real_fs(
    reason="runs --check-install subprocess writing report.json against empty dir"
)
def test_a_missing_part_fails_the_check_with_a_report(tmp_path: Path) -> None:
    """Check missing dictionaries in a fresh process so previous imports cannot mask
    them."""
    empty = tmp_path / "dictionaries"
    empty.mkdir()

    code, found = checked(tmp_path, dictionaries=empty)

    assert code == 1
    assert found["ok"] is False
    assert found["error"]
    assert found["dictionaries_out"] == {
        "cedict.sqlite": "missing",
        "ecdict.sqlite": "missing",
    }


@pytest.mark.windows_only  # a whole check: the OS's launch clock
@pytest.mark.real_fs(
    reason="verifies --check-install closes SQLite handles and removes temp dir"
)
def test_the_learning_stores_are_closed_and_the_temporary_folder_removed(
    bundled_dictionaries: Path,
    tmp_path: Path,
) -> None:
    """Windows cannot delete the temporary folder while either SQLite store is open."""
    temporary = tmp_path / "temp"
    temporary.mkdir()
    code, _ = checked(tmp_path, bundled_dictionaries, temporary)
    assert code == 0
    assert left_in(temporary) == []


@pytest.mark.real_fs(
    reason="verifies check_install closes SQLite stores and removes its temp dir on failure"
)
def test_after_a_failed_step_too(
    qapp: QApplication,
    bundled_dictionaries: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A step failing after the stores opened (here, the app itself): they
    are closed all the same."""
    temporary = tmp_path / "temp"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))

    def broken(*args: object) -> None:
        raise RuntimeError("a step failed")

    monkeypatch.setattr(diagnostics, "DesktopApp", broken)
    report = tmp_path / "report.json"

    code = check_install(report, bundled_dictionaries)

    assert code == 1
    assert left_in(temporary) == []


@pytest.mark.real_fs(
    reason="verifies check_install waits for slow JsonSettingsStore write before cleanup"
)
def test_a_save_still_being_written_is_in_before_the_folder_goes(
    qapp: QApplication,
    bundled_dictionaries: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wait for the settings writer to finish before removing its temporary folder."""
    temporary = tmp_path / "temp"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    real_write = JsonSettingsStore._write
    written = threading.Event()

    def slowly(store: JsonSettingsStore, values: dict[str, object]) -> None:
        time.sleep(0.3)  # a busy disk, or a scanner looking at the file
        real_write(store, values)
        written.set()

    def saves_then_fails(
        desktop: object, store: JsonSettingsStore, *args: Any, **kwargs: Any
    ) -> None:
        store.save({"saved": "as the interface does"})
        raise RuntimeError("a step failed after a save")

    monkeypatch.setattr(JsonSettingsStore, "_write", slowly)
    monkeypatch.setattr(main, "new_interface", saves_then_fails)

    code = check_install(tmp_path / "report.json", bundled_dictionaries)

    assert code == 1
    assert written.wait(5.0)
    assert left_in(temporary) == []


@pytest.mark.real_fs(
    reason="verifies check_install creates and cleans up its temp profile dir and report"
)
def test_one_learner_is_opened_before_the_window_as_a_start_opens(
    qapp: QApplication,
    bundled_dictionaries: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    in_memory_learning: None,
) -> None:
    """Include opening the learner's dictionary and data in the startup measurement."""
    temporary = tmp_path / "temp"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    opened: list[bool] = []
    real = main.learner_tools

    def recorded(dictionaries: Path, english: bool, *args: Any, **kwargs: Any) -> Any:
        opened.append(english)
        return real(dictionaries, english, *args, **kwargs)

    def window_built(*args: object, **kwargs: object) -> None:
        raise RuntimeError(f"the window: {opened} opened before it")

    monkeypatch.setattr(main, "learner_tools", recorded)
    monkeypatch.setattr(main, "new_interface", window_built)

    code = check_install(tmp_path / "report.json", bundled_dictionaries)

    assert code == 1  # stopped at the window, here
    assert opened == [False]  # the Chinese learner's alone


def test_checkbox_tick_check_fails_when_no_svg_tick_renders(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing SVG plugin can leave the checkbox blank."""
    from polyglotic_desktop.ui_next.kit import style

    assert diagnostics.check_checkbox_tick(main._diagnostic_services()) is True
    monkeypatch.setattr(style, "tick", lambda _colour: "")
    assert diagnostics.check_checkbox_tick(main._diagnostic_services()) is False


def test_lazy_exports_check_reports_a_missing_module(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert diagnostics.check_lazy_exports(main._diagnostic_services()) == {}
    monkeypatch.setitem(
        main._LAZY_EXPORTS,
        "missing_lazy",
        ("adapters.no_such_lazy_module", "Missing"),
    )
    failed = diagnostics.check_lazy_exports(main._diagnostic_services())
    assert list(failed) == ["missing_lazy"]
    assert "ModuleNotFoundError" in failed["missing_lazy"]
    assert "polyglotic_desktop.adapters.no_such_lazy_module" in failed["missing_lazy"]


@pytest.mark.real_fs(
    reason="runs --check-install subprocess writing report.json to verify lazy export failure"
)
def test_check_install_reports_a_missing_lazy_export_and_fails(
    bundled_dictionaries: Path, tmp_path: Path
) -> None:
    """A broken lazy export must reach the JSON report and fail the package build."""
    from tools.package import build

    report = tmp_path / "report.json"
    dictionaries = bundled_dictionaries
    data = tmp_path / "data"
    script = (
        "import sys; from polyglotic_desktop import main; "
        "main._LAZY_EXPORTS['missing_lazy'] = ('adapters.no_such_lazy_module', 'Missing'); "
        "main.main(sys.argv[1:])"
    )
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            "--check-install",
            str(report),
            "--dictionaries",
            str(dictionaries),
            "--data",
            str(data),
        ],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    found = json.loads(report.read_text(encoding="utf-8"))
    assert done.returncode == 1, found
    assert found["ok"] is False
    assert "missing_lazy" in found["lazy_exports_failed"]
    assert "ModuleNotFoundError" in found["lazy_exports_failed"]["missing_lazy"]
    assert "missing_lazy" in found["error"]
    problems = build.lazy_exports_loaded(found)
    assert len(problems) == 1
    assert "missing_lazy" in problems[0]
