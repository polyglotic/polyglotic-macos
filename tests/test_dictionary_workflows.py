"""Keep the pack probe, real CC-CEDICT checks and Windows starts independent."""

import shlex

from tests.test_workflows import runs, workflow


def test_only_ready_local_trains_and_scheduled_or_manual_runs_build_packs() -> None:
    name = "dictionary-packs.yml"
    triggers = workflow(name)[True]
    assert set(triggers) == {"pull_request", "schedule", "workflow_dispatch"}
    assert "ready_for_review" in triggers["pull_request"]["types"]
    for event in ("schedule", "workflow_dispatch"):
        assert runs(name, "packs", event)
    assert runs(name, "packs", "pull_request", "train")
    assert not runs(name, "packs", "pull_request")
    assert not runs(name, "packs", "pull_request", "train", draft=True)
    assert not runs(name, "packs", "pull_request", "train", "stacked")
    assert not runs(name, "packs", "pull_request", "train", same_repository=False)


def test_only_new_pushes_to_the_same_pr_supersede_pack_runs() -> None:
    packs = workflow("dictionary-packs.yml")
    policy = packs["concurrency"]
    assert policy["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
    # Separate event namespaces also prevent a run ID colliding with a PR number.
    assert policy["group"] == (
        "dictionary-packs-${{ github.event_name }}-"
        "${{ github.event.pull_request.number || github.run_id }}"
    )
    assert policy["group"] != packs["jobs"]["packs"]["concurrency"]["group"]


def test_packs_queue_across_refs_without_cancelling_waiting_builds() -> None:
    packs = workflow("dictionary-packs.yml")
    job = packs["jobs"]["packs"]
    assert job["runs-on"] == ["sola-linux-lg"]
    assert job["timeout-minutes"] == 180
    group = job["concurrency"]
    assert "${{" not in group["group"]
    assert group["queue"] == "max"
    assert not group.get("cancel-in-progress")
    commands = [step for step in job["steps"] if "run" in step]
    build, probe = commands[-2:]
    assert "python -m tools.dictionaries.packs" in build["run"]
    assert probe["env"]["POLYGLOTIC_PACKS"] == "build/dictionaries/packs"
    assert "tests/tools/test_coverage.py" in probe["run"]
    assert "tests/tools/test_spanish_forms.py" in probe["run"]


def test_linux_checks_real_links_and_readings_after_timing() -> None:
    steps = workflow("ci.yml")["jobs"]["linux"]["steps"]
    timing = next(s for s in steps if "tools.linux_ci timing" in s.get("run", ""))
    (build,) = [s for s in steps if "tools.dictionaries.build" in s.get("run", "")]
    (check,) = [s for s in steps if "POLYGLOTIC_REAL_DICTIONARIES" in s.get("env", {})]
    assert steps.index(timing) < steps.index(build) < steps.index(check)
    functional = next(s for s in steps if s.get("name") == "Functional tests")
    assert build["if"] == functional["if"]
    assert "--only cedict" in build["run"]
    folder = check["env"]["POLYGLOTIC_REAL_DICTIONARIES"]
    assert f"test -s {folder}/cedict.sqlite" in build["run"]
    assert f"steps.{build['id']}.outcome == 'success'" in check["if"]
    args = shlex.split(check["run"])
    assert (
        "tests/tools/test_links_measured.py::test_no_known_word_is_linked_on_real_captions[zh]"
        in args
    )
    assert "tests/lexicon/test_reading_order.py" in args
    assert "tests/lexicon/test_chinese_readings.py" in args
    assert "tools.dictionaries.packs" not in str(steps)


def test_windows_still_builds_its_own_dictionary_for_both_starts_only() -> None:
    for job in ("checks", "ui-lab"):
        assert not runs(
            "windows.yml", job, "pull_request", "train", same_repository=False
        )
        for event in ("pull_request", "push", "workflow_dispatch"):
            assert runs("windows.yml", job, event)
    steps = workflow("windows.yml")["jobs"]["ui-lab"]["steps"]
    build = next(s for s in steps if s.get("id") == "cedict")
    assert "tools.dictionaries.build --only cedict" in build["run"]
    starts = [s for s in steps if "POLYGLOTIC_REAL_DICTIONARIES" in s.get("env", {})]
    assert len(starts) == 2
    for start in starts:
        assert steps.index(build) < steps.index(start)
        assert "steps.cedict.outcome == 'success'" in start["if"]
        assert "tools.ci_lock alone" in start["run"]
    assert "test_start_with_a_big_learner.py" in starts[0]["run"]
    assert "test_start_with_real_windows.py" in starts[1]["run"]
