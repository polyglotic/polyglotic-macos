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
NUMBERED_TEST = re.compile(r"tests/(?:.*/)?test_\w+_\d{3,}(?:_\d+)*\.py")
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


def test_tracked_files_are_self_contained(root: Path = ROOT) -> None:
    paths = subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
    for raw in paths.split(b"\0"):
        name = os.fsdecode(raw)
        if not name or name.endswith(SKIP_SUFFIXES):
            continue
        if NUMBERED_TEST.fullmatch(name):
            pytest.fail(
                f"{name} needs a descriptive test name instead of a numeric suffix"
            )
        data = (root / name).read_bytes()
        if b"\0" in data:
            continue
        _check(name, data.decode("utf-8", errors="replace"))


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Exercise the real Git index without inheriting the caller's checkout.
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(key, raising=False)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def _track(root: Path, name: str, data: bytes = b"# Example\n") -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    subprocess.run(["git", "add", "-f", "--", name], cwd=root, check=True)


@pytest.mark.parametrize(
    "name",
    [
        "tests/test_search_123.py",
        "tests/ui/test_controls_1234.py",
        "tests/ui/test_controls_1234_320.py",
        "tests/ui/test_controls_1234_42.py",
    ],
)
def test_numbered_test_paths_fail_even_with_clean_contents(
    checkout: Path, name: str
) -> None:
    _track(checkout, name)
    with pytest.raises(pytest.fail.Exception, match=re.escape(name)):
        test_tracked_files_are_self_contained(checkout)


def test_descriptive_test_paths_and_public_numbers_are_allowed(checkout: Path) -> None:
    _track(checkout, "tests/test_search_results.py")
    _track(checkout, "tests/test_round_2.py")
    _track(checkout, "tests/test_http_404_response.py")
    _track(checkout, "tests/audio/test_decode_pcm16.py")
    _track(checkout, "tests/ui/test_render_1080p.py")
    _track(checkout, "docs/decisions/0001-architecture.md")
    _track(checkout, "tests/data/test_sample_1234.json", b"{}")
    _track(checkout, "tests/data/test_sample_1234.bin", b"Project " + b"123")
    _track(checkout, "tests/data/sample.dat", b"\0Project " + b"123")
    test_tracked_files_are_self_contained(checkout)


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
