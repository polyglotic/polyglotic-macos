from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from tools.rehearsal_route_inventory import INVENTORY_PATH, load_inventory


def _write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _plan(routes: list[dict[str, object]]) -> dict[str, object]:
    return {
        "sha": "expected-sha",
        "label": "0.2.0-rehearsal",
        "attempt": 4,
        "source": "expected-runner",
        "routes": routes,
    }


def _observe(route: str, artifacts: list[str], **changes: object) -> dict[str, object]:
    value: dict[str, object] = {
        "sha": "expected-sha",
        "label": "0.2.0-rehearsal",
        "attempt": 4,
        "source": "expected-runner",
        "route": route,
        "status": "passed",
        "artifacts": artifacts,
        "synthetic": True,
    }
    value.update(changes)
    return value


def _writer(
    root: Path, plan: Path, route: str, observation: dict[str, object], suffix: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
    observed, receipt = (
        root / f"observed-{suffix}.json",
        root / f"receipt-{suffix}.json",
    )
    _write(observed, observation)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.rehearsal_route_receipt",
            "--inventory",
            str(INVENTORY_PATH),
            "--run-plan",
            str(plan),
            "--observed",
            str(observed),
            "--route",
            route,
            "--receipt",
            str(receipt),
            "--attempt-root",
            str(root),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    return result, receipt


def _preflight(
    root: Path, plan: Path, receipts: list[Path]
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    manifest, report = root / "observed-manifest.json", root / "report.json"
    _write(manifest, json.loads(plan.read_text(encoding="utf-8")))
    command = [
        sys.executable,
        "-m",
        "tools.rehearsal_receipt_preflight",
        "--run-plan",
        str(plan),
        "--observed-manifest",
        str(manifest),
        "--attempt-root",
        str(root),
        "--report",
        str(report),
        "--evidence-mode",
        "synthetic",
    ]
    for receipt in receipts:
        command.extend(("--receipt", str(receipt)))
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    return result, json.loads(report.read_text(encoding="utf-8"))


def test_route_receipt_preserves_observed_identity_and_outcome(tmp_path: Path) -> None:
    selected = load_inventory()["routes"][:2]
    routes = [
        {"route": r["route_id"], "artifacts": r["artifacts"], "blocker": r["blocker"]}
        for r in selected
    ]
    plan = tmp_path / "plan.json"
    _write(plan, _plan(routes))
    receipts: list[Path] = []
    for index, route in enumerate(selected):
        for artifact in route["artifacts"]:
            _write(tmp_path / artifact, {"diagnostic": index})
        result, receipt = _writer(
            tmp_path,
            plan,
            route["route_id"],
            _observe(route["route_id"], route["artifacts"]),
            str(index),
        )
        assert result.returncode == 0, result.stderr
        receipts.append(receipt)
    result, report = _preflight(tmp_path, plan, receipts)
    assert result.returncode == 0 and report["ok"] is True

    route = selected[0]
    for suffix, changes, code in (
        ("stale", {"attempt": 3}, "attempt_mismatch"),
        ("source", {"source": "observed-elsewhere"}, "source_mismatch"),
        ("sha", {"sha": "observed-other-sha"}, "sha_mismatch"),
    ):
        write_result, receipt = _writer(
            tmp_path,
            plan,
            route["route_id"],
            _observe(route["route_id"], route["artifacts"], **changes),
            suffix,
        )
        assert write_result.returncode == 0
        written = json.loads(receipt.read_text(encoding="utf-8"))
        assert all(written[field] == value for field, value in changes.items())
        preflight_result, bad_report = _preflight(
            tmp_path, plan, [receipt, receipts[1]]
        )
        assert preflight_result.returncode == 1 and bad_report["ok"] is False
        assert code in {item["code"] for item in bad_report["diagnoses"]}
        assert bad_report["routes"][selected[1]["route_id"]]["status"] == "passed"


def test_blocked_and_failed_routes_leave_independent_evidence(tmp_path: Path) -> None:
    selected = load_inventory()["routes"][2:5]
    frozen_reason = "Frozen plan says this route remains independently blocked."
    routes = [
        {
            "route": r["route_id"],
            "artifacts": r["artifacts"],
            "blocker": frozen_reason if i == 0 else r["blocker"],
        }
        for i, r in enumerate(selected)
    ]
    plan = tmp_path / "plan.json"
    _write(plan, _plan(routes))
    receipts: list[Path] = []
    for index, (route, status) in enumerate(
        zip(selected, ("blocked", "timed_out", "passed"), strict=True)
    ):
        for artifact in route["artifacts"]:
            _write(tmp_path / artifact, {"status": status})
        result, receipt = _writer(
            tmp_path,
            plan,
            route["route_id"],
            _observe(route["route_id"], route["artifacts"], status=status),
            str(index),
        )
        assert result.returncode == 0, result.stderr
        written = json.loads(receipt.read_text(encoding="utf-8"))
        assert written["planned_blocker"] == routes[index]["blocker"]
        assert written["status"] == status
        receipts.append(receipt)
    result, report = _preflight(tmp_path, plan, receipts)
    assert result.returncode == 1
    assert report["routes"][selected[2]["route_id"]]["status"] == "passed"
    assert {item["code"] for item in report["diagnoses"]} >= {
        "route_blocked",
        "route_timed_out",
    }

    duplicate_result, duplicate = _writer(
        tmp_path,
        plan,
        selected[0]["route_id"],
        _observe(selected[0]["route_id"], selected[0]["artifacts"]),
        "duplicate",
    )
    assert duplicate_result.returncode == 0
    duplicate_preflight, duplicate_report = _preflight(
        tmp_path, plan, [*receipts, duplicate]
    )
    assert duplicate_preflight.returncode == 1 and duplicate_report["ok"] is False
    assert "duplicate_receipt" in {
        item["code"] for item in duplicate_report["diagnoses"]
    }

    passing = selected[2]
    (tmp_path / passing["artifacts"][0]).unlink()
    invalid_cases = (
        _observe(passing["route_id"], passing["artifacts"], status="successful"),
        _observe(passing["route_id"], passing["artifacts"]),
        _observe(
            passing["route_id"], [passing["artifacts"][0], passing["artifacts"][0]]
        ),
    )
    for index, observation in enumerate(invalid_cases):
        invalid_result, invalid_receipt = _writer(
            tmp_path, plan, passing["route_id"], observation, f"invalid-{index}"
        )
        assert invalid_result.returncode == 2
        assert not invalid_receipt.exists()
