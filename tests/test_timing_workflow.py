"""Linux performance budgets run during qualification or on demand."""

from functools import partial

from tests.test_workflows import runs, workflow


def test_ci_only_measures_release_candidates_and_manual_runs() -> None:
    measures = partial(runs, "ci.yml", "linux", step="Timing tests")

    assert not measures("push")
    assert not measures("pull_request", base_ref="main")
    assert measures("pull_request", base_ref="release/0.2")
    assert not measures("push", ref="refs/heads/release/0.2")
    assert measures("push", ref="refs/tags/v0.2.1")
    assert measures("workflow_dispatch")


def test_timing_steps_cannot_skip_or_ignore_budget_failures() -> None:
    for name, job_id in (("ci.yml", "linux"), ("timing.yml", "timing")):
        selected = workflow(name)
        job = selected["jobs"][job_id]
        step = next(s for s in job["steps"] if s.get("name") == "Timing tests")
        for scope in (selected, job, step):
            assert not scope.get("continue-on-error")
            assert {
                "CODEX_CI",
                "POLYGLOTIC_SHARED_RUNNER",
                "POLYGLOTIC_BUDGETS_NOT_JUDGED",
            }.isdisjoint(scope.get("env", {}))


def test_timing_alone_runs_the_judged_lane_after_qt_setup() -> None:
    timing = workflow("timing.yml")
    assert set(timing[True]) == {"workflow_dispatch"}
    assert set(timing["jobs"]) == {"timing"}
    job = timing["jobs"]["timing"]
    assert job["runs-on"] == ["sola-linux-lg"]
    assert "needs" not in job and runs("timing.yml", "timing", "workflow_dispatch")
    assert job.get("permissions", timing["permissions"]) == {"contents": "read"}
    steps = job["steps"]
    measure, upload = steps[-2:]
    assert "tools.linux_ci timing --quiet" in measure["run"]
    assert "tools.linux_ci functional" not in str(steps)
    assert "tools.linux_qt_smoke" in str(steps[:-2])
    assert "tools.i18n build" in str(steps[:-2])
    assert upload["with"]["path"] == measure["env"]["CI_TIMING_REPORTS"]
    assert "!cancelled()" in upload["if"]
