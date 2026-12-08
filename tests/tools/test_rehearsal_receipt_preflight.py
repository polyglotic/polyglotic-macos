from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest


def _write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _run(
    root: Path,
    plan: dict[str, object],
    receipts: list[dict[str, object]],
    mode: str = "synthetic",
    observed_manifest: dict[str, object] | None = None,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    plan_path = root / "run-plan.json"
    manifest_path = root / "attempt-manifest.json"
    report_path = root / "report.json"
    _write(plan_path, plan)
    _write(manifest_path, observed_manifest or plan)
    command = [
        sys.executable,
        "-m",
        "tools.rehearsal_receipt_preflight",
        "--run-plan",
        str(plan_path),
        "--observed-manifest",
        str(manifest_path),
        "--attempt-root",
        str(root),
        "--report",
        str(report_path),
        "--evidence-mode",
        mode,
    ]
    for index, receipt in enumerate(receipts):
        path = root / f"receipt-{index}.json"
        _write(path, receipt)
        command.extend(("--receipt", str(path)))
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    return result, json.loads(report_path.read_text(encoding="utf-8"))


def _plan(artifacts: list[str] | None = None) -> dict[str, object]:
    return {
        "sha": "abc123",
        "label": "R1",
        "attempt": 2,
        "source": "runner-independent",
        "routes": [
            {"route": "windows", "artifacts": artifacts or ["results/windows.json"]}
        ],
    }


def _receipt(**changes: object) -> dict[str, object]:
    value: dict[str, object] = {
        "sha": "abc123",
        "label": "R1",
        "attempt": 2,
        "source": "runner-independent",
        "route": "windows",
        "status": "passed",
        "artifacts": ["results/windows.json"],
        "synthetic": True,
    }
    value.update(changes)
    return value


@pytest.mark.parametrize(
    ("plan_artifacts", "bad_artifacts", "code"),
    [
        (
            ["results/windows.json", "results/windows.json"],
            ["results/windows.json"],
            "duplicate_required_artifact",
        ),
        (None, None, "malformed_artifacts"),
        (None, ["results/windows.json", 7], "malformed_artifacts"),
        (
            None,
            ["results/windows.json", "results/../results/windows.json"],
            "duplicate_artifact",
        ),
        (None, ["results/missing.json"], "unexpected_artifact"),
    ],
)
def test_rehearsal_preflight_rejects_duplicate_and_malformed_artifacts(
    tmp_path: Path, plan_artifacts: list[str] | None, bad_artifacts: object, code: str
) -> None:
    artifact = tmp_path / "results/windows.json"
    artifact.parent.mkdir()
    artifact.write_text("later", encoding="utf-8")
    invalid = _receipt(artifacts=bad_artifacts)
    valid = _receipt()
    result, report = _run(tmp_path, _plan(plan_artifacts), [invalid, valid])
    assert result.returncode == 1
    assert code in {item["code"] for item in report["diagnoses"]}
    assert report["routes"]["windows"]["receipt"].endswith("receipt-1.json")
    assert report["routes"]["windows"]["artifacts"] == [str(artifact.resolve())]

    missing_root = tmp_path / "missing-on-disk"
    later = missing_root / "results/linux.json"
    later.parent.mkdir(parents=True)
    later.write_text("later", encoding="utf-8")
    missing_plan = _plan() | {
        "routes": [
            {"route": "windows", "artifacts": ["results/windows.json"]},
            {"route": "linux", "artifacts": ["results/linux.json"]},
        ]
    }
    missing_receipts = [
        _receipt(),
        _receipt(route="linux", artifacts=["results/linux.json"]),
    ]
    missing_result, missing_report = _run(missing_root, missing_plan, missing_receipts)
    assert missing_result.returncode == 1
    assert "missing_artifact" in {item["code"] for item in missing_report["diagnoses"]}
    assert missing_report["routes"]["linux"]["receipt"].endswith("receipt-1.json")
    assert later.is_file()


@pytest.mark.parametrize(
    ("plan", "receipt_changes", "code"),
    [
        (_plan() | {"routes": []}, None, "empty_route_inventory"),
        (
            _plan()
            | {
                "routes": [
                    {"route": "windows", "artifacts": ["results/windows.json"]},
                    {"route": "windows", "artifacts": ["results/other.json"]},
                ]
            },
            None,
            "duplicate_run_plan_route",
        ),
        (_plan(), {"synthetic": "true"}, "synthetic_marker_malformed"),
        (_plan(), {"synthetic": "__missing__"}, "synthetic_marker_malformed"),
    ],
)
def test_rehearsal_preflight_rejects_ambiguous_inventory_and_markers(
    tmp_path: Path,
    plan: dict[str, object],
    receipt_changes: dict[str, object] | None,
    code: str,
) -> None:
    (tmp_path / "results").mkdir()
    (tmp_path / "results/windows.json").write_text("real", encoding="utf-8")
    receipts = []
    if receipt_changes is not None:
        receipt = _receipt(**receipt_changes)
        if receipt["synthetic"] == "__missing__":
            del receipt["synthetic"]
        receipts.append(receipt)
    result, report = _run(tmp_path, plan, receipts, mode="real")
    assert result.returncode == 1
    assert report["ok"] is False
    assert code in {item["code"] for item in report["diagnoses"]}


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"source": "wrong-runner"}, "source_mismatch"),
        ({"sha": "wrong"}, "sha_mismatch"),
        ({"attempt": 1}, "attempt_mismatch"),
    ],
)
def test_expected_source_is_independent_of_all_observed_evidence(
    tmp_path: Path, change: dict[str, object], code: str
) -> None:
    (tmp_path / "results").mkdir()
    (tmp_path / "results/windows.json").write_text("synthetic", encoding="utf-8")
    observed_manifest = _plan() | change
    wrong = _receipt(**change)
    result, report = _run(
        tmp_path, _plan(), [wrong], observed_manifest=observed_manifest
    )
    assert result.returncode == 1
    assert code in {item["code"] for item in report["diagnoses"]}
    assert f"observed_manifest_{code}" in {item["code"] for item in report["diagnoses"]}

    matching = _receipt()
    synthetic_result, synthetic_report = _run(
        tmp_path, _plan(), [matching], "synthetic"
    )
    assert synthetic_result.returncode == 0
    assert synthetic_report["ok"] is True
    real_result, real_report = _run(tmp_path, _plan(), [matching], "real")
    assert real_result.returncode == 1
    assert "synthetic_evidence_forbidden" in {
        item["code"] for item in real_report["diagnoses"]
    }


@pytest.mark.parametrize(
    ("receipts", "code"),
    [
        ([_receipt(status="blocked")], "route_blocked"),
        ([_receipt(status="timed_out")], "route_timed_out"),
        ([], "missing_evidence"),
    ],
)
def test_non_passing_routes_have_distinct_diagnoses(
    tmp_path: Path, receipts: list[dict[str, object]], code: str
) -> None:
    (tmp_path / "results").mkdir()
    (tmp_path / "results/windows.json").write_text("synthetic", encoding="utf-8")
    result, report = _run(tmp_path, _plan(), receipts)
    assert result.returncode == 1
    assert code in {item["code"] for item in report["diagnoses"]}


@pytest.mark.parametrize("statuses", [("blocked", "passed"), ("passed", "blocked")])
def test_duplicate_valid_receipts_cannot_replace_a_blocked_route(
    tmp_path: Path, statuses: tuple[str, str]
) -> None:
    results = tmp_path / "results"
    results.mkdir()
    windows_artifact = results / "windows.json"
    linux_artifact = results / "linux.json"
    windows_artifact.write_text("windows", encoding="utf-8")
    linux_artifact.write_text("linux", encoding="utf-8")
    plan = _plan() | {
        "routes": [
            {"route": "windows", "artifacts": ["results/windows.json"]},
            {"route": "linux", "artifacts": ["results/linux.json"]},
        ]
    }
    receipts = [
        _receipt(status=statuses[0]),
        _receipt(status=statuses[1]),
        _receipt(route="linux", artifacts=["results/linux.json"]),
    ]

    result, report = _run(tmp_path, plan, receipts)

    assert result.returncode == 1
    duplicates = [
        item for item in report["diagnoses"] if item["code"] == "duplicate_receipt"
    ]
    assert len(duplicates) == 1
    assert duplicates[0]["receipts"] == sorted(
        [str(tmp_path / "receipt-0.json"), str(tmp_path / "receipt-1.json")]
    )
    assert "route_blocked" in {item["code"] for item in report["diagnoses"]}
    assert report["routes"]["windows"]["status"] == "blocked"
    assert report["routes"]["linux"]["receipt"].endswith("receipt-2.json")
    assert report["routes"]["linux"]["artifacts"] == [str(linux_artifact.resolve())]


IDENTITY = ("sha", "label", "attempt", "source")


def _run_manifest(
    root: Path,
    plan: dict[str, object],
    manifest: dict[str, object],
    receipts: list[dict[str, object]],
    mode: str,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    """Run preflight with the observed manifest written exactly as given."""
    plan_path = root / "run-plan.json"
    manifest_path = root / "observed.json"
    report_path = root / "report.json"
    _write(plan_path, plan)
    _write(manifest_path, manifest)
    command = [
        sys.executable,
        "-m",
        "tools.rehearsal_receipt_preflight",
        "--run-plan",
        str(plan_path),
        "--observed-manifest",
        str(manifest_path),
        "--attempt-root",
        str(root),
        "--report",
        str(report_path),
        "--evidence-mode",
        mode,
    ]
    for index, receipt in enumerate(receipts):
        path = root / f"receipt-{index}.json"
        _write(path, receipt)
        command.extend(("--receipt", str(path)))
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    return result, json.loads(report_path.read_text(encoding="utf-8"))


def _blank_fields(report: dict[str, Any]) -> list[object]:
    return [
        item.get("field")
        for item in report["diagnoses"]
        if item["code"] == "identity_blank"
    ]


def test_a_plan_with_null_identity_is_refused(tmp_path: Path) -> None:
    (tmp_path / "results").mkdir()
    (tmp_path / "results/windows.json").write_text("real", encoding="utf-8")
    plan = _plan() | dict.fromkeys(IDENTITY)
    receipt = _receipt(synthetic=False)
    for field in IDENTITY:
        del receipt[field]
    result, report = _run_manifest(tmp_path, plan, {}, [receipt], "real")
    assert result.returncode == 1 and report["ok"] is False
    assert sorted(str(field) for field in _blank_fields(report)) == sorted(IDENTITY)


@pytest.mark.parametrize("blank", ["", " "])
def test_a_plan_with_blank_or_space_identity_is_refused(
    tmp_path: Path, blank: str
) -> None:
    (tmp_path / "results").mkdir()
    (tmp_path / "results/windows.json").write_text("real", encoding="utf-8")
    identity = dict.fromkeys(IDENTITY, blank)
    plan = _plan() | identity
    receipt = _receipt(synthetic=False) | identity
    result, report = _run_manifest(tmp_path, plan, dict(identity), [receipt], "real")
    assert result.returncode == 1 and report["ok"] is False
    assert sorted(str(field) for field in _blank_fields(report)) == sorted(IDENTITY)


def test_a_non_utf8_plan_is_a_diagnosis_not_an_exception(tmp_path: Path) -> None:
    plan_path = tmp_path / "run-plan.json"
    plan_path.write_bytes(b"\xff\xfe{")
    manifest_path = tmp_path / "observed.json"
    _write(manifest_path, _plan())
    report_path = tmp_path / "report.json"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.rehearsal_receipt_preflight",
            "--run-plan",
            str(plan_path),
            "--observed-manifest",
            str(manifest_path),
            "--attempt-root",
            str(tmp_path),
            "--report",
            str(report_path),
            "--evidence-mode",
            "real",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert "Traceback" not in result.stderr
    assert result.returncode == 1
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["ok"] is False
    assert [item["code"] for item in report["diagnoses"]] == ["run_plan_unreadable"]


def test_a_complete_matching_identity_still_passes(tmp_path: Path) -> None:
    (tmp_path / "results").mkdir()
    (tmp_path / "results/windows.json").write_text("real", encoding="utf-8")
    result, report = _run_manifest(
        tmp_path, _plan(), _plan(), [_receipt(synthetic=False)], "real"
    )
    assert result.returncode == 0 and report["ok"] is True
    assert report["diagnoses"] == []
