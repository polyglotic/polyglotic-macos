"""The staged release-light workflow is switched on by a repository variable,
never off by a constant, and runs the worker on the control's selection
(1952; 1850 M1)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

import yaml

WORKFLOW = Path(__file__).parents[2] / ".github/workflows/release-light.yml"
ACTIVE = "vars.RELEASE_LIGHT_ACTIVE == 'true'"


def jobs() -> dict[str, dict[str, Any]]:
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return cast(dict[str, dict[str, Any]], loaded["jobs"])


def test_no_light_gate_job_is_off_by_a_constant() -> None:
    for name, job in jobs().items():
        condition = str(job.get("if", ""))
        assert re.search(r"\bfalse\b", condition) is None, name
        assert ACTIVE in condition, name


def test_the_active_gate_runs_the_worker_on_its_selection() -> None:
    steps = jobs()["control"]["steps"]
    runs = [str(step.get("run", "")) for step in steps]
    control = [run for run in runs if "tools/release_light_control.py" in run]
    worker = [run for run in runs if "tools/release_light_selected_tests.py" in run]
    assert len(control) == 1 and len(worker) == 1
    written = re.search(r">\s*(\S+)", control[0])
    assert written is not None, "the control step must write its selection to a file"
    assert f"--selection {written.group(1)}" in worker[0]
    assert runs.index(control[0]) < runs.index(worker[0])
