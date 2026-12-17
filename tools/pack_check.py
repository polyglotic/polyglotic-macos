"""Find a completed pack build on this PR for the checked-out merge tree."""

import hashlib
import json
import os
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

import yaml

WORKFLOW = ".github/workflows/dictionary-packs.yml"
# These also affect execution or the evidence itself, but changing shared
# pytest or project settings alone shouldn't start a half-hour pack build.
SETUP = (
    "tools/pack_check.py",
    ".python-version",
    "pyproject.toml",
    "tests/conftest.py",
    "tests/tools/conftest.py",
    "tests/known_flaky.toml",
    "tests/known_flaky_plugin.py",
    "tests/shared_runner.py",
)


def patterns(repo: Path) -> list[str]:
    workflow = yaml.safe_load((repo / WORKFLOW).read_text(encoding="utf-8"))
    # YAML 1.1 reads the key 'on' as true.
    triggers = workflow.get("on", workflow.get(True))
    return list(triggers["pull_request"]["paths"])


def fingerprint(repo: Path) -> str:
    # Hash paths as well as bytes so swapping or renaming probe files counts.
    # Some registries don't exist until their first entry is assigned.
    digest = hashlib.sha256()
    for pattern in [*patterns(repo), *SETUP]:
        for path in sorted(repo.glob(pattern)):
            digest.update(path.relative_to(repo).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _actions(repo: str, endpoint: str) -> dict[str, Any]:
    request = Request(
        f"https://api.github.com/repos/{repo}/actions/{endpoint}",
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}"},
    )
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def _previous(repo: str, pr: int, name: str) -> int | None:
    # Ask only for matching metadata. No old build files enter the checkout.
    result = _actions(repo, f"artifacts?name={name}&per_page=1")
    match result["artifacts"]:
        case [
            {"name": str(label), "expired": False, "workflow_run": {"id": int(run_id)}}
        ] if label == name and run_id > 0:
            run = _actions(repo, f"runs/{run_id}")
        case _:
            return None
    # Only first attempts publish evidence. A later rerun invalidates it,
    # including when the initial attempt was cancelled after uploading.
    # GitHub can drop PR associations on old heads. The artifact name always
    # contains the original PR number. Reject any conflicting association.
    associations = run["pull_requests"]
    if (
        run["id"] == run_id
        and run["run_attempt"] == 1
        and run["status"] == "completed"
        and run["conclusion"] == "success"
        and run["path"] == WORKFLOW
        and run["event"] == "pull_request"
        and run["head_repository"]["full_name"] == repo
        and run["head_branch"] == os.environ["GITHUB_HEAD_REF"]
        and isinstance(associations, list)
        and [p["number"] for p in associations] in ([], [pr])
    ):
        return run_id
    return None


def main() -> None:
    repo = os.environ["GITHUB_REPOSITORY"]
    pr = int(os.environ["PR_NUMBER"])
    digest = fingerprint(Path.cwd())
    name = f"pack-check-pr-{pr}-{digest}"
    try:
        source = _previous(repo, pr, name)
    except (HTTPException, KeyError, OSError, TypeError, ValueError):
        print("Pack evidence unavailable. Running a fresh build.")
        source = None

    if source:
        url = f"https://github.com/{repo}/actions/runs/{source}/attempts/1"
        summary = f"Reusing [successful build and coverage probe]({url}) for PR #{pr}."
        output = f"source={source}"
    else:
        summary = f"Building packs and probing coverage for PR #{pr}."
        output = f"name={name}"
        # Only the upload after a successful probe makes this record visible.
        record = Path(os.environ["RUNNER_TEMP"]) / "pack-check.txt"
        record.write_text(f"{name}\n{os.environ['GITHUB_SHA']}\n", encoding="utf-8")
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        print(f"{summary}\n\nPack inputs SHA-256 `{digest}`", file=stream)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        print(output, file=stream)


if __name__ == "__main__":
    main()
