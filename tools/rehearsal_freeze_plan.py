"""Freeze the declared rehearsal inventory into an independent attempt plan."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from tools.rehearsal_route_inventory import load_inventory

_FROZEN_SHA = re.compile(r"[0-9a-f]{40}")


def freeze_plan(
    inventory_path: Path,
    sha: str,
    label: str,
    attempt: int,
    source: str,
) -> dict[str, object]:
    """Return a preflight plan derived solely from the validated inventory."""
    if _FROZEN_SHA.fullmatch(sha) is None:
        raise ValueError("sha must be a full lowercase 40-character Git SHA")
    if not label.strip():
        raise ValueError("label must not be blank")
    if attempt < 1:
        raise ValueError("attempt must be a positive integer")
    if not source.strip():
        raise ValueError("source must not be blank")

    inventory = load_inventory(inventory_path)
    return {
        "sha": sha,
        "label": label,
        "attempt": attempt,
        "source": source,
        "routes": [
            {
                "route": route["route_id"],
                "owner": route["owner"],
                "blocker": route.get("blocker", ""),
                "artifacts": list(route["artifacts"]),
            }
            for route in inventory["routes"]
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--attempt", type=int, required=True)
    parser.add_argument("--expected-evidence-source", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        plan = freeze_plan(
            args.inventory,
            args.sha,
            args.label,
            args.attempt,
            args.expected_evidence_source,
        )
    except (OSError, json.JSONDecodeError, ValueError) as error:
        print(f"cannot freeze rehearsal plan: {error}", file=sys.stderr)
        return 2

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(plan, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
