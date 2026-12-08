from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

DOCUMENTED_COMMAND = (
    'python -I tools/release_light_source.py "$GITHUB_EVENT_NAME" "$GITHUB_EVENT_PATH"'
)


def test_checkout_and_event_agree_before_emitting_gate_inputs(tmp_path: Path) -> None:
    """Kept from the base and adapted to 1702's carry (1952): a pull
    request's checkout must now be the verified combined head - a merge of
    exactly the PR's base and head (`test_selection_uses_merge_base_and_
    executes_verified_combined_head`) - so a linear "merge checkout" and the
    PR's own head are both refused; the push routes, ineligible events,
    forks, a missing base and a root push are as they were."""
    repository = tmp_path / "checkout"
    repository.mkdir()
    _run(repository, "git", "init", "-q")
    _run(repository, "git", "config", "user.email", "test@example.invalid")
    _run(repository, "git", "config", "user.name", "Release Light Test")
    (repository / "tools").mkdir()
    source = Path(__file__).parents[2] / "tools" / "release_light_source.py"
    shutil.copy(source, repository / "tools" / source.name)

    root = _commit(repository, "root")
    base = _commit(repository, "base")
    head = _commit(repository, "head")
    merge = _commit(repository, "merge checkout")
    repo = {"full_name": "polyglotic/polyglotic-desktop"}
    pr = {
        "pull_request": {
            "head": {"sha": head, "repo": repo},
            "base": {"sha": base, "ref": "release/0.2.0", "repo": repo},
            "merge_commit_sha": merge,
        }
    }

    # A checkout that isn't a merge of exactly the PR's base and head emits
    # nothing: a linear commit after the head...
    mismatch = _invoke(repository, "pull_request", pr)
    assert mismatch.returncode == 1
    assert mismatch.stdout == ""
    assert "combined head must have exactly" in mismatch.stderr

    # ...and the PR's own head, which isn't the tree the merge would make.
    _run(repository, "git", "checkout", "-q", head)
    own_head = _invoke(repository, "pull_request", pr)
    assert own_head.returncode == 1
    assert own_head.stdout == ""

    explicit_push = _invoke(
        repository,
        "push",
        {"ref": "refs/heads/release/0.2.0", "after": head, "before": base},
    )
    assert explicit_push.returncode == 0
    assert explicit_push.stdout.splitlines() == [
        f"head={head}",
        f"base={base}",
        f"source_head={head}",
    ]

    first_push = _invoke(
        repository,
        "push",
        {
            "ref": "refs/heads/release/0.2.0",
            "after": head,
            "before": "0" * 40,
        },
    )
    assert first_push.returncode == 0
    assert first_push.stdout.splitlines() == [
        f"head={head}",
        f"base={base}",
        f"source_head={head}",
    ]

    _run(repository, "git", "checkout", "-q", merge)
    deciding_red = _invoke(repository, "pull_request", pr)
    assert deciding_red.returncode == 1
    assert deciding_red.stdout == ""

    _run(repository, "git", "checkout", "-q", head)
    missing_base = "f" * 40
    absent = _invoke(
        repository,
        "push",
        {
            "ref": "refs/heads/release/0.2.0",
            "after": head,
            "before": missing_base,
        },
    )
    assert absent.returncode == 1
    assert absent.stdout == ""
    assert "cat-file" in absent.stderr

    ineligible_events: list[tuple[str, object]] = [
        (
            "push",
            {
                "ref": "refs/heads/main",
                "after": head,
                "before": base,
            },
        ),
        (
            "push",
            {
                "ref": "refs/heads/release/0.2.0",
                "after": head,
                "before": base,
                "deleted": True,
            },
        ),
    ]
    missing_pr_base_ref = json.loads(json.dumps(pr))
    del missing_pr_base_ref["pull_request"]["base"]["ref"]
    ineligible_events.append(("pull_request", missing_pr_base_ref))
    main_pr = json.loads(json.dumps(pr))
    main_pr["pull_request"]["base"]["ref"] = "main"
    ineligible_events.append(("pull_request", main_pr))
    for event_name, payload in ineligible_events:
        refused_route = _invoke(repository, event_name, payload)
        assert refused_route.returncode == 1
        assert refused_route.stdout == ""

    fork = json.loads(json.dumps(pr))
    fork["pull_request"]["head"]["repo"]["full_name"] = "someone/fork"
    refused = _invoke(repository, "pull_request", fork)
    assert refused.returncode == 1
    assert refused.stdout == ""

    # Mutation plant: if checkout observation is replaced with the event head,
    # a push whose checkout is another commit incorrectly passes.  The
    # required red assertion therefore rejects that implementation.
    _run(repository, "git", "checkout", "-q", merge)
    push = {"ref": "refs/heads/release/0.2.0", "after": head, "before": base}
    honest = _invoke(repository, "push", push)
    assert honest.returncode == 1
    assert "does not match event head" in honest.stderr
    planted = (repository / "tools" / source.name).read_text(encoding="utf-8")
    original = planted
    planted = planted.replace(
        '    del event_head\n    return _git("rev-parse", "HEAD")',
        "    return event_head",
    )
    assert planted != original
    (repository / "tools" / source.name).write_text(planted, encoding="utf-8")
    planted_result = _invoke(repository, "push", push)
    with pytest.raises(AssertionError):
        assert planted_result.returncode == 1
    (repository / "tools" / source.name).write_text(original, encoding="utf-8")

    # A first/root push has no parent; the documented comparison cannot be made.
    _run(repository, "git", "checkout", "-q", root)
    unresolved = _invoke(
        repository,
        "push",
        {
            "ref": "refs/heads/release/0.2.0",
            "after": root,
            "before": "0" * 40,
        },
    )
    assert unresolved.returncode == 1
    assert unresolved.stdout == ""
    assert "head parent cannot be resolved" in unresolved.stderr


def test_selection_uses_merge_base_and_executes_verified_combined_head(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "checkout"
    repository.mkdir()
    _run(repository, "git", "init", "-q")
    _run(repository, "git", "config", "user.email", "test@example.invalid")
    _run(repository, "git", "config", "user.name", "Release Light Test")
    (repository / "tools").mkdir()
    source = Path(__file__).parents[2] / "tools" / "release_light_source.py"
    shutil.copy(source, repository / "tools" / source.name)

    root = _commit(repository, "root")
    base = _commit(repository, "base")
    _run(repository, "git", "branch", "feature")
    (repository / "base-only.txt").write_text("base\n")
    base_tip = _commit(repository, "base tip")
    _run(repository, "git", "checkout", "-q", "feature")
    (repository / "head-only.txt").write_text("head\n")
    head = _commit(repository, "head")
    _run(repository, "git", "checkout", "-q", "master")
    _run(repository, "git", "merge", "-s", "ours", "--no-ff", "-qm", "combined", head)
    merge = _run(repository, "git", "rev-parse", "HEAD").stdout.strip()
    repo = {"full_name": "polyglotic/polyglotic-desktop"}
    pr = {
        "pull_request": {
            "head": {"sha": head, "repo": repo},
            "base": {"sha": base_tip, "ref": "release/0.2.0", "repo": repo},
            "merge_commit_sha": merge,
        }
    }

    # The verified synthetic merge is the tree which will actually be tested.
    agreed = _invoke(repository, "pull_request", pr)
    assert agreed.returncode == 0
    assert agreed.stdout.splitlines() == [
        f"head={merge}",
        f"base={base}",
        f"source_head={head}",
    ]

    _run(repository, "git", "checkout", "-q", head)

    explicit_push = _invoke(
        repository,
        "push",
        {"ref": "refs/heads/release/0.2.0", "after": head, "before": base},
    )
    assert explicit_push.returncode == 0
    assert explicit_push.stdout.splitlines() == [
        f"head={head}",
        f"base={base}",
        f"source_head={head}",
    ]

    first_push = _invoke(
        repository,
        "push",
        {
            "ref": "refs/heads/release/0.2.0",
            "after": head,
            "before": "0" * 40,
        },
    )
    assert first_push.returncode == 0
    assert first_push.stdout.splitlines() == [
        f"head={head}",
        f"base={base}",
        f"source_head={head}",
    ]

    _run(repository, "git", "checkout", "-q", merge)
    assert _invoke(repository, "pull_request", pr).returncode == 0

    _run(repository, "git", "checkout", "-q", head)
    missing_base = "f" * 40
    absent = _invoke(
        repository,
        "push",
        {
            "ref": "refs/heads/release/0.2.0",
            "after": head,
            "before": missing_base,
        },
    )
    assert absent.returncode == 1
    assert absent.stdout == ""
    assert "cat-file" in absent.stderr

    ineligible_events: list[tuple[str, object]] = [
        (
            "push",
            {
                "ref": "refs/heads/main",
                "after": head,
                "before": base,
            },
        ),
        (
            "push",
            {
                "ref": "refs/heads/release/0.2.0",
                "after": head,
                "before": base,
                "deleted": True,
            },
        ),
    ]
    missing_pr_base_ref = json.loads(json.dumps(pr))
    del missing_pr_base_ref["pull_request"]["base"]["ref"]
    ineligible_events.append(("pull_request", missing_pr_base_ref))
    main_pr = json.loads(json.dumps(pr))
    main_pr["pull_request"]["base"]["ref"] = "main"
    ineligible_events.append(("pull_request", main_pr))
    for event_name, payload in ineligible_events:
        refused_route = _invoke(repository, event_name, payload)
        assert refused_route.returncode == 1
        assert refused_route.stdout == ""

    fork = json.loads(json.dumps(pr))
    fork["pull_request"]["head"]["repo"]["full_name"] = "someone/fork"
    refused = _invoke(repository, "pull_request", fork)
    assert refused.returncode == 1
    assert refused.stdout == ""

    _run(repository, "git", "checkout", "-q", head)
    missing_combined = _invoke(repository, "pull_request", pr)
    assert missing_combined.returncode == 1
    assert "exactly the verified PR base and head parents" in missing_combined.stderr

    # A first/root push has no parent; the documented comparison cannot be made.
    _run(repository, "git", "checkout", "-q", root)
    unresolved = _invoke(
        repository,
        "push",
        {
            "ref": "refs/heads/release/0.2.0",
            "after": root,
            "before": "0" * 40,
        },
    )
    assert unresolved.returncode == 1
    assert unresolved.stdout == ""
    assert "head parent cannot be resolved" in unresolved.stderr


def _invoke(
    repository: Path, event_name: str, payload: object
) -> subprocess.CompletedProcess[str]:
    event_path = repository / "event.json"
    event_path.write_text(json.dumps(payload), encoding="utf-8")
    environment = dict(
        os.environ,
        GITHUB_EVENT_NAME=event_name,
        GITHUB_EVENT_PATH=str(event_path),
    )
    return subprocess.run(
        ["sh", "-c", DOCUMENTED_COMMAND],
        cwd=repository,
        env=environment,
        check=False,
        text=True,
        capture_output=True,
    )


def _commit(repository: Path, message: str) -> str:
    marker = repository / "history.txt"
    with marker.open("a", encoding="utf-8") as stream:
        stream.write(f"{message}\n")
    _run(repository, "git", "add", marker.name)
    _run(repository, "git", "commit", "-qm", message)
    return _run(repository, "git", "rev-parse", "HEAD").stdout.strip()


def _run(repository: Path, *command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(command),
        cwd=repository,
        check=True,
        text=True,
        capture_output=True,
    )
