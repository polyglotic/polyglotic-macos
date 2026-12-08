"""The one release-writer table every rollback reopen test reads (1782).

A rollback republishes the newest release, so the writer the reopen tests run
must follow `RELEASE-NOTES.md`, and no test may pin a release of its own.
"""

import importlib
import subprocess
from pathlib import Path

import pytest
from tools.settings_corpus import reopen

ROOT = Path(__file__).resolve().parents[2]


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def test_the_newest_release_in_the_notes_has_a_writer(tmp_path: Path) -> None:
    """The newest released version in the real notes has a row, and the reopen
    tests run the newest row; a notes file naming an unknown release fails."""
    writer = reopen.newest_release_writer(ROOT / "RELEASE-NOTES.md")
    assert reopen.RELEASE_WRITERS[writer.version] == writer
    newest = max(reopen.RELEASE_WRITERS.values(), key=lambda w: _version(w.version))
    assert newest.commit == reopen.LAST_RELEASE_REF
    assert _version(newest.version) >= _version(writer.version)

    notes = tmp_path / "RELEASE-NOTES.md"
    notes.write_text(
        "# Release notes\n\n## Unreleased\n\n## 0.1.99 - 2027-01-02\n\n"
        "## 0.1.16 - 2026-12-04\n",
        encoding="utf-8",
    )
    with pytest.raises(LookupError, match=r"0\.1\.99"):
        reopen.newest_release_writer(notes)


REOPEN_TEST_MODULES = (
    "tests.settings.test_reopen_last_release",
    "tests.settings.test_store_interleaving_and_failures",
    "tests.learning.test_reopen_last_release",
)
ACROSS_VERSIONS = "tests.ui.test_settings_across_versions"
REOPEN_MODULES = (*REOPEN_TEST_MODULES, ACROSS_VERSIONS)


def test_every_reopen_test_uses_the_one_table() -> None:
    """Each reopen test takes its release from the tool, with no literal of its own."""
    for name in REOPEN_TEST_MODULES:
        module = importlib.import_module(name)
        ref = getattr(module, "LAST_RELEASE", None) or module.LAST_RELEASE_REF
        assert ref == reopen.LAST_RELEASE_REF, name
    # Its kept test is about 0.1.12's reader, so it names that row of the table.
    across = importlib.import_module(ACROSS_VERSIONS)
    assert reopen.RELEASE_WRITERS["0.1.12"].commit == across.LAST_RELEASE_REF

    old_pins = [f"{q}{ref}{q}" for ref in ("c51062c4a", "29173f36f") for q in "'\""]
    pinned = subprocess.run(
        ["git", "grep", "--untracked", "-n", "-F", *(f"-e{p}" for p in old_pins)]
        + ["--", "tools", *(f"{m.replace('.', '/')}.py" for m in REOPEN_MODULES)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert pinned.returncode == 1, pinned.stdout
