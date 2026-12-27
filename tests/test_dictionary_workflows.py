"""Keep the pack probe, release-only dictionary checks and Windows starts independent."""

import json
import re
import shlex
from types import SimpleNamespace

from tests.test_workflows import expression_value, runs, workflow
from tools.dictionaries import release


def test_packs_run_only_on_manual_dispatch_with_source_mirror() -> None:
    name = "dictionary-packs.yml"
    triggers = workflow(name)[True]
    assert set(triggers) == {"workflow_dispatch"}
    assert runs(name, "packs", "workflow_dispatch")
    steps = workflow(name)["jobs"]["packs"]["steps"]
    build = next(s for s in steps if s.get("id") == "build")
    assert build["env"] == {
        "GITHUB_TOKEN": "${{ github.token }}",
        "POLYGLOTIC_DICT_SOURCE_MIRROR": "${{ github.repository }}@dict-sources-v1",
    }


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


def test_pack_reuse_is_optional_and_only_fresh_probes_publish_evidence() -> None:
    packs = workflow("dictionary-packs.yml")
    assert packs["permissions"] == {"contents": "read", "actions": "read"}
    steps = packs["jobs"]["packs"]["steps"]
    proof, restore, build, save, probe, upload = steps[-6:]
    assert [proof["id"], build["id"], probe["id"]] == ["proof", "build", "probe"]
    assert proof["continue-on-error"] and not probe.get("continue-on-error")
    assert upload["with"]["name"] == "${{ steps.proof.outputs.name }}"
    assert restore["if"] == build["if"]

    def enabled(step: dict, **context: object) -> bool:
        condition = step["if"].strip().removeprefix("${{").removesuffix("}}")
        condition = condition.replace("github.run_attempt", "attempt")
        return bool(expression_value(condition, always=lambda: True, **context))

    assert enabled(proof, event="pull_request", attempt="1")
    assert not enabled(proof, event="pull_request", attempt="2")
    assert not enabled(proof, event="workflow_dispatch", attempt="1")

    outputs = SimpleNamespace(source="321", name="")
    state = SimpleNamespace(
        proof=SimpleNamespace(outcome="success", outputs=outputs),
        build=SimpleNamespace(outcome="skipped"),
        probe=SimpleNamespace(outcome="skipped"),
    )
    assert not any(enabled(s, steps=state) for s in [build, save, probe, upload])
    state.proof.outcome = "failure"
    assert enabled(build, steps=state)
    state.proof.outcome = "success"
    outputs.source = ""
    outputs.name = "pack-check-pr-12-digest"
    assert enabled(build, steps=state)
    state.build.outcome = "failure"
    assert enabled(save, steps=state) and not enabled(probe, steps=state)
    state.build.outcome = "success"
    assert enabled(probe, steps=state)
    state.probe.outcome = "failure"
    assert not enabled(upload, steps=state)
    state.probe.outcome = "success"
    assert enabled(upload, steps=state)


def test_linux_ci_never_fetches_or_uses_real_dictionaries() -> None:
    steps = workflow("ci.yml")["jobs"]["linux"]["steps"]
    joined = str(steps)
    for forbidden in (
        "tools.dictionaries.release fetch",
        "tools.dictionaries.build",
        "build/dictionary-sources",
        "POLYGLOTIC_REAL_DICTIONARIES",
        "tools.dictionaries.packs",
    ):
        assert forbidden not in joined, forbidden


def test_windows_fetches_cedict_for_startup_tests_on_release_only() -> None:
    for job in ("checks", "ui-lab"):
        assert not runs("windows.yml", job, "pull_request", same_repository=False)
        for event in ("pull_request", "push", "workflow_dispatch"):
            assert runs("windows.yml", job, event)
    steps = workflow("windows.yml")["jobs"]["ui-lab"]["steps"]
    fetch = next(s for s in steps if s.get("id") == "cedict")
    assert "tools.dictionaries.release fetch --only cedict" in fetch["run"]
    assert fetch["env"] == {"GITHUB_TOKEN": "${{ github.token }}"}
    assert not any(
        "tools.dictionaries.build" in s.get("run", "")
        or "build/dictionary-sources" in str(s.get("with", {}))
        for s in steps
    )
    assert not runs("windows.yml", "ui-lab", "pull_request", step=fetch["name"])
    assert not runs(
        "windows.yml",
        "ui-lab",
        "workflow_dispatch",
        ref="refs/heads/main",
        step=fetch["name"],
    )
    assert runs(
        "windows.yml", "ui-lab", "push", ref="refs/tags/v0.2.1", step=fetch["name"]
    )
    assert runs(
        "windows.yml",
        "ui-lab",
        "pull_request",
        base_ref="release/0.2",
        step=fetch["name"],
    )
    starts = [s for s in steps if "POLYGLOTIC_REAL_DICTIONARIES" in s.get("env", {})]
    assert len(starts) == 2
    for start in starts:
        assert steps.index(fetch) < steps.index(start)
        assert "!cancelled()" in start["if"]
        assert "steps.cedict.outcome == 'success'" in start["if"]
        assert "tools.ci_lock alone" in start["run"]
    assert "test_start_with_a_big_learner.py" in starts[0]["run"]
    assert "test_start_with_real_windows.py" in starts[1]["run"]


def test_dictionary_release_smoke_tests_before_publishing() -> None:
    steps = workflow("dictionaries-release.yml")["jobs"]["release"]["steps"]
    build_step = next(
        s for s in steps if "tools.dictionaries.build" in s.get("run", "")
    )
    qt_step = next(s for s in steps if "tools/linux_qt_libs.sh" in s.get("run", ""))
    smoke_step = next(
        s for s in steps if "tools.dictionaries.smoke" in s.get("run", "")
    )
    publish_step = next(
        s for s in steps if "tools.dictionaries.release publish" in s.get("run", "")
    )
    assert (
        steps.index(build_step)
        < steps.index(qt_step)
        < steps.index(smoke_step)
        < steps.index(publish_step)
    )
    assert build_step["if"] == qt_step["if"] == smoke_step["if"] == publish_step["if"]
    assert "POLYGLOTIC_REAL_DICTIONARIES=build/dictionaries" in smoke_step["run"]
    args = shlex.split(smoke_step["run"])
    for expected in (
        "tests/tools/test_links_measured.py",
        "tests/lexicon/test_reading_order.py",
        "tests/lexicon/test_chinese_readings.py",
    ):
        assert expected in args, expected
    assert "--skip-build" in publish_step["run"]


def test_published_manifest_pins_expected_release_files() -> None:
    payload = json.loads(release.DEFAULT_MANIFEST.read_text(encoding="utf-8"))
    assert set(payload) == {"repo", "tag", "files"}
    assert payload["repo"] == release.DEFAULT_REPO
    tag = payload["tag"]
    assert isinstance(tag, str) and tag and not tag.startswith("v")
    files = payload["files"]
    assert set(files) == set(release.PUBLISHED_FILES)
    for name, digest in files.items():
        assert isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest), name
