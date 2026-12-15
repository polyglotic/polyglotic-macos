"""Per-machine UI lab baselines, budget scaling, unknown-machine reporting,
and per-machine timing records (DECISIONS #355 and #356, project 2977)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget
from tests import budget_judge
from tests.budget_judge import Sampled, within
from tests.fakes import BudgetClock
from tools.package import build
from tools.ui_lab import __main__ as cli
from tools.ui_lab import goldens, lab, machines, new_parts

from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ui_next import style
from tools import busy_pc, start_record, timing_record


def test_machines_toml_loads_both_reference_machines_and_validates_bounds(
    tmp_path: Path,
) -> None:
    ci_id, loaded = machines.load()
    assert ci_id == "gpubox"
    assert set(loaded) == {"hughs-pc", "gpubox"}
    assert loaded["hughs-pc"].timing_factor == 1.00
    assert loaded["gpubox"].timing_factor == 1.43
    assert loaded["hughs-pc"].goldens_path.name == "hughs-pc"
    assert loaded["gpubox"].goldens_path.name == "gpubox"
    assert loaded["hughs-pc"].design_baseline_path.is_file()

    bad = tmp_path / "machines.toml"
    bad.write_text(
        """
ci_machine = "slow"
[timing_factor_bounds]
unit = "multiplier"
min = 1.0
max = 2.0
[machines.slow]
role = "ci"
os = "Windows 10"
cpu = "CPU"
hosts = ["slow"]
fonts = "1 files, aaaaaaaaaaaaaaaa"
timing_factor = 2.5
timing_factor_reason = "too high"
goldens = "goldens/slow"
design_baseline = "goldens/slow/design_baseline.json"
timing_record = "slow"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="outside"):
        machines.load(bad)


def test_detection_matches_font_fingerprint_host_and_returns_none_for_unknown() -> None:
    by_fonts_pc = machines.detect(
        fonts="547 files, 31273397fba45bd5", host="UNRELATED-HOST"
    )
    assert by_fonts_pc is not None and by_fonts_pc.id == "hughs-pc"

    by_fonts_gpu = machines.detect(
        fonts="553 files, 559a6f35982ad02e", host="UNRELATED-HOST"
    )
    assert by_fonts_gpu is not None and by_fonts_gpu.id == "gpubox"

    by_host_gpu = machines.detect(
        fonts="999 files, 0000000000000000", host="desktop-it05t7v"
    )
    assert by_host_gpu is not None and by_host_gpu.id == "gpubox"

    assert (
        machines.detect(fonts="999 files, 0000000000000000", host="unknown-laptop")
        is None
    )


def test_machine_budget_scaling_and_per_part_override() -> None:
    pc = machines.by_id("hughs-pc")
    gpu = machines.by_id("gpubox")
    assert pc.budget_for(budgets.CLICK).ms == 30.0
    assert gpu.budget_for(budgets.CLICK).ms == pytest.approx(42.9)
    assert gpu.budget_for(budgets.START_FROM_SOURCE).ms == pytest.approx(572.0)
    assert gpu.budget_for(budgets.START_PACKED).ms == pytest.approx(1430.0)

    overridden = replace(gpu, part_overrides={"theme": 180.0})
    assert overridden.budget_for(budgets.THEME).ms == 180.0
    assert overridden.budget_for(budgets.CLICK).ms == pytest.approx(42.9)


def test_budget_judge_and_package_start_limit_apply_machine_factor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gpu = machines.by_id("gpubox")
    monkeypatch.delenv("RUNNER_ENVIRONMENT", raising=False)
    monkeypatch.setattr(budget_judge, "machine_for_budgets", lambda: gpu)
    monkeypatch.setattr(budget_judge, "JUDGED", [])
    monkeypatch.setattr(busy_pc, "busy_share", lambda seconds=0.2: 0.1)

    assert budget_judge.median_allowed(budgets.START_FROM_SOURCE) == pytest.approx(
        572.0
    )
    assert budget_judge.longest_allowed(budgets.CLICK) == pytest.approx(71.5)
    # 500 ms passes on gpubox (572 ms limit), while 600 ms still fails.
    within(budgets.START_FROM_SOURCE, lambda: Sampled((500.0,), busy=0.1))
    with pytest.raises(AssertionError, match="start_from_source over its 572 ms"):
        within(budgets.START_FROM_SOURCE, lambda: Sampled((600.0,), busy=0.1))

    monkeypatch.setattr(machines, "current", lambda: gpu)
    assert build.start_limit_ms(build.WINDOWS, {}) == pytest.approx(1430.0)
    assert build.start_limit_ms(
        build.WINDOWS, {"RUNNER_ENVIRONMENT": "github-hosted"}
    ) == pytest.approx(1000.0)


def test_github_hosted_macos_doubles_median_allowed_and_gpubox_test_stays_isolated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(budget_judge, "machine_for_budgets", lambda: None)

    monkeypatch.setattr(budget_judge.sys, "platform", "darwin")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    assert budget_judge.on_githubs_mac() is True
    assert budget_judge.median_allowed(budgets.START_FROM_SOURCE) == pytest.approx(
        800.0
    )
    assert budget_judge.longest_allowed(budgets.START_FROM_SOURCE) == pytest.approx(
        400.0
    )

    for platform, runner in (
        ("darwin", None),
        ("win32", "github-hosted"),
        ("linux", "github-hosted"),
    ):
        monkeypatch.setattr(budget_judge.sys, "platform", platform)
        if runner is None:
            monkeypatch.delenv("RUNNER_ENVIRONMENT", raising=False)
        else:
            monkeypatch.setenv("RUNNER_ENVIRONMENT", runner)
        assert budget_judge.on_githubs_mac() is False
        assert budget_judge.median_allowed(budgets.START_FROM_SOURCE) == pytest.approx(
            400.0
        )
        assert budget_judge.longest_allowed(budgets.START_FROM_SOURCE) == pytest.approx(
            400.0
        )

    monkeypatch.setattr(budget_judge.sys, "platform", "darwin")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    with monkeypatch.context() as inner:
        test_budget_judge_and_package_start_limit_apply_machine_factor(inner)


def test_per_machine_timing_and_start_records_stay_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("POLYGLOTIC_TIMING_RECORD", str(tmp_path / "timing"))
    monkeypatch.setenv("POLYGLOTIC_START_RECORD", str(tmp_path / "start"))

    kind = timing_record.kind(100, "normal", "en")
    assert timing_record.save(
        kind,
        {"ui_next.a: click": timing_record.Timing(20.0, 25.0)},
        "1111aaaa",
        machine="hughs-pc",
    )
    assert timing_record.save(
        kind,
        {"ui_next.a: click": timing_record.Timing(32.0, 40.0)},
        "2222bbbb",
        machine="gpubox",
    )
    pc_rec = timing_record.load(kind, machine="hughs-pc")
    gpu_rec = timing_record.load(kind, machine="gpubox")
    assert pc_rec is not None and pc_rec.commit == "1111aaaa"
    assert gpu_rec is not None and gpu_rec.commit == "2222bbbb"
    assert pc_rec.timings["ui_next.a: click"].median_ms == 20.0
    assert gpu_rec.timings["ui_next.a: click"].median_ms == 32.0
    assert timing_record.load(kind, machine="other") is None

    assert start_record.save({"learner": 100.0}, 280.0, "1111aaaa", machine="hughs-pc")
    assert start_record.save({"learner": 150.0}, 410.0, "2222bbbb", machine="gpubox")
    pc_start = start_record.load(machine="hughs-pc")
    gpu_start = start_record.load(machine="gpubox")
    assert pc_start is not None and pc_start.window_ms == 280.0
    assert gpu_start is not None and gpu_start.window_ms == 410.0


def _plain_label(lab_: lab.Lab) -> QWidget:
    shown = QLabel("Captions appear here")
    shown.setObjectName("lab_label")
    shown.setStyleSheet(
        f"background: #ffffff; color: #111111; padding: 8px; font-size: {style.px(13)}px;"
    )
    shown.setAlignment(Qt.AlignmentFlag.AlignCenter)
    shown.resize(240, 60)
    shown.show()
    return shown


def _broken_state(lab_: lab.Lab) -> QWidget:
    """A state that fails both a timing budget (120 ms click) and a code check."""
    lab_.time("click", lambda: lab.time.sleep(0.12), repeat=3, budget=budgets.CLICK)
    page = QWidget()
    page.setObjectName("lab_page")
    page.setMinimumSize(180, 80)
    page.setStyleSheet("background: #ffffff;")
    layout = QVBoxLayout(page)
    floating = QPushButton("Unshaped", page)
    floating.setObjectName("lab_page.unshaped")
    floating.setStyleSheet("background: transparent; border: none;")
    layout.addWidget(floating)
    page.show()
    return page


def test_unknown_machine_prints_identity_reports_and_never_gates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(machines, "detect", lambda *a, **k: None)
    monkeypatch.setattr(
        new_parts, "STATES", [lab.State("ui_next.broken", _broken_state, gated=True)]
    )
    monkeypatch.setattr(cli, "new_states", lambda: list(new_parts.STATES))
    monkeypatch.setattr(lab, "time", BudgetClock())
    monkeypatch.setattr(busy_pc, "busy_share", lambda seconds=0.2: 0.1)
    monkeypatch.setattr(busy_pc, "wait_for_calm", lambda *a, **k: 0.1)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    code = cli.main(["--gate", "--out", str(tmp_path / "out")])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert "UI lab machine: unknown" in captured.out
    assert "over budget - ui_next.broken: click" in captured.err
    assert "check failed - ui_next.broken: unshaped_button" in captured.err
    assert (
        "unknown machine: findings and timings reported above, not gated"
        in captured.err
    )


def test_pending_approval_machine_gates_checks_and_timings_not_pictures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pending_gpu = replace(
        machines.by_id("gpubox"),
        goldens_path=tmp_path / "gpubox-goldens",
        design_baseline_path=tmp_path / "gpubox-goldens" / "design_baseline.json",
        pictures_approved=False,
        design_approved=False,
    )
    monkeypatch.setattr(machines, "detect", lambda *a, **k: pending_gpu)
    monkeypatch.setattr(cli, "new_states", lambda: list(new_parts.STATES))
    monkeypatch.setattr(lab, "time", BudgetClock())
    monkeypatch.setattr(busy_pc, "busy_share", lambda seconds=0.2: 0.1)
    monkeypatch.setattr(busy_pc, "wait_for_calm", lambda *a, **k: 0.1)
    monkeypatch.setenv("POLYGLOTIC_TIMING_RECORD", str(tmp_path / "records"))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    # Clean state with missing golden: reported, not gated (exit 0).
    monkeypatch.setattr(
        new_parts, "STATES", [lab.State("ui_next.clean", _plain_label, gated=True)]
    )
    code = cli.main(["--gate", "--out", str(tmp_path / "ok")])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert "UI lab machine: gpubox" in captured.out
    assert "golden - ui_next.clean: no golden yet" in captured.err
    assert (
        "goldens pending batch approval on gpubox: reported, not gated" in captured.err
    )

    report = (tmp_path / "ok/summary.md").read_text(encoding="utf-8")
    assert "no golden yet" in report and "**fails**" not in report

    # Broken state (over budget + check failure): STILL gates (exit 1).
    monkeypatch.setattr(
        new_parts, "STATES", [lab.State("ui_next.broken", _broken_state, gated=True)]
    )
    code = cli.main(["--gate", "--out", str(tmp_path / "fail")])
    err = capsys.readouterr().err
    assert code == 1
    assert "1 over budget, 1 check failed, 0 goldens differ" in err


def test_non_ci_machine_reports_missing_golden_without_failing_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pc = replace(
        machines.by_id("hughs-pc"),
        goldens_path=tmp_path / "pc-goldens",
        design_baseline_path=tmp_path / "pc-goldens" / "design_baseline.json",
        pictures_approved=True,
        design_approved=True,
    )
    monkeypatch.setattr(machines, "detect", lambda *a, **k: pc)
    monkeypatch.setattr(cli, "design_gate", lambda *_a, **_k: [])
    monkeypatch.setattr(
        new_parts, "STATES", [lab.State("ui_next.missing", _plain_label, gated=True)]
    )
    monkeypatch.setattr(cli, "new_states", lambda: list(new_parts.STATES))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    # Missing picture on non-CI machine is reported, not gated.
    code = cli.main(["--gate", "--checks-only", "--out", str(tmp_path / "missing")])
    err = capsys.readouterr().err
    assert code == 0, err
    assert "golden - ui_next.missing: no golden yet" in err
    report = (tmp_path / "missing/summary.md").read_text(encoding="utf-8")
    assert "no golden yet" in report and "**fails**" not in report
    assert not (pc.goldens_path / goldens.MADE_WITH).exists()
