"""Verify a release-light source and emit its exact affected-test receipt."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
SOURCE = TOOLS / "release_light_source.py"
SELECTOR = TOOLS / "release_light_affected_tests.py"


class ControlError(RuntimeError):
    """The independently checked source or selection was not usable."""


def _run(command: list[str]) -> str:
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    if result.returncode:
        raise ControlError(result.stderr.strip() or "control child failed")
    return result.stdout


def _source(event_name: str, event_path: str) -> tuple[str, str, str]:
    output = _run([sys.executable, "-I", str(SOURCE), event_name, event_path])
    values: dict[str, str] = {}
    for line in output.splitlines():
        key, separator, value = line.partition("=")
        if not separator or key in values:
            raise ControlError("checkout verifier emitted an invalid source receipt")
        values[key] = value
    if set(values) != {"head", "base", "source_head"}:
        raise ControlError("checkout verifier emitted incomplete source evidence")
    return values["head"], values["base"], values["source_head"]


def control(event_name: str, event_path: str) -> dict[str, object]:
    head, base, source_head = _source(event_name, event_path)
    selected_text = _run(
        [sys.executable, "-I", str(SELECTOR), "--base", base, "--head", source_head]
    )
    try:
        selected = json.loads(selected_text)
    except json.JSONDecodeError as error:
        raise ControlError("affected-test selector emitted invalid JSON") from error
    if not isinstance(selected, dict) or selected.get("head_sha") != source_head:
        raise ControlError("affected-test selection does not describe the checked head")
    if set(selected) != {"head_sha", "route_type", "tests"}:
        raise ControlError("affected-test selector emitted an unexpected receipt")
    route, tests = selected["route_type"], selected["tests"]
    if (
        not isinstance(route, str)
        or not isinstance(tests, list)
        or not all(isinstance(test, str) for test in tests)
    ):
        raise ControlError("affected-test selector emitted invalid route data")
    return {
        "comparison_base": base,
        "observed_head": head,
        "source_head": source_head,
        "route": route,
        "tests": tests,
    }


def main(arguments: list[str]) -> int:
    if len(arguments) != 2:
        print(
            "usage: release_light_control.py EVENT_NAME EVENT_PAYLOAD", file=sys.stderr
        )
        return 2
    try:
        receipt = control(arguments[0], arguments[1])
    except (OSError, ControlError) as error:
        print(f"release-light control: {error}", file=sys.stderr)
        return 1
    print(json.dumps(receipt, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
