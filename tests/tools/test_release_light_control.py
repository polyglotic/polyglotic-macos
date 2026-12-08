from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).parents[2]
ENTRY_COMMAND = (
    'python -I tools/release_light_control.py "$GITHUB_EVENT_NAME" "$GITHUB_EVENT_PATH"'
)


def test_integration_control_emits_selection_only_for_the_checked_head(
    tmp_path: Path,
) -> None:
    repo = _repository(tmp_path)
    base = _commit(repo, "base")
    _git(repo, "branch", "feature")
    (repo / "base-only.txt").write_text("visible in combined\n")
    base_tip = _commit(repo, "base tip")
    _git(repo, "checkout", "-q", "feature")
    (repo / "app.py").write_text("changed\n")
    head = _commit(repo, "PR head")
    _git(repo, "checkout", "-q", "master")
    _git(repo, "merge", "--no-ff", "-qm", "combined", head)
    merge = _git(repo, "rev-parse", "HEAD")
    same = {"full_name": "polyglotic/polyglotic-desktop"}
    event: dict[str, Any] = {
        "pull_request": {
            "head": {"sha": head, "repo": same},
            "base": {"sha": base_tip, "ref": "release/0.2.0", "repo": same},
            "merge_commit_sha": merge,
        }
    }

    marker = repo / "selector-called"
    expected = {
        "comparison_base": base,
        "observed_head": merge,
        "source_head": head,
        "route": "affected-tests",
        "tests": ["tests/test_app.py"],
    }
    assert json.loads(_invoke(repo, "pull_request", event).stdout) == expected
    marker.unlink()

    _git(repo, "checkout", "-q", head)
    push = {"ref": "refs/heads/release/0.2.0", "before": base, "after": head}
    push_expected = {**expected, "observed_head": head}
    assert json.loads(_invoke(repo, "push", push).stdout) == push_expected
    marker.unlink()
    assert (
        json.loads(_invoke(repo, "push", {**push, "before": "0" * 40}).stdout)
        == push_expected
    )
    marker.unlink()

    fork = json.loads(json.dumps(event))
    fork["pull_request"]["head"]["repo"]["full_name"] = "outside/fork"
    for refused in (
        _invoke(repo, "pull_request", fork),
        _invoke(repo, "push", {**push, "before": "f" * 40}),
    ):
        assert refused.returncode != 0 and refused.stdout == "" and not marker.exists()

    (repo / "unknown.bin").write_bytes(b"unknown")
    unknown = _commit(repo, "unmapped")
    result = _invoke(repo, "push", {**push, "before": head, "after": unknown})
    assert json.loads(result.stdout)["route"] == "full-checks"

    control = repo / "tools/release_light_control.py"
    planted = control.read_text().replace(
        "head, base = _source(event_name, event_path)",
        "payload = json.loads(Path(event_path).read_text())\n    head = payload['pull_request']['merge_commit_sha']\n    base = payload['pull_request']['base']['sha']",
    )
    control.write_text(planted)
    _git(repo, "checkout", "-q", merge)
    with pytest.raises(AssertionError):
        assert _invoke(repo, "pull_request", event).returncode == 1


def test_control_step_keeps_existing_checks_until_activation(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    base = _commit(repo, "base")
    (repo / "guide.md").write_text("docs\n")
    docs = _commit(repo, "docs")
    assert (
        json.loads(
            _invoke(
                repo,
                "push",
                {"ref": "refs/heads/release/0.2.0", "before": base, "after": docs},
            ).stdout
        )["route"]
        == "docs-only"
    )
    (repo / ".github/workflows/example.yml").parent.mkdir(parents=True)
    (repo / ".github/workflows/example.yml").write_text("name: example\n")
    workflow = _commit(repo, "workflow")
    assert (
        json.loads(
            _invoke(
                repo,
                "push",
                {"ref": "refs/heads/release/0.2.0", "before": docs, "after": workflow},
            ).stdout
        )["route"]
        == "workflow-only"
    )

    text = (ROOT / ".github/workflows/release-light.yml").read_text()
    staged: dict[str | bool, Any] = yaml.safe_load(text)
    job: dict[str, Any] = staged["jobs"]["control"]
    # 1952 (1850 M1): switched on by a repository variable, not off by a constant.
    assert job["runs-on"] == ["light"] and "false" not in job["if"]
    assert "vars.RELEASE_LIGHT_ACTIVE == 'true'" in job["if"]
    for predicate in ("draft", "stacked", "head.repo.full_name == github.repository"):
        assert predicate in job["if"]
    checkout, control, worker = job["steps"]
    assert (
        checkout["uses"] == "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
    )
    # The combined (merge) head on a pull request, as release_light_source proves.
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    assert control["run"].startswith(ENTRY_COMMAND + " > ")
    assert "tools/release_light_selected_tests.py" in worker["run"]
    assert not any(
        value in text
        for value in (
            "upload-artifact",
            "repository_dispatch",
            "workflow_call",
            "secrets.",
        )
    )

    ci, windows, release, secrets = (
        _workflow(name)
        for name in ("ci.yml", "windows-parts.yml", "release.yml", "secrets.yml")
    )
    assert ci[True]["push"]["branches"] == ["main"] and "workflow_dispatch" in ci[True]
    assert "train" in str(ci["jobs"]["windows"]["if"])
    assert windows[True]["pull_request"]["paths"]
    assert (
        release[True]["push"]["tags"]
        and "workflow_dispatch" in release[True]
        and "promot" in str(release["jobs"]).lower()
    )
    assert secrets[True]["pull_request"] is not None and secrets[True]["push"][
        "branches"
    ] == ["main"]


def test_unsupported_pull_requests_cannot_get_a_successful_light_gate(
    tmp_path: Path,
) -> None:
    repo = _repository(tmp_path)
    _commit(repo, "base")
    _git(repo, "branch", "feature")
    (repo / "base-only.txt").write_text("base\n")
    base_tip = _commit(repo, "base tip")
    _git(repo, "checkout", "-q", "feature")
    (repo / "head-only.txt").write_text("head\n")
    head = _commit(repo, "head")
    _git(repo, "checkout", "-q", "master")
    _git(repo, "merge", "--no-ff", "-qm", "combined", head)
    same = {"full_name": "polyglotic/polyglotic-desktop"}
    event: dict[str, Any] = {
        "pull_request": {
            "head": {"sha": head, "repo": same},
            "base": {"sha": base_tip, "ref": "release/0.2.0", "repo": same},
            "labels": [],
        }
    }
    variants = []
    for change in (
        {"draft": True},
        {"labels": [{"name": "stacked"}]},
        {"head": {"sha": head, "repo": {"full_name": "outside/fork"}}},
    ):
        variant = json.loads(json.dumps(event))
        variant["pull_request"].update(change)
        variants.append(variant)
    for variant in variants:
        result = _invoke(repo, "pull_request", variant)
        assert result.returncode != 0 and result.stdout == ""
        assert not (repo / "selector-called").exists()


def _workflow(name: str) -> dict[str | bool, Any]:
    value: dict[str | bool, Any] = yaml.safe_load(
        (ROOT / ".github/workflows" / name).read_text()
    )
    return value


def _repository(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / ".git/info/exclude").write_text("event.json\nselector-called\n")
    tools = repo / "tools"
    tools.mkdir()
    for name in ("release_light_control.py", "release_light_source.py"):
        shutil.copy(ROOT / "tools" / name, tools / name)
    shutil.copy(
        ROOT / "tools/release_light_affected_tests.py", tools / "selector-real.py"
    )
    (tools / "release_light_affected_tests.py").write_text(
        "from pathlib import Path\nimport runpy\nPath('selector-called').touch()\nrunpy.run_path(str(Path(__file__).with_name('selector-real.py')), run_name='__main__')\n"
    )
    (tools / "selector-real.json").write_text(
        json.dumps({"app.py": ["tests/test_app.py"]})
    )
    (repo / "tests").mkdir()
    (repo / "tests/test_app.py").write_text("def test_app(): pass\n")
    (repo / "README.md").write_text("base\n")
    return repo


def _invoke(
    repo: Path, event_name: str, payload: object
) -> subprocess.CompletedProcess[str]:
    event = repo / "event.json"
    event.write_text(json.dumps(payload))
    return subprocess.run(
        [
            sys.executable,
            "-I",
            "tools/release_light_control.py",
            event_name,
            str(event),
        ],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


def _git(repo: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
