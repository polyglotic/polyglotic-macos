"""Validate release-rehearsal receipts without trusting observed metadata."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

IDENTITY = ("sha", "label", "attempt", "source")


def _diagnosis(code: str, receipt: Path | None, **details: object) -> dict[str, object]:
    result: dict[str, object] = {"code": code}
    if receipt is not None:
        result["receipt"] = str(receipt)
    result.update(details)
    return result


def _load_object(
    path: Path, kind: str
) -> tuple[dict[str, Any] | None, dict[str, object] | None]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return None, _diagnosis(f"{kind}_unreadable", path, detail=str(error))
    if not isinstance(value, dict):
        return None, _diagnosis(f"{kind}_malformed", path, expected="object")
    return value, None


def _inside(root: Path, relative: str) -> Path | None:
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def preflight(
    run_plan_path: Path,
    observed_manifest_path: Path,
    attempt_root: Path,
    receipt_paths: list[Path],
    evidence_mode: str,
) -> dict[str, object]:
    """Return a stable JSON report; malformed external data never escapes as an exception."""
    root = attempt_root.resolve()
    plan, plan_error = _load_object(run_plan_path, "run_plan")
    if plan_error:
        return {"ok": False, "diagnoses": [plan_error], "routes": {}}
    assert plan is not None
    diagnoses: list[dict[str, object]] = []
    observed_manifest, manifest_error = _load_object(
        observed_manifest_path, "observed_manifest"
    )
    if manifest_error:
        diagnoses.append(manifest_error)
        observed_manifest = {}
    assert observed_manifest is not None
    routes_value = plan.get("routes")
    if not all(key in plan for key in IDENTITY) or not isinstance(routes_value, list):
        return {
            "ok": False,
            "diagnoses": [_diagnosis("run_plan_malformed", run_plan_path)],
            "routes": {},
        }

    expected: dict[str, list[str]] = {}
    all_expected: set[Path] = set()
    for route in routes_value:
        if not isinstance(route, dict) or not isinstance(route.get("route"), str):
            diagnoses.append(_diagnosis("run_plan_route_malformed", run_plan_path))
            continue
        route_name = route["route"]
        if route_name in expected:
            diagnoses.append(
                _diagnosis("duplicate_run_plan_route", run_plan_path, route=route_name)
            )
            continue
        artifacts = route.get("artifacts")
        if not isinstance(artifacts, list) or not all(
            isinstance(item, str) for item in artifacts
        ):
            diagnoses.append(
                _diagnosis(
                    "run_plan_artifacts_malformed", run_plan_path, route=route_name
                )
            )
            continue
        canonical: list[Path] = []
        for item in artifacts:
            resolved = _inside(root, item)
            if resolved is None:
                diagnoses.append(
                    _diagnosis(
                        "artifact_outside_attempt_root", run_plan_path, artifact=item
                    )
                )
            elif resolved in canonical or resolved in all_expected:
                diagnoses.append(
                    _diagnosis(
                        "duplicate_required_artifact", run_plan_path, artifact=item
                    )
                )
            else:
                canonical.append(resolved)
                all_expected.add(resolved)
        expected[route_name] = artifacts

    if not expected:
        diagnoses.append(_diagnosis("empty_route_inventory", run_plan_path))

    for field in IDENTITY:
        value = plan[field]
        if value is None or (isinstance(value, str) and not value.strip()):
            # A blank expectation would match a blank observation and pass.
            diagnoses.append(
                _diagnosis("identity_blank", run_plan_path, field=field, observed=value)
            )

    for field in IDENTITY:
        observed = observed_manifest.get(field)
        if observed != plan[field]:
            diagnoses.append(
                _diagnosis(
                    f"observed_manifest_{field}_mismatch",
                    observed_manifest_path,
                    expected=plan[field],
                    observed=observed,
                )
            )

    retained: dict[str, dict[str, object]] = {}
    for supplied_path in receipt_paths:
        receipt_path = (
            supplied_path if supplied_path.is_absolute() else root / supplied_path
        )
        receipt, error = _load_object(receipt_path, "receipt")
        if error:
            diagnoses.append(error)
            continue
        assert receipt is not None
        route = receipt.get("route")
        if not isinstance(route, str) or route not in expected:
            diagnoses.append(_diagnosis("unexpected_route", receipt_path, route=route))
            continue
        malformed = False
        artifacts = receipt.get("artifacts")
        if not isinstance(artifacts, list) or not all(
            isinstance(item, str) for item in artifacts
        ):
            diagnoses.append(
                _diagnosis(
                    "malformed_artifacts",
                    receipt_path,
                    route=route,
                    expected="string_list",
                )
            )
            malformed = True
            artifacts = []
        canonical_artifacts: list[Path] = []
        for item in artifacts:
            resolved = _inside(root, item)
            if resolved is None:
                diagnoses.append(
                    _diagnosis(
                        "artifact_outside_attempt_root",
                        receipt_path,
                        route=route,
                        artifact=item,
                    )
                )
                malformed = True
            elif resolved in canonical_artifacts:
                diagnoses.append(
                    _diagnosis(
                        "duplicate_artifact", receipt_path, route=route, artifact=item
                    )
                )
                malformed = True
            else:
                canonical_artifacts.append(resolved)
        expected_paths = {_inside(root, item) for item in expected[route]}
        for artifact_path in canonical_artifacts:
            if artifact_path not in expected_paths:
                diagnoses.append(
                    _diagnosis(
                        "unexpected_artifact",
                        receipt_path,
                        route=route,
                        artifact=str(artifact_path),
                    )
                )
                malformed = True
        for path in expected_paths:
            if path is not None and (
                path not in canonical_artifacts or not path.is_file()
            ):
                diagnoses.append(
                    _diagnosis(
                        "missing_artifact",
                        receipt_path,
                        route=route,
                        artifact=str(path),
                    )
                )
                malformed = True
        for field in IDENTITY:
            if receipt.get(field) != plan[field]:
                diagnoses.append(
                    _diagnosis(
                        f"{field}_mismatch",
                        receipt_path,
                        route=route,
                        expected=plan[field],
                        observed=receipt.get(field),
                    )
                )
                malformed = True
        synthetic_value = receipt.get("synthetic")
        if not isinstance(synthetic_value, bool):
            diagnoses.append(
                _diagnosis(
                    "synthetic_marker_malformed",
                    receipt_path,
                    route=route,
                    observed=synthetic_value,
                )
            )
            malformed = True
        synthetic = synthetic_value is True
        if synthetic and evidence_mode == "real":
            diagnoses.append(
                _diagnosis("synthetic_evidence_forbidden", receipt_path, route=route)
            )
            malformed = True
        status = receipt.get("status")
        if status not in ("passed", "blocked", "timed_out"):
            diagnoses.append(
                _diagnosis(
                    "status_malformed", receipt_path, route=route, observed=status
                )
            )
            malformed = True
        if not malformed:
            candidate: dict[str, object] = {
                "status": status,
                "receipt": str(receipt_path),
                "artifacts": [str(path) for path in canonical_artifacts],
                "synthetic": synthetic,
            }
            previous = retained.get(route)
            if previous is not None:
                # A declared attempt has one authoritative receipt per route. When
                # that authority is ambiguous, retain the least-successful evidence
                # so input order can never hide a blocker. Equal statuses retain the
                # later receipt, preserving the established malformed-early recovery.
                diagnoses.append(
                    _diagnosis(
                        "duplicate_receipt",
                        None,
                        route=route,
                        receipts=sorted(
                            [str(previous["receipt"]), str(candidate["receipt"])]
                        ),
                    )
                )
                status_priority = {"blocked": 0, "timed_out": 1, "passed": 2}
                retained[route] = (
                    previous
                    if status_priority[str(previous["status"])]
                    < status_priority[str(candidate["status"])]
                    else candidate
                )
            else:
                retained[route] = candidate

    for route in expected:
        if route not in retained:
            diagnoses.append(_diagnosis("missing_evidence", None, route=route))
        elif retained[route]["status"] == "blocked":
            diagnoses.append(
                _diagnosis(
                    "route_blocked", Path(str(retained[route]["receipt"])), route=route
                )
            )
        elif retained[route]["status"] == "timed_out":
            diagnoses.append(
                _diagnosis(
                    "route_timed_out",
                    Path(str(retained[route]["receipt"])),
                    route=route,
                )
            )
    return {"ok": not diagnoses, "diagnoses": diagnoses, "routes": retained}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-plan", type=Path, required=True)
    parser.add_argument("--observed-manifest", type=Path, required=True)
    parser.add_argument("--attempt-root", type=Path, required=True)
    parser.add_argument("--receipt", action="append", type=Path, default=[])
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--evidence-mode", choices=("real", "synthetic"), required=True)
    args = parser.parse_args(argv)
    report = preflight(
        args.run_plan,
        args.observed_manifest,
        args.attempt_root,
        args.receipt,
        args.evidence_mode,
    )
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
