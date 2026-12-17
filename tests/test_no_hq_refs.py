"""Keep tracked files understandable without private project notes."""

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKIP_SUFFIXES = (
    ".png",
    ".jpg",
    ".webp",
    ".ico",
    ".icns",
    ".ttf",
    ".woff2",
    ".opus",
    ".wav",
    ".bin",
    ".zip",
    ".gz",
    ".sqlite",
)
REFERENCE = re.compile(
    r"polyglotic"
    r"-hq"
    r"|\b(?:decisions|rules)(?:\.md\b|\s*#|\s+(?!0\d{3}\b)\d+\b)"
    r"|\bprojects[/\\]\d+|\bproject\s+#?\d+\b"
    r"|\b(?:lead-"
    r"verdict\.md|hand"
    r"over\.md|LEAD-"
    r"VERDICT)\b"
    r"|\bthe\s+(?:founder|user),\s*202\d-"
    r"|\bClaude['’]s\s+call\b",
    re.IGNORECASE,
)


def _check(path: str, text: str) -> None:
    for number, line in enumerate(text.splitlines(), 1):
        if match := REFERENCE.search(line):
            pytest.fail(f"{path}:{number} refers to private notes ({match[0]!r})")


def test_tracked_files_are_self_contained() -> None:
    paths = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    for raw in paths.split(b"\0"):
        name = os.fsdecode(raw)
        if not name or name.endswith(SKIP_SUFFIXES):
            continue
        data = (ROOT / name).read_bytes()
        if b"\0" in data:
            continue
        _check(name, data.decode("utf-8", errors="replace"))


@pytest.mark.parametrize(
    "reference",
    [
        "polyglotic" + "-hq",
        "DECISIONS" + " #42",
        "Decisions " + "123",
        "decisions" + ".md",
        "RULES" + " #8",
        "Rules" + ".md",
        "projects/" + "1234-example",
        "projects\\" + "1234-example",
        "Project " + "006",
        "LEAD-" + "VERDICT",
        "HAND" + "OVER.md",
        "the founder, " + "2026-01-01",
        "the user, " + "2026-",
        "Claude's " + "call",
        "Claude’s " + "call",
    ],
)
def test_private_reference_fails_with_location(reference: str) -> None:
    with pytest.raises(pytest.fail.Exception, match=r"example\.md:2"):
        _check("example.md", f"First line\nSee {reference}.")


def test_public_references_are_allowed() -> None:
    _check(
        "example.md",
        "Local rules follow decision 0049, decisions 0001 and 0008, handover notes, and PR #123.",
    )
