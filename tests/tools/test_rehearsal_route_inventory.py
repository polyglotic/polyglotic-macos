from __future__ import annotations

from copy import deepcopy

import pytest
from tools.rehearsal_route_inventory import (
    load_inventory,
    planned_evidence,
    validate_inventory,
)


def test_inventory_requires_each_independent_rehearsal_route_and_artifact() -> None:
    actual = load_inventory()
    assert planned_evidence(actual)

    removed_soak = deepcopy(actual)
    removed_soak["routes"] = [
        r for r in removed_soak["routes"] if "soak" not in r["requirements"]
    ]
    with pytest.raises(ValueError, match="soak"):
        validate_inventory(removed_soak)

    collapsed_mac = deepcopy(actual)
    native = next(
        r
        for r in collapsed_mac["routes"]
        if "macos_native_private" in r["requirements"]
    )
    hosted = next(
        r for r in collapsed_mac["routes"] if "macos_hosted_checks" in r["requirements"]
    )
    hosted["requirements"].append("macos_native_private")
    collapsed_mac["routes"].remove(native)
    with pytest.raises(ValueError, match="hosted and native Mac"):
        validate_inventory(collapsed_mac)

    duplicate_route = deepcopy(actual)
    duplicate_route["routes"][1]["route_id"] = duplicate_route["routes"][0]["route_id"]
    with pytest.raises(ValueError, match="duplicate route_id"):
        validate_inventory(duplicate_route)

    duplicate_artifact = deepcopy(actual)
    duplicate_artifact["routes"][1]["artifacts"] = duplicate_artifact["routes"][0][
        "artifacts"
    ]
    with pytest.raises(ValueError, match="duplicate artifact"):
        validate_inventory(duplicate_artifact)

    for field in ("owner", "runner_class"):
        blank = deepcopy(actual)
        blank["routes"][0][field] = "  "
        with pytest.raises(ValueError, match=f"blank {field}"):
            validate_inventory(blank)

    blank_blocker = deepcopy(actual)
    blank_blocker["routes"][0]["blocker"] = ""
    with pytest.raises(ValueError, match="without a blocker"):
        validate_inventory(blank_blocker)

    for requirement in ("windows_full", "ui_lab", "timings"):
        hosted_windows = deepcopy(actual)
        route = next(
            r for r in hosted_windows["routes"] if requirement in r["requirements"]
        )
        route["runner_class"] = "GitHub-hosted Windows"
        with pytest.raises(ValueError, match="private runner class"):
            validate_inventory(hosted_windows)

    nonexistent_job = deepcopy(actual)
    nonexistent_job["routes"][0]["workflow_declaration"]["job"] = (
        "looks-valid-but-absent"
    )
    with pytest.raises(ValueError, match="job does not exist"):
        validate_inventory(nonexistent_job)

    mismatched_runner = deepcopy(actual)
    mismatched_runner["routes"][0]["workflow_declaration"]["runs_on"] = [
        "ubuntu-latest"
    ]
    with pytest.raises(ValueError, match="runs-on mismatch"):
        validate_inventory(mismatched_runner)


def test_inventory_does_not_claim_receipt_or_runner_identity_proof() -> None:
    inventory = load_inventory()
    assert all(
        "sha" not in route and "attempt" not in route for route in inventory["routes"]
    )
    assert all(not route["verified_route"] for route in inventory["routes"])
