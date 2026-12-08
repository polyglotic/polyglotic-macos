from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from tools.rehearsal_route_inventory import INVENTORY_PATH, load_inventory

FROZEN_SHA = "4d9e11a23ffbcad10167e6ab6a755bc0164e1b95"
LABEL = "release-rehearsal-1609"
ATTEMPT = 3
SOURCE = "independent-route-adapters"


def _write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _freeze(
    tmp_path: Path, inventory: Path = INVENTORY_PATH
) -> tuple[subprocess.CompletedProcess[str], Path]:
    output = tmp_path / "frozen-plan.json"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.rehearsal_freeze_plan",
            "--inventory",
            str(inventory),
            "--sha",
            FROZEN_SHA,
            "--label",
            LABEL,
            "--attempt",
            str(ATTEMPT),
            "--expected-evidence-source",
            SOURCE,
            "--output",
            str(output),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    return result, output


def test_freeze_uses_every_declared_route_even_when_no_receipts_exist(
    tmp_path: Path,
) -> None:
    result, output = _freeze(tmp_path)
    assert result.returncode == 0, result.stderr
    plan = json.loads(output.read_text(encoding="utf-8"))
    inventory = load_inventory()
    assert plan == {
        "sha": FROZEN_SHA,
        "label": LABEL,
        "attempt": ATTEMPT,
        "source": SOURCE,
        "routes": [
            {
                "route": route["route_id"],
                "owner": route["owner"],
                "blocker": route["blocker"],
                "artifacts": route["artifacts"],
            }
            for route in inventory["routes"]
        ],
    }
    artifacts = [item for route in plan["routes"] for item in route["artifacts"]]
    assert len(artifacts) == len(set(artifacts))

    malformed_inventory = tmp_path / "malformed-inventory.json"
    malformed_inventory.write_text("{}", encoding="utf-8")
    for option, invalid in (
        ("--sha", "short"),
        ("--label", " "),
        ("--attempt", "0"),
        ("--expected-evidence-source", " "),
    ):
        failed_output = tmp_path / f"invalid-{option[2:]}.json"
        command = [
            sys.executable,
            "-m",
            "tools.rehearsal_freeze_plan",
            "--inventory",
            str(INVENTORY_PATH),
            "--sha",
            FROZEN_SHA,
            "--label",
            LABEL,
            "--attempt",
            str(ATTEMPT),
            "--expected-evidence-source",
            SOURCE,
            "--output",
            str(failed_output),
        ]
        command[command.index(option) + 1] = invalid
        failed = subprocess.run(command, check=False, capture_output=True, text=True)
        assert failed.returncode != 0
        assert not failed_output.exists()
    malformed_result, malformed_output = _freeze(tmp_path / "bad", malformed_inventory)
    assert malformed_result.returncode != 0
    assert not malformed_output.exists()


def test_frozen_plan_keeps_blocked_and_missing_routes_when_collected(
    tmp_path: Path,
) -> None:
    frozen, plan_path = _freeze(tmp_path)
    assert frozen.returncode == 0, frozen.stderr
    plan: dict[str, Any] = json.loads(plan_path.read_text(encoding="utf-8"))
    declared = {route["route_id"] for route in load_inventory()["routes"]}
    planned = {route["route"] for route in plan["routes"]}
    assert planned == declared
    assert "windows-soak-private" in planned

    blocked_route, absent_route, prior_attempt_route = plan["routes"][:3]
    passing_route = plan["routes"][-1]
    for route in (blocked_route, prior_attempt_route, passing_route):
        for artifact in route["artifacts"]:
            path = tmp_path / artifact
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("synthetic", encoding="utf-8")

    def receipt(
        route: dict[str, Any], status: str, attempt: int = ATTEMPT
    ) -> dict[str, object]:
        return {
            "sha": FROZEN_SHA,
            "label": LABEL,
            "attempt": attempt,
            "source": SOURCE,
            "route": route["route"],
            "status": status,
            "artifacts": route["artifacts"],
            "synthetic": True,
        }

    manifest_path = tmp_path / "observed-manifest.json"
    _write(
        manifest_path, {key: plan[key] for key in ("sha", "label", "attempt", "source")}
    )
    receipt_values = [
        receipt(blocked_route, "blocked"),
        receipt(prior_attempt_route, "passed", attempt=ATTEMPT - 1),
        receipt(passing_route, "passed"),
    ]
    receipt_paths: list[Path] = []
    for index, value in enumerate(receipt_values):
        path = tmp_path / f"receipt-{index}.json"
        _write(path, value)
        receipt_paths.append(path)
    report_path = tmp_path / "report.json"
    command = [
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
        "synthetic",
    ]
    for receipt_path in receipt_paths:
        command.extend(("--receipt", str(receipt_path)))
    collected = subprocess.run(command, check=False, capture_output=True, text=True)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    diagnoses = {(item["code"], item.get("route")) for item in report["diagnoses"]}

    assert collected.returncode == 1
    assert report["routes"][blocked_route["route"]]["status"] == "blocked"
    assert absent_route["route"] not in report["routes"]
    assert prior_attempt_route["route"] not in report["routes"]
    assert report["routes"][passing_route["route"]]["status"] == "passed"
    assert ("route_blocked", blocked_route["route"]) in diagnoses
    assert ("attempt_mismatch", prior_attempt_route["route"]) in diagnoses
    assert ("missing_evidence", prior_attempt_route["route"]) in diagnoses
    assert ("missing_evidence", absent_route["route"]) in diagnoses
    assert {
        route for code, route in diagnoses if code == "missing_evidence"
    } == planned - {
        blocked_route["route"],
        passing_route["route"],
    }
