"""The patch guard accepts existing sites and rejects ineffective facade patches."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from importlib import import_module
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType

import pytest
from tests.facades import patch_guard
from tools.facades import SPLITS

TESTS = Path(__file__).parent
PATCH_MODULES = {
    *SPLITS,
    *SPLITS.values(),
    "polyglotic_desktop.main.auth",
    "polyglotic_desktop.main.boot",
    "polyglotic_desktop.main.capture_setup",
    "polyglotic_desktop.main.cli",
    "polyglotic_desktop.main.first_window",
    "polyglotic_desktop.main.pack_start",
    "polyglotic_desktop.main.recording_setup",
    "polyglotic_desktop.main.releases_and_notices",
    "polyglotic_desktop.main.window_wiring",
}

SITES = {
    "polyglotic_desktop.adapters.sqlite_learning.VERSION",
    "polyglotic_desktop.adapters.sqlite_learning._LATEST_SCHEMA",
    "polyglotic_desktop.adapters.sqlite_learning._MIGRATIONS",
    "polyglotic_desktop.connection.session.time",
    "polyglotic_desktop.main._start_and_run",
    "polyglotic_desktop.main.auth.wire_auth",
    "polyglotic_desktop.main.boot.JsonSettingsStore",
    "polyglotic_desktop.main.boot.QApplication",
    "polyglotic_desktop.main.boot._BUILD_IDENTITY",
    "polyglotic_desktop.main.boot.open_outbox",
    "polyglotic_desktop.main.boot.os_adapters",
    "polyglotic_desktop.main.boot.run_installer_hooks",
    "polyglotic_desktop.main.boot.this_copys_release",
    "polyglotic_desktop.main.capture_setup.APP_CHECK_MS",
    "polyglotic_desktop.main.capture_setup.start_capture",
    "polyglotic_desktop.main.cli.command_line",
    "polyglotic_desktop.main.first_window.asked",
    "polyglotic_desktop.main.installed",
    "polyglotic_desktop.main.learner_tools",
    "polyglotic_desktop.main.new_interface",
    "polyglotic_desktop.main.open_learning_store",
    "polyglotic_desktop.main.pack_learner_tools",
    "polyglotic_desktop.main.pack_start.JAPANESE_DICTIONARY",
    "polyglotic_desktop.main.prepare_start",
    "polyglotic_desktop.main.recording_setup.setup_recording",
    "polyglotic_desktop.main.releases_and_notices.datetime",
    "polyglotic_desktop.main.releases_and_notices.release_notes",
    "polyglotic_desktop.main.show_first_window",
    "polyglotic_desktop.main.show_whats_new",
    "polyglotic_desktop.main.window_wiring.wire_history",
    "polyglotic_desktop.ui_next.render.caption_layout.QFontMetricsF",
    "polyglotic_desktop.ui_next.render.caption_layout.QTextLayout",
    "polyglotic_desktop.ui_next.render.caption_layout._arrow_curves",
    "polyglotic_desktop.ui_next.render.caption_layout._bar_strokes",
    "polyglotic_desktop.ui_next.render.caption_layout._coloured_words",
    "polyglotic_desktop.ui_next.render.caption_layout._flow_arrows",
    "polyglotic_desktop.ui_next.render.caption_layout._reading_colours",
    "polyglotic_desktop.ui_next.render.caption_layout._underlines",
    "polyglotic_desktop.ui_next.render.caption_layout.romaji",
    "polyglotic_desktop.ui_next.caption_window.on_a_mac",
    "polyglotic_desktop.ui_next.caption_window.reduced_motion",
    "polyglotic_desktop.ui_next.caption_window.time",
    "polyglotic_desktop.ui_next.caption_windows.stored_windows",
    "polyglotic_desktop.ui_next.caption_windows.time",
    "polyglotic_desktop.ui_next.home.QDate",
    "polyglotic_desktop.ui_next.home.QDateTime",
    "polyglotic_desktop.ui_next.home.datetime",
    "polyglotic_desktop.ui_next.home.on_linux",
    "polyglotic_desktop.ui_next.panels.RESPELLED_WORD_LIMIT",
    "polyglotic_desktop.ui_next.transcript_window.SECONDARY_CONTROLS_DELAY_MS",
}


def patch_sites(tests: Path = TESTS) -> Iterator[tuple[str, str, str]]:
    """(test file, module, name) for each `monkeypatch.setattr` on a split
    module, by alias (`setattr(main, "X", ...)`) or by string."""
    for where, _test, module, name in patch_guard.patch_sites(PATCH_MODULES, tests):
        yield where, module, name


def test_the_baseline_lists_exactly_todays_dead_patches() -> None:
    """Reject new dead patches and stale exceptions for patches already fixed."""
    listed = patch_guard.baseline()
    assert patch_guard.judged_here(listed) == patch_guard.dead_patches(), (
        f"the dead patches changed: run {patch_guard.COMMAND}"
    )
    assert all(patch.startswith("polyglotic_desktop.") for patch in listed)


def test_today_s_patch_sites_are_listed_and_pass() -> None:
    found = sorted(set(patch_sites()))
    problems = [
        f"{where}: {reason}"
        for where, module, name in found
        if (reason := patch_guard.problem(import_module(module), name, PATCH_MODULES))
    ]
    assert problems == []
    assert {f"{module}.{name}" for _where, module, name in found} == SITES


def test_the_guard_is_on_in_this_suite() -> None:
    assert hasattr(pytest.MonkeyPatch.setattr, "__wrapped__")


@pytest.fixture
def moved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A fake move: `fakeguard.helper` went to `fakeguard.parts`; the facade
    only re-exports it, and the code that reads it moved too."""
    package = tmp_path / "fakeguard"
    package.mkdir()
    (package / "parts.py").write_text(
        "def helper():\n    return 1\n\n\ndef caller():\n    return helper()\n",
        encoding="utf-8",
    )
    (package / "__init__.py").write_text(
        "from .parts import caller, helper\n\nLIMIT = 3\n\n\ndef own():\n    return LIMIT\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    yield
    for name in [name for name in sys.modules if name.split(".")[0] == "fakeguard"]:
        del sys.modules[name]


def test_a_planted_facade_patch_fails_naming_the_owner(moved: None) -> None:
    guarded = pytest.MonkeyPatch()
    guarded_setattr = patch_guard.guard({"fakeguard"})
    facade = import_module("fakeguard")
    try:
        with pytest.raises(
            patch_guard.FacadePatch, match="patch fakeguard.parts.helper instead"
        ):
            guarded_setattr(guarded, facade, "helper", lambda: 2)
        with pytest.raises(
            patch_guard.FacadePatch, match="patch fakeguard.parts.helper instead"
        ):
            guarded_setattr(guarded, "fakeguard.helper", lambda: 2)
        # The facade's own code reads LIMIT: patching it there still works.
        guarded_setattr(guarded, facade, "LIMIT", 4)
        assert facade.own() == 4
        # Patching the owner is the fix.
        guarded_setattr(guarded, import_module("fakeguard.parts"), "helper", lambda: 2)
        assert facade.caller() == 2
    finally:
        guarded.undo()


@pytest.fixture
def app_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """A fake app module outside `SPLITS`, `polyglotic_desktop.fakeguard`,
    that re-exports `helper` from `polyglotic_desktop.fakeguard_parts`
    without reading it, and reads its own `LIMIT`."""
    sources = {
        "fakeguard_parts": "def helper():\n    return 1\n\n\ndef caller():\n"
        "    return helper()\n",
        "fakeguard": "from polyglotic_desktop.fakeguard_parts import caller, helper\n\n"
        "LIMIT = 3\n\n\ndef own():\n    return LIMIT\n",
    }
    for short, source in sources.items():
        name = f"polyglotic_desktop.{short}"
        assert name not in SPLITS
        path = tmp_path / f"{short}.py"
        path.write_text(source, encoding="utf-8")
        spec = spec_from_file_location(name, path)
        assert spec and spec.loader
        module = module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)
    return sys.modules["polyglotic_desktop.fakeguard"]


def test_a_new_dead_patch_on_any_app_module_fails(
    app_module: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The suite's own `monkeypatch`, on an app module that isn't split."""
    with pytest.raises(
        patch_guard.FacadePatch,
        match="patch polyglotic_desktop.fakeguard_parts.helper instead",
    ):
        monkeypatch.setattr(app_module, "helper", lambda: 2)
    with pytest.raises(patch_guard.FacadePatch):
        monkeypatch.setattr("polyglotic_desktop.fakeguard.helper", lambda: 2)
    monkeypatch.setattr(app_module, "LIMIT", 4)  # its own code reads it
    assert app_module.own() == 4


def test_a_listed_dead_patch_still_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    for patch in patch_guard.judged_here(patch_guard.baseline()):
        module, _, name = patch.rpartition(".")
        monkeypatch.setattr(
            import_module(module), name, getattr(import_module(module), name)
        )
