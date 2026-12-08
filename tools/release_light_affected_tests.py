"""Select the tests affected by a release comparison, without running them."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

MAPPING_PATH = Path(__file__).with_suffix(".json")


class SelectionError(Exception):
    """The comparison cannot produce a safe affected-test selection."""


def _git(*args: str) -> bytes:
    result = subprocess.run(["git", *args], check=False, capture_output=True)
    if result.returncode:
        raise SelectionError(result.stderr.decode(errors="replace").strip())
    return result.stdout


def _exists_at(commit: str, path: str) -> bool:
    return (
        subprocess.run(
            ["git", "cat-file", "-e", f"{commit}:{path}"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
        == 0
    )


def _all_tests(commit: str, directory: str = "tests") -> list[str]:
    prefix = directory.rstrip("/") + "/"
    return sorted(
        path.decode()
        for path in _git(
            "ls-tree", "-r", "--name-only", "-z", commit, "--", directory
        ).split(b"\0")
        if path
        and path.decode().startswith(prefix)
        and path.decode().endswith(".py")
        and Path(path.decode()).name.startswith("test_")
    )


def select(
    base: str, head: str, mapping_path: Path = MAPPING_PATH
) -> dict[str, object]:
    """Return a deterministic route and test list for *base*..*head*."""
    base_sha = _git("rev-parse", "--verify", f"{base}^{{commit}}").decode().strip()
    head_sha = _git("rev-parse", "--verify", f"{head}^{{commit}}").decode().strip()
    # Compare from the merge base: once the base moves on, its new commits are not
    # the PR's changes (1850 M3).
    since = _git("merge-base", base_sha, head_sha).decode().strip()
    # Disable rename detection explicitly.  A rename crosses two policy boundaries:
    # the path removed from the base and the path added at the head.  Treating it as
    # delete-plus-add makes both paths reviewable and is independent of user config.
    changed = sorted(
        path.decode()
        for path in _git(
            "-c",
            "diff.renames=false",
            "diff",
            "--no-renames",
            "--name-only",
            "-z",
            since,
            head_sha,
        ).split(b"\0")
        if path
    )
    mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
    if not isinstance(mapping, dict):
        raise SelectionError("mapping must be a JSON object")
    tests: set[str] = set()
    production: list[str] = []
    has_docs = False
    has_workflow = False
    requires_full = False
    for path in changed:
        if path.startswith("tests/"):
            name = Path(path).name
            if not _exists_at(head_sha, path):
                requires_full = True
            elif name == "conftest.py":
                tests.update(_all_tests(head_sha, Path(path).parent.as_posix()))
            elif name.startswith("test_") and path.endswith(".py"):
                tests.add(path)
            elif path in mapping:
                production.append(path)
            else:
                requires_full = True
        elif path.startswith(".github/workflows/"):
            has_workflow = True
        elif path.startswith("docs/") or (
            path.endswith(".md")
            and path not in {"RELEASE-NOTES.md", "THIRD_PARTY_NOTICES.md"}
        ):
            has_docs = True
        else:
            production.append(path)

    missing = [path for path in production if path not in mapping]
    if missing:
        requires_full = True
    for path in (path for path in production if path in mapping):
        mapped = mapping[path]
        if not isinstance(mapped, list) or not mapped:
            raise SelectionError(f"mapping for {path} must name at least one test")
        for test in mapped:
            if not isinstance(test, str) or not test.startswith("tests/"):
                raise SelectionError(f"invalid test mapping for {path}: {test!r}")
            if not _exists_at(head_sha, test):
                raise SelectionError(f"mapped test does not exist at head: {test}")
            tests.add(test)

    if requires_full:
        tests.update(_all_tests(head_sha))
        route = "full-checks"
    elif production:
        route = "affected-tests"
    elif tests:
        route = "changed-tests-only"
    elif has_workflow:
        route = "workflow-only"
    elif has_docs:
        route = "docs-only"
    else:
        route = "no-changes"
    return {"head_sha": head_sha, "route_type": route, "tests": sorted(tests)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="separately verified base commit")
    parser.add_argument("--head", required=True, help="separately verified head commit")
    parser.add_argument("--mapping", type=Path, default=MAPPING_PATH)
    args = parser.parse_args()
    try:
        result = select(args.base, args.head, args.mapping)
    except (OSError, ValueError, SelectionError) as error:
        print(f"release-light selection failed: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
