"""Every setting changed and put back:
the verdict on made-up sweeps and the real learner journey on GitHub's Mac."""

import dataclasses
import faulthandler
import io
import json
import logging
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path, PurePath
from textwrap import dedent
from types import SimpleNamespace
from typing import IO, Any, Self

import pytest
from PySide6 import QtCore
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QPushButton,
    QStyle,
    QStyleOptionButton,
    QVBoxLayout,
    QWidget,
)
from tests import faulthandler_kept
from tests.ui.fakes import FakeAppList, MemorySettingsStore

from polyglotic_desktop.dialog_widgets import Segmented
from polyglotic_desktop.main import new_interface
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import SwitchButton, WrapCheckBox
from polyglotic_desktop.ui_next.settings_page import GROUPS, SettingsPage
from tools import app_tour as kit
from tools import macos_settings_sweep as sweep
from tools import macos_sweep_evidence as evidence

RAN = [{"check": "sweep: settings ran", "ok": True, "detail": ""}]


def row(where: str, what: str, stored: dict[str, Any] | None = None,
        log: list[str] | None = None) -> dict[str, Any]:  # fmt: skip
    return {"where": where, "what": what, "stored": stored or {}, "log": log or [],
            "error_boxes": []}  # fmt: skip


def swept(
    *rows: dict[str, Any], first: Any = None, final: Any = None
) -> dict[str, Any]:
    padding = [row("Settings > look", f"slider {n}") for n in range(sweep.ENOUGH)]
    return {
        "changes": [*padding, *rows],
        "first_stored": first if first is not None else {"word_links": "arrows"},
        "final_stored": final if final is not None else {"word_links": "arrows"},
    }


def judged(found: list[dict[str, Any]]) -> dict[str, str]:
    return {c["check"]: c["outcome"] for c in found}


def test_a_sweep_that_put_everything_back_passes() -> None:
    found = sweep.verdict(
        swept(
            row("Settings > links", "toggle Off", {"word_links": ["arrows", "off"]}),
            row(
                "Settings > links",
                "toggle Off: back",
                {"word_links": ["off", "arrows"]},
            ),
        ),
        RAN,
    )
    assert judged(found) == {
        "every_part_ran": "pass",
        "enough_changed": "pass",
        "no_error": "pass",
        "put_back": "pass",
        "warnings": "pass",
    }


def test_a_setting_not_put_back_fails_naming_the_control() -> None:
    found = sweep.verdict(
        swept(
            row(
                "Settings > app",
                "toggle Larger",
                {"app_text_size": ["normal", "larger"]},
            ),
            row("Settings > app", "toggle Larger: back"),
            first={"app_text_size": "normal"},
            final={"app_text_size": "larger"},
        ),
        RAN,
    )
    (put_back,) = [c for c in found if c["check"] == "put_back"]
    assert put_back["outcome"] == "fail"
    assert put_back["facts"]["left"] == {
        "app_text_size": {
            "was_then": ["normal", "larger"],
            "by": ["Settings > app / toggle Larger"],
        }
    }


def test_a_preset_put_back_by_a_later_change_passes() -> None:
    """A preset's pair may leave colours changed that a later one puts
    back: only what the end holds is judged."""
    found = sweep.verdict(
        swept(
            row("Settings > look", "toggle Broadcast", {"opacity": [0.72, 1.0]}),
            row("Settings > look", "toggle Broadcast: back"),
            row("Settings > look", "toggle Custom", {"opacity": [1.0, 0.72]}),
            first={"opacity": 0.72},
            final={"opacity": 0.72},
        ),
        RAN,
    )
    assert judged(found)["put_back"] == "pass"


def test_a_control_known_not_to_put_back_is_a_note_until_fixed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    where, what = "Settings > links", "toggle Quiet view"
    monkeypatch.setattr(sweep, "KNOWN", {f"{where} / {what}": "being fixed"})
    found = sweep.verdict(
        swept(
            row(where, what, {"word_links": ["arrows", "off"]}),
            row(where, f"{what}: back"),
            first={"word_links": "arrows"},
            final={"word_links": "off"},
        ),
        RAN,
    )
    assert judged(found)["put_back"] == "pass"
    assert judged(found)["put_back_known"] == "note"


def test_what_use_moves_and_what_the_sweep_first_wrote_arent_judged() -> None:
    found = sweep.verdict(
        swept(
            first={"geometry": [1, 2], "changed": ["learning"]},
            final={
                "geometry": [3, 4],
                "changed": ["learning", "theme"],
                "caption_lab": {"fill": "paired"},
            },
        ),
        RAN,
    )
    (put_back,) = [c for c in found if c["check"] == "put_back"]
    assert put_back["outcome"] == "pass"
    assert put_back["facts"]["first_written"] == ["caption_lab.fill"]


def test_an_error_too_few_changes_or_a_part_that_broke_fails() -> None:
    errored = sweep.verdict(
        swept(row("menu bar", "Pause", log=["ERROR polyglotic: it broke"])), RAN
    )
    assert judged(errored)["no_error"] == "fail"
    few = sweep.verdict({"changes": [], "first_stored": {}, "final_stored": {}}, RAN)
    assert judged(few)["enough_changed"] == "fail"
    broke = sweep.verdict(
        swept(), [{"check": "settings ran", "ok": False, "detail": "x"}]
    )
    assert judged(broke)["every_part_ran"] == "fail"
    warned = sweep.verdict(swept(row("app", "x", log=["WARNING a: b"])), RAN)
    assert judged(warned)["warnings"] == "note"


@pytest.mark.parametrize(
    ("suffix", "body"),
    [
        (".ips", json.dumps({"bug_type": "309"}) + "\n" + json.dumps({"pid": 42})),
        (".crash", "Process: Python [42]\n"),
    ],
)
def test_sweep_keeps_only_its_own_new_native_crash_report(
    tmp_path: Path, suffix: str, body: str
) -> None:
    # Exercise discovery and copying across separate report and output folders.
    reports = tmp_path / "reports"
    reports.mkdir()
    out = tmp_path / "sweep"
    out.mkdir()
    previous = reports / f"previous{suffix}"
    previous.write_text(body, encoding="utf-8")
    (reports / f"another-process{suffix}").write_text(
        body.replace("42", "43"), encoding="utf-8"
    )
    (reports / f"unfinished{suffix}").write_text("{", encoding="utf-8")
    (reports / f"current{suffix}").write_text(body, encoding="utf-8")

    evidence.collect_report(reports, {previous}, 42, out)

    assert {path.name for path in out.iterdir()} == {f"native-crash{suffix}"}
    assert (out / f"native-crash{suffix}").read_text(encoding="utf-8") == body


# Independently identifiable controls and saved preferences per accordion section.
PREFERENCES: dict[str, tuple[tuple[str, str], ...]] = {
    "languages": (
        ("settings.languages.mandarin_script", "mandarin_script"),
        ("look.japanese_reading", "japanese_reading"),
    ),
    "look": (
        ("settings.window_theme", "window_theme"),
        ("settings.caption_contrast", "caption_contrast"),
    ),
    "words": (
        ("look.word_links", "word_links"),
        ("look.link_limit.zh", "language_choices.zh.links_from"),
    ),
    "sessions": (("settings.side_panel_tab", "side_panel_tab"),),
    "keys": (("hotkeys.line_keys", "line_keys_on"),),
}


def _assert_settings_round_trips(report: dict[str, Any]) -> None:
    groups = _settings_actions(report)
    assert groups.keys() == PREFERENCES.keys()
    assert report["settings"].keys() == PREFERENCES.keys()
    seen_controls: dict[str, set[str]] = {}
    for group, actions in groups.items():
        expected = dict(PREFERENCES[group])
        seen: set[tuple[str, Any]] = set()
        for change, back in zip(actions[::2], actions[1::2], strict=True):
            assert back["what"] == change["what"] + ": back"
            assert change["what"] in report["settings"][group]
            effect, restored = change["effect"], back["effect"]
            assert effect["control"] == restored["control"]
            before, after = effect["before"], effect["after"]
            assert before != after
            assert (restored["before"], restored["after"]) == (after, before)
            choice = (effect["control"], after)
            assert choice not in seen
            seen.add(choice)
            if effect["control"] in expected:
                field = expected[effect["control"]]
                was, now = change["stored"][field]
                if field == "mandarin_script":
                    # The first choice makes the system default explicit.
                    before = "traditional" if before else "simplified"
                    after = "traditional" if after else "simplified"
                    assert was in (None, before)
                else:
                    assert was == before
                assert now == after
                assert back["stored"][field] == [after, before]
        controls = {name for name, _ in seen}
        seen_controls[group] = controls
        for control, _field in PREFERENCES[group]:
            assert control in controls, (group, control)
    # Nested sweeps (readings under Languages; word_links_style & link_limits under Words)
    # exercise their controls cleanly without gaps.
    assert {
        "look.reading_system",
        "look.japanese_reading",
        "look.reading_zh",
    } <= seen_controls["languages"]
    assert {
        "look.word_link_coverage",
        "look.word_links",
        "look.link_limit.zh",
    } <= seen_controls["words"]
    assert not [note for note in report["notes"] if "unavailable" in note]


def _settings_actions(report: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for action in report["changes"]:
        if action["where"].startswith("Settings > "):
            group = action["where"].removeprefix("Settings > ")
            groups.setdefault(group, []).append(action)
    return groups


@pytest.mark.macos_only
def test_sweep_visits_current_settings_groups(tmp_path: Path) -> None:
    if not evidence.hosted_mac():
        pytest.skip("The learner journey needs a GitHub-hosted Mac")
    code = evidence.main([str(tmp_path)])
    report = json.loads((tmp_path / "sweep.json").read_text(encoding="utf-8"))
    _assert_settings_round_trips(report)
    assert code == 0


def test_hub_exposes_settings_page_for_sweep_subclassing() -> None:
    import polyglotic_desktop.main.hub as hub_module

    assert hub_module.SettingsPage is SettingsPage


@pytest.mark.macos_only
def test_incomplete_settings_phase_blocks_sweep(tmp_path: Path) -> None:
    if not evidence.hosted_mac():
        pytest.skip("The learner journey needs a GitHub-hosted Mac")
    from tests.ui.test_check_install import sample_dictionaries

    # Keep registration, the driver and the verdict intact. Make just one
    # real row unavailable in the disposable learner process.
    program = dedent("""
        import runpy
        import polyglotic_desktop.main.hub as hub_module
        from polyglotic_desktop.ui_next import settings_page

        class UnavailableKeys(settings_page.SettingsPage):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.rows["keyboard_shortcuts"].setEnabled(False)

        hub_module.SettingsPage = UnavailableKeys
        runpy.run_module("tools.macos_settings_sweep", run_name="__main__")
    """)
    out = tmp_path / "sweep"
    dictionaries = sample_dictionaries(tmp_path / "dictionaries")
    result = subprocess.run(
        [sys.executable, "-c", program, str(out), "--dictionaries", str(dictionaries)],
        check=False,
        env=evidence.cocoa_env(),
    )
    report = json.loads((out / "sweep.json").read_text(encoding="utf-8"))
    verdict = json.loads((out / "sweep-checks.json").read_text(encoding="utf-8"))
    checks = verdict["checks"]
    outcomes = judged(checks)
    assert outcomes["every_part_ran"] == "fail"
    failed = next(c for c in checks if c["check"] == "every_part_ran")
    assert failed["said"] == "sweep: settings ran: missing Settings groups: keys"
    assert report["settings"]["keys"] == []
    assert _settings_actions(report).keys() == PREFERENCES.keys() - {"keys"}
    assert len(report["changes"]) >= 100
    assert outcomes["enough_changed"] == "pass"
    assert outcomes["no_error"] == outcomes["put_back"] == "pass"
    assert result.returncode == 1


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    app = QApplication.instance() or QApplication(["test"])
    assert isinstance(app, QApplication)
    yield app


class _StubCaptionWindow:
    """Minimal visible caption-window stand-in for offscreen Settings sweeps."""

    def __init__(self) -> None:
        self._rect = QRect(sweep.START)
        self.choices = None
        self.view = SimpleNamespace(lines=[object()])
        self.settings_open = False

    def isVisible(self) -> bool:
        return True

    def setGeometry(self, rect: QRect) -> None:
        self._rect = QRect(rect)

    def geometry(self) -> QRect:
        return QRect(self._rect)


def _empty_step(*_args: object, **_kwargs: object) -> Iterator[Any]:
    yield from ()


def _drive_steps(qapp: QApplication, steps: kit.Step) -> None:
    """Run a sweep step generator synchronously against the Qt event loop."""
    for predicate, timeout, what in steps:
        qapp.processEvents()
        if not what:
            # kit.pause(...) yields an empty `what`; flush pending Qt events
            # without burning wall-clock seconds in offscreen tests.
            continue
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() >= deadline:
                kit.check(f"waited for {what}", False, "timed out")
                break
            QTest.qWait(10)
            qapp.processEvents()


class _SyncJsonSettingsStore(MemorySettingsStore):
    """Freeze JSON at save time so unsaved mutations cannot reach the sweep."""

    def __init__(self, initial: Mapping[str, object]) -> None:
        super().__init__(initial)
        self.snapshot = json.dumps(self.values, ensure_ascii=False)

    def save(self, values: Mapping[str, object]) -> None:
        super().save(values)
        self.snapshot = json.dumps(self.values, ensure_ascii=False)


def _sweep_store(
    monkeypatch: pytest.MonkeyPatch, initial: Mapping[str, object]
) -> _SyncJsonSettingsStore:
    store = _SyncJsonSettingsStore(initial)
    report = b""

    class SweepOutput(PurePath):
        # Keep the sweep's paths, JSON serialization and save-time snapshots.
        # Each checkpoint replaces the previous report, just as on disk.
        def read_text(self, *, encoding: str) -> str:
            if self == PurePath("out/data/settings.json"):
                return store.snapshot
            assert self == PurePath("out/sweep.json")
            return report.decode(encoding)

        def write_text(self, data: str, *, encoding: str) -> int:
            nonlocal report
            assert self == PurePath("out/sweep.json")
            assert encoding == "utf-8"
            report = data.encode(encoding)
            return len(data)

        def open(self, mode: str, *, encoding: str) -> IO[str]:
            # The hang watchdog needs a live descriptor. The session already
            # keeps one open and replays its trace on CI failures.
            assert self == PurePath("out/stacks.txt")
            assert mode == "w" and encoding == "utf-8"
            assert faulthandler_kept.TRACE is not None
            return faulthandler_kept.TRACE

    monkeypatch.setattr(kit, "OUT", SweepOutput("out"))
    return store


def test_change_leaves_a_readable_report_before_the_sweep_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The evidence collector needs a real file even if the learner exits early.
    monkeypatch.setattr(kit, "OUT", tmp_path)
    monkeypatch.setattr(kit, "STATE", {})
    monkeypatch.setattr(sweep, "SWEEP", {"changes": [], "notes": []})
    recorded = sweep.Change("Settings > app", "language to 日本語").done()
    report = json.loads((tmp_path / "sweep.json").read_text(encoding="utf-8"))
    assert report["changes"] == [recorded]


@contextmanager
def _capture_offscreen_warnings(request: pytest.FixtureRequest) -> Iterator[None]:
    """Keep repeated Qt backend warnings in pytest's report without writing
    each popup's messages to its file-backed stderr capture."""
    if (
        QApplication.platformName() != "offscreen"
        or request.config.getoption("capture") != "fd"
    ):
        yield
        return

    messages: list[str] = []

    def capture(
        kind: QtCore.QtMsgType, context: QtCore.QMessageLogContext, text: str
    ) -> None:
        if previous is not None:
            previous(kind, context, text)
            return
        # PySide warns about the deprecated QtSystemMsg alias when formatting
        # a critical message, which loses the diagnostic under -W error.
        if kind == QtCore.QtMsgType.QtCriticalMsg:
            print(
                f"{context.category} {kind.name}: {text}", file=sys.stderr, flush=True
            )
            return
        line = QtCore.qFormatLogMessage(kind, context, text)
        if kind == QtCore.QtMsgType.QtWarningMsg and text in (
            "This plugin does not support raise()",
            "This plugin does not support grabbing the keyboard",
        ):
            messages.append(line + "\n")
        else:
            print(line, file=sys.stderr, flush=True)

    previous = QtCore.qInstallMessageHandler(capture)
    try:
        yield
    finally:
        QtCore.qInstallMessageHandler(previous)
        request.node.add_report_section("call", "stderr", "".join(messages))


def _run_offscreen_settings_sweep(
    qapp: QApplication,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    *,
    prepare_page: Callable[[SettingsPage], None] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Drive `sweep.sweep()` against a real offscreen `SettingsPage` and
    `MainWindow` wired through `DesktopApp` + `new_interface`."""
    before_windows = {id(widget) for widget in qapp.topLevelWidgets()}
    if qapp.platformName() == "offscreen":
        # These sweeps check control and saved values. The checkbox rendering
        # tests exercise the stylesheet's file-backed SVG tick.
        monkeypatch.setattr(style, "tick", lambda _colour: "")
    store = _sweep_store(
        monkeypatch,
        AppSettings(learning="zh", history_enabled=False).to_stored(),
    )
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    checkpoint = ""
    try:
        window = built.hub.window
        window.resize(1100, 740)
        window.show()
        qapp.processEvents()
        if prepare_page is not None:
            prepare_page(built.hub.settings)
            qapp.processEvents()

        captions = _StubCaptionWindow()
        monkeypatch.setattr(kit, "RESULTS", {"checks": [], "facts": {}, "pictures": []})
        monkeypatch.setattr(kit, "STATE", {"interface": built, "desktop": desktop})
        monkeypatch.setattr(kit, "caption_window", lambda: captions)
        monkeypatch.setattr(kit, "finished_lines", lambda: [object()])
        monkeypatch.setattr(sweep, "SWEEP", {"changes": [], "notes": []})
        monkeypatch.setattr(sweep, "shot", lambda *_a, **_k: None)
        monkeypatch.setattr(sweep, "activate", lambda: None)
        monkeypatch.setattr(sweep, "_caption_popover", _empty_step)
        monkeypatch.setattr(sweep, "_language_popover", _empty_step)
        monkeypatch.setattr(sweep, "menu_bar", _empty_step)
        monkeypatch.setattr(sweep, "lookup_and_say", _empty_step)
        monkeypatch.setattr(sweep, "words_and_transcript", _empty_step)

        try:
            with _capture_offscreen_warnings(request):
                _drive_steps(qapp, sweep.sweep())
        finally:
            # Retain the last checkpoint even if the driver itself failed.
            checkpoint = (kit.OUT / "sweep.json").read_text(encoding="utf-8")
            request.node.add_report_section("call", "sweep.json", checkpoint)
        report = json.loads(checkpoint)
        checks = sweep.verdict(report, kit.RESULTS["checks"])
        return report, checks
    except KeyboardInterrupt:
        # Pytest skips the call report on Ctrl-C. Keep the last complete
        # checkpoint in the same session trace as the hang watchdog.
        trace = faulthandler_kept.TRACE
        if checkpoint and trace is not None:
            print(
                f"Interrupted settings sweep.json\n{checkpoint}", file=trace, flush=True
            )
        raise
    finally:
        faulthandler.cancel_dump_traceback_later()
        logging.getLogger().removeHandler(sweep.HEARD)
        desktop.close()
        built.close()
        for widget in qapp.topLevelWidgets():
            if id(widget) not in before_windows:
                widget.close()
                widget.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()


def test_interrupted_sweep_flushes_the_last_checkpoint_to_the_session_trace(
    qapp: QApplication, request: pytest.FixtureRequest
) -> None:
    def interrupted_sweep() -> kit.Step:
        sweep.Change("Settings > languages", "日本語").done()
        sweep.Change("Settings > languages", "日本語: back").done()
        sweep.SWEEP["changes"].clear()  # Only the serialized checkpoint survives.
        raise KeyboardInterrupt

    buffer = io.BytesIO()
    with (
        io.TextIOWrapper(buffer, encoding="utf-8") as trace,
        pytest.MonkeyPatch.context() as patch,
    ):
        patch.setattr(faulthandler_kept, "TRACE", trace)
        patch.setattr(sweep, "sweep", interrupted_sweep)
        with pytest.raises(KeyboardInterrupt):
            _run_offscreen_settings_sweep(qapp, request, patch)
        # Read below the text buffer to check the diagnostic was flushed.
        header, _, data = buffer.getvalue().decode().partition("\n")
        assert "sweep.json" in header
        assert [row["what"] for row in json.loads(data)["changes"]] == [
            "日本語",
            "日本語: back",
        ]


def test_settings_groups_visits_all_seven_groups_offscreen(
    qapp: QApplication,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report, checks = _run_offscreen_settings_sweep(qapp, request, monkeypatch)
    _assert_settings_round_trips(report)
    outcomes = judged(checks)
    assert outcomes["every_part_ran"] == "pass"
    assert outcomes["no_error"] == "pass"
    assert outcomes["put_back"] == "pass"


def test_settings_sweep_does_not_collapse_already_expanded_nested_sections(
    qapp: QApplication,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pre-expanded nested sub-sections (readings, link_limits, word_links_style)
    stay open instead of being toggled shut by the sweep."""

    def pre_expand(page: SettingsPage) -> None:
        page.show_section("readings")
        page.word_links.expand_sub("link_limits")

    report, checks = _run_offscreen_settings_sweep(
        qapp, request, monkeypatch, prepare_page=pre_expand
    )
    _assert_settings_round_trips(report)
    outcomes = judged(checks)
    assert outcomes["every_part_ran"] == "pass"
    assert outcomes["no_error"] == "pass"
    assert outcomes["put_back"] == "pass"


def test_settings_groups_blocks_missing_group_offscreen(
    qapp: QApplication,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report, checks = _run_offscreen_settings_sweep(
        qapp,
        request,
        monkeypatch,
        prepare_page=lambda page: page.rows["keyboard_shortcuts"].setEnabled(False),
    )
    outcomes = judged(checks)
    assert outcomes["every_part_ran"] == "fail"
    failed = next(c for c in checks if c["check"] == "every_part_ran")
    assert failed["said"] == "sweep: settings ran: missing Settings groups: keys"
    assert report["settings"]["keys"] == []
    assert _settings_actions(report).keys() == PREFERENCES.keys() - {"keys"}
    assert outcomes["no_error"] == outcomes["put_back"] == "pass"


@dataclasses.dataclass(frozen=True)
class _FakeAdapters:
    on_top: str
    foreground_watch: str
    keys: str
    speaker: str
    hold_key: str = "safe_hold_key"
    hotkeys: str = "safe_hotkeys"
    mic_capture: str = "safe_mic"
    system_capture: str = "safe_system"
    mic_permission: str | None = "safe_mic_permission"


def test_sweep_evidence_forces_cocoa_env_over_offscreen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("POLYGLOTIC_SWEEP_SENTINEL", "keep")
    monkeypatch.setattr(evidence, "hosted_mac", lambda: True)

    captured: dict[str, Any] = {}

    class _FakePopen:
        def __init__(self, command: list[str], **kwargs: Any) -> None:
            captured["command"] = command
            captured["env"] = kwargs.get("env")
            self.pid = 4242

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def wait(self) -> int:
            return 0

    monkeypatch.setattr(evidence.subprocess, "Popen", _FakePopen)
    # Run the collector with its real scratch and output directories.
    code = evidence.main([str(tmp_path), "--dictionaries", str(tmp_path)])

    assert code == 0
    assert captured["command"][:3] == [
        sys.executable,
        "-m",
        "tools.macos_settings_sweep",
    ]
    assert captured["env"] is not None
    assert captured["env"]["QT_QPA_PLATFORM"] == "cocoa"
    assert captured["env"]["POLYGLOTIC_SWEEP_SENTINEL"] == "keep"
    assert evidence.cocoa_env()["QT_QPA_PLATFORM"] == "cocoa"
    assert evidence.cocoa_env({"QT_QPA_PLATFORM": "offscreen", "X": "1"}) == {
        "QT_QPA_PLATFORM": "cocoa",
        "X": "1",
    }


def test_diagnostic_reports_dir_prefers_keychain_home_over_synthetic_home(
    test_profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synthetic_home = test_profile / "synthetic-home"
    real_home = test_profile / "real-home"
    monkeypatch.setenv("HOME", str(synthetic_home))
    monkeypatch.setenv("USERPROFILE", str(synthetic_home))
    monkeypatch.setenv("POLYGLOTIC_MACOS_TEST_KEYCHAIN_HOME", str(real_home))

    expected = real_home / "Library/Logs/DiagnosticReports"
    assert evidence.diagnostic_reports_dir() == expected
    assert (
        evidence.diagnostic_reports_dir(
            {
                "HOME": str(synthetic_home),
                "POLYGLOTIC_MACOS_TEST_KEYCHAIN_HOME": str(real_home),
            }
        )
        == expected
    )


@pytest.mark.parametrize("keychain_home", [None, "", "   "])
def test_diagnostic_reports_dir_falls_back_to_path_home_when_unset_or_blank(
    test_profile: Path,
    monkeypatch: pytest.MonkeyPatch,
    keychain_home: str | None,
) -> None:
    synthetic_home = test_profile / "synthetic-home"
    monkeypatch.setenv("HOME", str(synthetic_home))
    monkeypatch.setenv("USERPROFILE", str(synthetic_home))
    if keychain_home is None:
        monkeypatch.delenv("POLYGLOTIC_MACOS_TEST_KEYCHAIN_HOME", raising=False)
        explicit_env: dict[str, str] = {"HOME": str(synthetic_home)}
    else:
        monkeypatch.setenv("POLYGLOTIC_MACOS_TEST_KEYCHAIN_HOME", keychain_home)
        explicit_env = {
            "HOME": str(synthetic_home),
            "POLYGLOTIC_MACOS_TEST_KEYCHAIN_HOME": keychain_home,
        }

    expected = Path.home() / "Library/Logs/DiagnosticReports"
    assert expected == synthetic_home / "Library/Logs/DiagnosticReports"
    assert evidence.diagnostic_reports_dir() == expected
    assert evidence.diagnostic_reports_dir(explicit_env) == expected


def test_sweep_evidence_main_collects_crash_report_from_keychain_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synthetic_home = tmp_path / "synthetic-home"
    real_home = tmp_path / "real-home"
    # The collector must find and copy only the new crash in the real home.
    real_reports = real_home / "Library/Logs/DiagnosticReports"
    real_reports.mkdir(parents=True)
    (synthetic_home / "Library/Logs/DiagnosticReports").mkdir(parents=True)

    monkeypatch.setenv("HOME", str(synthetic_home))
    monkeypatch.setenv("USERPROFILE", str(synthetic_home))
    monkeypatch.setenv("POLYGLOTIC_MACOS_TEST_KEYCHAIN_HOME", str(real_home))
    monkeypatch.setattr(evidence, "hosted_mac", lambda: True)
    monkeypatch.setattr(evidence, "REPORT_WAIT_SECONDS", 0)

    crash_body = json.dumps({"bug_type": "309"}) + "\n" + json.dumps({"pid": 4242})

    class _CrashingPopen:
        def __init__(self, _command: list[str], **_kwargs: Any) -> None:
            self.pid = 4242

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def wait(self) -> int:
            (real_reports / "Python-2026-12-16-4242.ips").write_text(
                crash_body, encoding="utf-8"
            )
            return -11

    monkeypatch.setattr(evidence.subprocess, "Popen", _CrashingPopen)
    out = tmp_path / "out"
    code = evidence.main([str(out), "--dictionaries", str(tmp_path)])

    assert code == 139
    assert (out / "native-crash.ips").read_text(encoding="utf-8") == crash_body


def test_darwin_offscreen_skips_native_cocoa_adapters_and_cocoa_keeps_them(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = qapp
    safe = _FakeAdapters(
        on_top="safe_on_top",
        foreground_watch="safe_foreground_watch",
        keys="safe_keys",
        speaker="safe_speaker",
    )
    native = _FakeAdapters(
        on_top="cocoa_on_top",
        foreground_watch="cocoa_foreground_watch",
        keys="cocoa_keys",
        speaker="cocoa_speaker",
    )
    real_calls: list[str] = []

    def fake_real(system: str) -> _FakeAdapters:
        real_calls.append(system)
        return native

    def fake_swapped(_system: str) -> _FakeAdapters:
        return safe

    monkeypatch.setattr(sweep.sys, "platform", "darwin")
    resolver = sweep._build_os_adapters(fake_real, fake_swapped, audio=None)

    # 1. Explicit QT_QPA_PLATFORM=offscreen skips all native macOS adapters.
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(sweep.QApplication, "platformName", lambda: "offscreen")
    offscreen_env = resolver()
    assert real_calls == []
    assert offscreen_env == safe

    # 2. Even without the env var, an active offscreen QApplication skips them.
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.setattr(sweep.QApplication, "platformName", lambda: "offscreen")
    offscreen_qapp = resolver("darwin")
    assert real_calls == []
    assert offscreen_qapp == safe

    # 3. Under Cocoa on Darwin, native macOS adapters are installed.
    monkeypatch.setenv("QT_QPA_PLATFORM", "cocoa")
    monkeypatch.setattr(sweep.QApplication, "platformName", lambda: "cocoa")
    cocoa = resolver()
    assert real_calls == ["darwin"]
    assert cocoa.on_top == "cocoa_on_top"
    assert cocoa.foreground_watch == "cocoa_foreground_watch"
    assert cocoa.keys == "cocoa_keys"
    assert cocoa.speaker == "cocoa_speaker"


def test_darwin_offscreen_skips_activate_in_sweep_and_cocoa_invokes_it(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sweep.sys, "platform", "darwin")

    def _run_sweep_for_platform(platform: str) -> int:
        monkeypatch.setenv("QT_QPA_PLATFORM", platform)
        monkeypatch.setattr(sweep.QApplication, "platformName", lambda: platform)
        _sweep_store(monkeypatch, {})
        captions = _StubCaptionWindow()
        fake_window = SimpleNamespace(
            go_to=lambda _page: None,
            findChild=lambda *_args: None,
        )
        activate_calls: list[str] = []
        monkeypatch.setattr(kit, "RESULTS", {"checks": [], "facts": {}, "pictures": []})
        monkeypatch.setattr(kit, "STATE", {})
        monkeypatch.setattr(kit, "hub", lambda: SimpleNamespace(window=fake_window))
        monkeypatch.setattr(kit, "caption_window", lambda: captions)
        monkeypatch.setattr(kit, "finished_lines", lambda: [object()])
        monkeypatch.setattr(sweep, "SWEEP", {"changes": [], "notes": []})
        monkeypatch.setattr(sweep, "first_run", _empty_step)
        monkeypatch.setattr(sweep, "shot", lambda *_a, **_k: None)
        monkeypatch.setattr(sweep, "activate", lambda: activate_calls.append(platform))
        monkeypatch.setattr(sweep, "_caption_popover", _empty_step)
        monkeypatch.setattr(sweep, "_language_popover", _empty_step)
        monkeypatch.setattr(sweep, "settings_groups", _empty_step)
        monkeypatch.setattr(sweep, "menu_bar", _empty_step)
        monkeypatch.setattr(sweep, "lookup_and_say", _empty_step)
        monkeypatch.setattr(sweep, "words_and_transcript", _empty_step)
        try:
            _drive_steps(qapp, sweep.sweep())
        finally:
            faulthandler.cancel_dump_traceback_later()
            logging.getLogger().removeHandler(sweep.HEARD)
        return len(activate_calls)

    assert _run_sweep_for_platform("offscreen") == 0
    assert _run_sweep_for_platform("cocoa") == 1


def test_activate_skips_objc_offscreen_and_calls_nsapplication_on_cocoa(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    from polyglotic_desktop.platform.macos import objc

    _ = qapp
    objc_calls: list[tuple[Any, ...]] = []

    def fake_cls(name: str) -> int:
        objc_calls.append(("cls", name))
        return 101

    def fake_send(target: Any, selector: str, *args: Any, **_kwargs: Any) -> int:
        objc_calls.append(("send", target, selector, *args))
        return 202

    monkeypatch.setattr(objc, "cls", fake_cls)
    monkeypatch.setattr(objc, "send", fake_send)

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(sweep.QApplication, "platformName", lambda: "offscreen")
    sweep.activate()
    assert objc_calls == []

    monkeypatch.setenv("QT_QPA_PLATFORM", "cocoa")
    monkeypatch.setattr(sweep.QApplication, "platformName", lambda: "cocoa")
    sweep.activate()
    assert objc_calls == [
        ("cls", "NSApplication"),
        ("send", 101, "sharedApplication"),
        ("send", 202, "activateIgnoringOtherApps:", True),
    ]


class _CocoaNoSpaceFilter(QObject):
    """Consume Space key events (mirroring Cocoa without Full Keyboard Access)
    while recording local mouse-press coordinates delivered to the widget."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.mouse_presses: list[QPoint] = []

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            assert isinstance(event, QKeyEvent)
            if event.key() == Qt.Key.Key_Space:
                return True
        elif event.type() == QEvent.Type.MouseButtonPress:
            assert isinstance(event, QMouseEvent)
            self.mouse_presses.append(event.position().toPoint())
        return super().eventFilter(watched, event)


def test_moves_toggles_wide_checkbox_and_switch_via_mouse_click_without_space_key(
    qapp: QApplication,
) -> None:
    host = QWidget()
    host.resize(600, 140)
    checkbox = WrapCheckBox("Hi", host)
    checkbox.setGeometry(10, 10, 540, 32)
    checkbox.setChecked(False)
    checkbox.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    checkbox_filter = _CocoaNoSpaceFilter(checkbox)
    checkbox.installEventFilter(checkbox_filter)

    switch = SwitchButton(host)
    switch.setText("Line keys")
    switch.setGeometry(10, 60, 540, 36)
    switch.setChecked(True)
    switch.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    switch_filter = _CocoaNoSpaceFilter(switch)
    switch.installEventFilter(switch_filter)

    try:
        host.show()
        qapp.processEvents()

        option = QStyleOptionButton()
        checkbox.initStyleOption(option)
        click_rect = checkbox.style().subElementRect(
            QStyle.SubElement.SE_CheckBoxClickRect, option, checkbox
        )
        assert not click_rect.isEmpty()
        assert not click_rect.contains(checkbox.rect().center())

        checkbox_moves = list(sweep._moves(checkbox))
        assert len(checkbox_moves) == 1
        go_box, undo_box = checkbox_moves[0]
        go_box()
        qapp.processEvents()
        assert checkbox.isChecked() is True
        undo_box()
        qapp.processEvents()
        assert checkbox.isChecked() is False

        assert len(checkbox_filter.mouse_presses) == 2
        box_visible = checkbox.visibleRegion().boundingRect()
        for pos in checkbox_filter.mouse_presses:
            assert click_rect.contains(pos)
            assert box_visible.contains(pos)

        switch_moves = list(sweep._moves(switch))
        assert len(switch_moves) == 1
        go_switch, undo_switch = switch_moves[0]
        go_switch()
        qapp.processEvents()
        assert switch.isChecked() is False
        undo_switch()
        qapp.processEvents()
        assert switch.isChecked() is True

        assert len(switch_filter.mouse_presses) == 2
        switch_visible = switch.visibleRegion().boundingRect()
        for pos in switch_filter.mouse_presses:
            assert switch.rect().contains(pos)
            assert switch_visible.contains(pos)
    finally:
        host.close()
        host.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()


def test_settings_control_toggles_and_restores_checkable_buttons_without_space_key(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before_windows = {id(widget) for widget in qapp.topLevelWidgets()}
    store = _sweep_store(
        monkeypatch,
        AppSettings(learning="zh", history_enabled=False).to_stored(),
    )
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    try:
        window = built.hub.window
        page = built.hub.settings
        window.resize(1100, 740)
        window.show()
        qapp.processEvents()

        checkbox = page.word_links.colour_original
        assert isinstance(checkbox, WrapCheckBox)
        switch = page.rows["keyboard_shortcuts"].findChild(
            QAbstractButton, "hotkeys.line_keys"
        )
        assert isinstance(switch, SwitchButton)

        checkbox.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        switch.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        checkbox_filter = _CocoaNoSpaceFilter(checkbox)
        switch_filter = _CocoaNoSpaceFilter(switch)
        checkbox.installEventFilter(checkbox_filter)
        switch.installEventFilter(switch_filter)

        captions = _StubCaptionWindow()
        monkeypatch.setattr(kit, "RESULTS", {"checks": [], "facts": {}, "pictures": []})
        monkeypatch.setattr(kit, "STATE", {"interface": built, "desktop": desktop})
        monkeypatch.setattr(kit, "caption_window", lambda: captions)
        monkeypatch.setattr(
            sweep,
            "SWEEP",
            {"changes": [], "notes": [], "settings": {group: [] for group in GROUPS}},
        )
        monkeypatch.setattr(sweep, "shot", lambda *_a, **_k: None)

        initial_checkbox = checkbox.isChecked()
        initial_switch = switch.isChecked()
        initial_stored = sweep.stored()

        for group, field, control in (
            ("words", "colour_original_links", checkbox),
            ("keys", "line_keys_on", switch),
        ):
            sweep._press(window.nav_buttons["settings"])
            qapp.processEvents()
            group_button = page.findChild(QPushButton, f"settings.group.{group}")
            assert group_button is not None
            page.ensureWidgetVisible(group_button)
            sweep._press(group_button)
            qapp.processEvents()
            _drive_steps(qapp, sweep._settings_control(page, group, field, control))

        assert checkbox.isChecked() is initial_checkbox
        assert switch.isChecked() is initial_switch
        assert (
            sweep.stored()["colour_original_links"]
            == initial_stored["colour_original_links"]
        )
        assert sweep.stored()["line_keys_on"] == initial_stored["line_keys_on"]
        assert len(sweep.SWEEP["settings"]["words"]) == 1
        assert len(sweep.SWEEP["settings"]["keys"]) == 1
        assert all(c["ok"] for c in kit.RESULTS["checks"])

        option = QStyleOptionButton()
        checkbox.initStyleOption(option)
        click_rect = checkbox.style().subElementRect(
            QStyle.SubElement.SE_CheckBoxClickRect, option, checkbox
        )
        assert len(checkbox_filter.mouse_presses) == 2
        assert all(click_rect.contains(pos) for pos in checkbox_filter.mouse_presses)
        assert len(switch_filter.mouse_presses) == 2
    finally:
        desktop.close()
        built.close()
        for widget in qapp.topLevelWidgets():
            if id(widget) not in before_windows:
                widget.close()
                widget.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()


def test_popover_rows_visits_segmented_alternatives_and_restores_original(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state: dict[str, object] = {"caption_panel": "dark", "extra_toggle": False}
    store = _sweep_store(monkeypatch, state)

    class _Popover(QWidget):
        def __init__(self) -> None:
            super().__init__()
            layout = QVBoxLayout(self)
            panel_row = QWidget(self)
            panel_layout = QVBoxLayout(panel_row)
            self.panel = Segmented(
                [("dark", "Dark"), ("light", "Light"), ("app", "Match the app")],
                "dark",
            )
            self.panel.changed.connect(self._on_panel)
            panel_layout.addWidget(self.panel)
            layout.addWidget(panel_row)

            self.extra = QPushButton("Extra toggle", self)
            self.extra.setCheckable(True)
            self.extra.setChecked(False)
            self.extra.toggled.connect(self._on_extra)
            layout.addWidget(self.extra)

            self.rows: dict[str, QWidget] = {
                "panel": panel_row,
                "extra": self.extra,
            }

        def _on_panel(self, value: object) -> None:
            state["caption_panel"] = str(value)
            store.save(state)

        def _on_extra(self, checked: bool) -> None:
            state["extra_toggle"] = checked
            store.save(state)

    popover = _Popover()
    captions = _StubCaptionWindow()
    monkeypatch.setattr(kit, "STATE", {})
    monkeypatch.setattr(kit, "caption_window", lambda: captions)
    monkeypatch.setattr(sweep, "SWEEP", {"changes": [], "notes": []})
    monkeypatch.setattr(sweep, "shot", lambda *_a, **_k: None)

    try:
        popover.resize(360, 140)
        popover.show()
        qapp.processEvents()

        _drive_steps(
            qapp,
            sweep.popover_rows(captions, popover, "caption popover", popover.show),
        )

        assert popover.panel.value() == "dark"
        assert popover.extra.isChecked() is False
        assert sweep.stored() == {"caption_panel": "dark", "extra_toggle": False}

        panel_changes = [
            c for c in sweep.SWEEP["changes"] if c["what"].startswith("panel:")
        ]
        assert [c["what"] for c in panel_changes] == [
            "panel: Light",
            "panel: Light back",
            "panel: Match the app",
            "panel: Match the app back",
        ]
        assert panel_changes[0]["stored"] == {"caption_panel": ["dark", "light"]}
        assert panel_changes[1]["stored"] == {"caption_panel": ["light", "dark"]}
        assert panel_changes[2]["stored"] == {"caption_panel": ["dark", "app"]}
        assert panel_changes[3]["stored"] == {"caption_panel": ["app", "dark"]}
        assert sweep.not_put_back(sweep.SWEEP["changes"]) == {}
    finally:
        popover.close()
        popover.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()
