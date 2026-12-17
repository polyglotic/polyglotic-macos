"""The dictionary packs workflow should watch exactly the files read by the build and
its tests."""

import json
import re
import subprocess
import sys
from functools import cache
from pathlib import Path

from tools.dictionaries import coverage, packs
from tools.pack_check import WORKFLOW, patterns

REPO = Path(__file__).resolve().parents[2]

STEPS = (
    "tools.dictionaries.packs",  # the build step
    "tests.tools.test_coverage",  # the test step's two files
    "tests.tools.test_spanish_forms",
)
"""What the workflow's steps run, as modules."""

ALWAYS = (WORKFLOW, "uv.lock")
"""The workflow itself and the locked dependencies: what every run uses."""


def matches(pattern: str, path: str) -> bool:
    """GitHub's path filter: `**` any characters, `*` any but `/`, `?` one."""
    regex = ""
    for part in re.split(r"(\*\*/?|\*|\?)", pattern):
        if part in ("**", "**/"):
            regex += ".*"
        elif part == "*":
            regex += "[^/]*"
        elif part == "?":
            regex += "[^/]"
        else:
            regex += re.escape(part)
    return re.fullmatch(regex, path) is not None


@cache
def loaded() -> frozenset[str]:
    """Every repo file the steps load, relative to the repo, `/`-separated."""
    script = (
        "import importlib, json, sys\n"
        f"for name in {list(STEPS)!r}:\n"
        "    importlib.import_module(name)\n"
        "print(json.dumps([getattr(m, '__file__', None) for m in list(sys.modules.values())]))\n"
    )
    found = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    files: set[str] = set()
    for name in json.loads(found.stdout.splitlines()[-1]):
        if not name:
            continue
        path = Path(name).resolve()
        if path.is_relative_to(REPO) and not path.is_relative_to(REPO / ".venv"):
            files.add(path.relative_to(REPO).as_posix())
    for pack in packs.PACKS.values():
        files.add(
            (coverage.PROBE / f"{pack.language}.txt").relative_to(REPO).as_posix()
        )
        files.add((packs.REGISTRY / f"{pack.name}.tsv").relative_to(REPO).as_posix())
    return frozenset(files)


def test_every_file_the_packs_load_starts_a_packs_run() -> None:
    watched = patterns(REPO)
    missing = sorted(
        path
        for path in loaded() | set(ALWAYS)
        if not any(matches(p, path) for p in watched)
    )
    assert missing == [], "add them to dictionary-packs.yml's paths"


def test_every_path_in_the_list_is_one_the_packs_load() -> None:
    read = loaded() | set(ALWAYS)
    stale = [p for p in patterns(REPO) if not any(matches(p, path) for path in read)]
    assert stale == [], "no step loads these: take them out of dictionary-packs.yml"


def test_the_filter_reads_globs_as_github_does() -> None:
    assert matches("tools/dictionaries/**", "tools/dictionaries/probe/es.txt")
    assert matches("src/a/*_split.py", "src/a/spaced_split.py")
    assert not matches("src/a/*_split.py", "src/a/b/spaced_split.py")
    assert not matches("tools/dictionaries/packs.py", "tools/dictionaries/build.py")
