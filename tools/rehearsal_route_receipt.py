"""Write one rehearsal receipt from a plan and an independent observation."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from tools.rehearsal_route_inventory import INVENTORY_PATH, load_inventory

IDENTITY_FIELDS = ("sha", "label", "attempt", "source")
VALID_STATUSES = {"passed", "blocked", "timed_out"}


def _load_object(path: Path, description: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"{description} is unreadable: {error}") from error
    if not isinstance(value, dict):
        raise TypeError(f"{description} must be a JSON object")
    return value


def _selected_route(
    inventory: dict[str, Any], run_plan: dict[str, Any], route_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    inventory_routes = [
        route for route in inventory["routes"] if route["route_id"] == route_id
    ]
    plan_routes = [
        route
        for route in run_plan.get("routes", [])
        if isinstance(route, dict) and route.get("route") == route_id
    ]
    if len(inventory_routes) != 1 or len(plan_routes) != 1:
        raise ValueError(f"route {route_id!r} must occur once in inventory and plan")
    inventory_route, plan_route = inventory_routes[0], plan_routes[0]
    if plan_route.get("artifacts") != inventory_route["artifacts"]:
        raise ValueError(f"route {route_id!r} artifacts differ from frozen inventory")
    blocker = plan_route.get("blocker")
    if not isinstance(blocker, str) or not blocker.strip():
        raise ValueError(f"route {route_id!r} plan is missing blocker")
    return inventory_route, plan_route


def write_receipt(
    inventory_path: Path,
    run_plan_path: Path,
    observed_path: Path,
    route_id: str,
    receipt_path: Path,
    attempt_root: Path,
) -> None:
    """Validate both inputs and write observation data without filling it from plan."""
    inventory = load_inventory(inventory_path)
    run_plan = _load_object(run_plan_path, "run plan")
    observation = _load_object(observed_path, "observation")
    inventory_route, planned_route = _selected_route(inventory, run_plan, route_id)

    for field in IDENTITY_FIELDS:
        if field not in run_plan:
            raise ValueError(f"run plan is missing {field}")
        if field not in observation:
            raise ValueError(f"observation is missing {field}")
    if observation.get("route") != route_id:
        raise ValueError("observed route does not match selected route")
    status = observation.get("status")
    if status not in VALID_STATUSES:
        raise ValueError(f"invalid observed status: {status!r}")
    if observation.get("synthetic") is not True:
        raise ValueError("this offline adapter requires synthetic: true")
    artifacts = observation.get("artifacts")
    if not isinstance(artifacts, list) or not all(
        isinstance(artifact, str) for artifact in artifacts
    ):
        raise ValueError("observed artifacts must be a string list")
    if len(artifacts) != len(set(artifacts)):
        raise ValueError("observed artifacts contain duplicates")
    if artifacts != inventory_route["artifacts"]:
        raise ValueError("observed artifacts do not exactly belong to selected route")
    if status == "passed":
        missing = [
            artifact
            for artifact in artifacts
            if not (attempt_root / artifact).is_file()
        ]
        if missing:
            raise ValueError(f"passed observation is missing artifacts: {missing}")
    if receipt_path.exists():
        raise ValueError("receipt already exists")

    receipt = {
        field: observation[field] for field in (*IDENTITY_FIELDS, "route", "status")
    }
    receipt["artifacts"] = artifacts
    receipt["synthetic"] = True
    receipt["planned_blocker"] = planned_route["blocker"]
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, default=INVENTORY_PATH)
    parser.add_argument("--run-plan", type=Path, required=True)
    parser.add_argument("--observed", type=Path, required=True)
    parser.add_argument("--route", required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--attempt-root", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        write_receipt(
            args.inventory,
            args.run_plan,
            args.observed,
            args.route,
            args.receipt,
            args.attempt_root,
        )
    except (TypeError, ValueError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
