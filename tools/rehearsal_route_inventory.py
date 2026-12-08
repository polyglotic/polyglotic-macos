"""Validate the rehearsal route plan without treating it as run evidence."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

INVENTORY_PATH = Path(__file__).with_name("rehearsal_route_inventory.json")
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]

REQUIRED_REQUIREMENTS = {
    "hosted_linux_static",
    "secrets",
    "packaging",
    "windows_full",
    "windows_installed_native_device_restart",
    "ui_lab",
    "timings",
    "soak",
    "macos_hosted_checks",
    "macos_hosted_package",
    "macos_native_private",
    "parity",
    "product_validation",
    "separate_identity_installed",
}
PRIVATE_WINDOWS_REQUIREMENTS = {"windows_full", "ui_lab", "timings"}
IDENTITY_RESTRICTIONS = {
    "separate_identity_and_data",
    "authorized_private_runner",
    "no_live_publication",
}


def load_inventory(path: Path = INVENTORY_PATH) -> dict[str, Any]:
    inventory = json.loads(path.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    return inventory


def _normalise_runner(value: object) -> object:
    return sorted(value) if isinstance(value, list) else value


def _validate_declaration(route: dict[str, Any], route_id: str) -> None:
    declaration = route.get("workflow_declaration")
    if declaration is None:
        return
    relative = PurePosixPath(str(declaration.get("file", "")))
    job_name = str(declaration.get("job", "")).strip()
    if relative.is_absolute() or ".." in relative.parts or not job_name:
        raise ValueError(f"{route_id} has invalid declared-workflow proof")
    path = REPOSITORY_ROOT / relative
    if not path.is_file():
        raise ValueError(f"{route_id} declared-workflow proof file does not exist")
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    job = workflow.get("jobs", {}).get(job_name)
    if not isinstance(job, dict):
        raise ValueError(  # noqa: TRY004
            f"{route_id} declared-workflow proof job does not exist"
        )
    expected = declaration.get("runs_on")
    if _normalise_runner(job.get("runs-on")) != _normalise_runner(expected):
        raise ValueError(f"{route_id} declared-workflow proof runs-on mismatch")


def validate_inventory(inventory: dict[str, Any]) -> None:
    if inventory.get("schema_version") != 1:
        raise ValueError("unsupported inventory schema_version")
    restrictions = inventory.get("identity_restrictions", {})
    for name in IDENTITY_RESTRICTIONS:
        if not str(restrictions.get(name, "")).strip():
            raise ValueError(f"blank identity restriction: {name}")
    routes = inventory.get("routes")
    if not isinstance(routes, list) or not routes:
        raise ValueError("routes must be a non-empty list")
    route_ids: set[str] = set()
    artifacts: set[str] = set()
    covered: dict[str, str] = {}
    for route in routes:
        route_id = str(route.get("route_id", "")).strip()
        if not route_id or route_id in route_ids:
            raise ValueError(f"blank or duplicate route_id: {route_id!r}")
        route_ids.add(route_id)
        for field in ("owner", "runner_class"):
            if not str(route.get(field, "")).strip():
                raise ValueError(f"{route_id} has blank {field}")
        requirements = route.get("requirements", [])
        if PRIVATE_WINDOWS_REQUIREMENTS.intersection(requirements):
            if "private" not in route["runner_class"].lower():
                raise ValueError(f"{route_id} must use a private runner class")
            if not str(route.get("blocker", "")).strip():
                raise ValueError(
                    f"{route_id} private runner availability needs a blocker"
                )
        if (
            not route.get("verified_route")
            and not str(route.get("blocker", "")).strip()
        ):
            raise ValueError(f"{route_id} is unverified without a blocker")
        outputs = route.get("artifacts")
        if not isinstance(outputs, list) or not outputs:
            raise ValueError(f"{route_id} has no artifacts")
        if (
            len(outputs) > 1
            and not str(route.get("shared_output_rationale", "")).strip()
        ):
            raise ValueError(f"{route_id} has shared outputs without a rationale")
        for output in outputs:
            path = PurePosixPath(str(output))
            if path.is_absolute() or ".." in path.parts or str(path) in artifacts:
                raise ValueError(f"invalid or duplicate artifact: {output}")
            artifacts.add(str(path))
        for requirement in requirements:
            if requirement in covered:
                raise ValueError(f"requirement {requirement} has multiple routes")
            covered[requirement] = route_id
        _validate_declaration(route, route_id)
    missing = REQUIRED_REQUIREMENTS - covered.keys()
    if missing:
        raise ValueError(f"missing rehearsal requirements: {sorted(missing)}")
    if covered["timings"] == covered["soak"]:
        raise ValueError("timings and soak require separate routes")
    if covered["macos_hosted_checks"] == covered["macos_native_private"]:
        raise ValueError("hosted and native Mac evidence require separate routes")


def planned_evidence(inventory: dict[str, Any]) -> list[tuple[str, str]]:
    """Return planned route/artifact pairs; a future adapter adds receipt data."""
    validate_inventory(inventory)
    return [(r["route_id"], a) for r in inventory["routes"] for a in r["artifacts"]]
