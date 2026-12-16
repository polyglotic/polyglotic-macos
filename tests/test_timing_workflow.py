"""Linux performance budgets have their own schedule and release gates."""

import io
import json
import runpy
from functools import partial
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from tests.test_workflows import runs, workflow


def test_ci_only_measures_release_candidates_and_manual_runs() -> None:
    measures = partial(runs, "ci.yml", "linux", step="Timing tests")

    assert not measures("push")
    assert not measures("pull_request", base_ref="main")
    assert measures("pull_request", "train", base_ref="main")
    assert measures("pull_request", base_ref="release/0.2")
    assert not measures("push", ref="refs/heads/release/0.2")
    assert measures("push", ref="refs/tags/v0.2.1")
    assert measures("workflow_dispatch")


def test_timing_alone_runs_the_judged_lane_after_qt_setup() -> None:
    timing = workflow("timing.yml")
    assert set(timing[True]) == {"schedule", "workflow_dispatch"}
    assert timing[True]["schedule"] == [{"cron": "17 2 * * *"}]
    assert timing["name"] != workflow("ci.yml")["name"]
    assert "github.workflow" in timing["concurrency"]["group"]
    job = timing["jobs"]["timing"]
    assert job["runs-on"] == ["sola-linux-lg"]
    assert (
        job["needs"] == "gate"
        and job["if"] == "${{ needs.gate.outputs.run == 'true' }}"
    )
    assert not job.get("continue-on-error")
    steps = job["steps"]
    measure, upload = steps[-2:]
    assert "tools.linux_ci timing --quiet" in measure["run"]
    assert not measure.get("continue-on-error")
    assert "tools.linux_ci functional" not in str(steps)
    assert "tools.linux_qt_smoke" in str(steps[:-2])
    assert "tools.i18n build" in str(steps[:-2])
    assert upload["with"]["path"] == measure["env"]["CI_TIMING_REPORTS"]
    assert "!cancelled()" in upload["if"]


@pytest.mark.parametrize(
    ("event", "attempt", "last", "expected"),
    [
        ("schedule", "1", None, True),
        ("schedule", "1", "failure", True),
        ("schedule", "1", "cancelled", True),
        ("schedule", "1", "success", False),
        ("schedule", "2", "success", True),
        ("workflow_dispatch", "1", "success", True),
    ],
)
def test_only_previous_success_skips_a_scheduled_measurement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    event: str,
    attempt: str,
    last: str | None,
    expected: bool,
) -> None:
    gate = workflow("timing.yml")["jobs"]["gate"]
    (step,) = gate["steps"]
    assert gate["outputs"]["run"] == "${{ steps." + step["id"] + ".outputs.run }}"
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", attempt)
    monkeypatch.setenv("GITHUB_REPOSITORY", "org/repo")
    monkeypatch.setenv("GITHUB_API_URL", "https://api.github.com")
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("GITHUB_TOKEN", "test")
    rows = [{"conclusion": last}] if last else []
    response = io.StringIO(json.dumps({"workflow_runs": rows}))
    script = tmp_path / "gate.py"
    script.write_text(step["run"], encoding="utf-8")
    with patch("urllib.request.urlopen", return_value=response) as api:
        runpy.run_path(str(script))
    assert output.read_text().strip() == f"run={str(expected).lower()}"
    if event == "schedule" and attempt == "1":
        url = urlsplit(api.call_args.args[0].full_url)
        assert url.path == "/repos/org/repo/actions/workflows/timing.yml/runs"
        assert parse_qs(url.query) == {
            "branch": ["main"],
            "head_sha": ["a" * 40],
            "status": ["completed"],
            "per_page": ["1"],
        }
    else:
        api.assert_not_called()
