"""`tools/size_ledger.py`: a file's ceiling raised by hand, with no log
entry, fails; a logged raise and a new file pass (desk 1865 F1)."""

import json
import subprocess
from pathlib import Path

import pytest

from tools import size_ledger

BEFORE = {"src/pkg/a.py": 1}
AFTER = {"src/pkg/a.py": 3, "src/pkg/new.py": 5}


def test_a_file_ceiling_raised_without_its_log_entry_fails() -> None:
    assert size_ledger.file_ledger_mismatches(BEFORE, AFTER, []) == [
        "src/pkg/a.py: ceiling 1 -> 3 with no size_raises.json entry"
    ]


def test_a_logged_raise_and_a_new_file_pass() -> None:
    raises = [
        {
            "date": "2026-12-04",
            "file": "src/pkg/a.py",
            "new_ceiling": 3,
            "prior_ceiling": 1,
            "reason": "an invented raise",
        }
    ]
    assert size_ledger.file_ledger_mismatches(BEFORE, AFTER, raises) == []


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


def _write(root: Path, baseline: dict[str, int]) -> None:
    (root / "tools").mkdir(exist_ok=True)
    (root / size_ledger.BASELINE).write_text(json.dumps(baseline), encoding="utf-8")
    (root / size_ledger.RAISES).write_text("[]", encoding="utf-8")


def test_the_cli_compares_the_base_commit_with_the_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(tmp_path, "init", "-q")
    _write(tmp_path, {"src/pkg/a.py": 1932, "src/pkg/b.py": 10})
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "commit", "-qm", "base")  # fmt: skip
    base = _git(tmp_path, "rev-parse", "HEAD")
    _write(tmp_path, {"src/pkg/a.py": 1942, "src/pkg/b.py": 10})  # by hand
    assert size_ledger.main(["--base", base], root=tmp_path) == 1
    assert capsys.readouterr().out.splitlines() == [
        "src/pkg/a.py: ceiling 1932 -> 1942 with no size_raises.json entry"
    ]


def _raise(dimension: str, prior: int, new: int) -> dict[str, object]:
    return {
        "date": "2026-12-04",
        "dimension": dimension,
        "new_ceiling": new,
        "prior_ceiling": prior,
        "reason": "an invented raise",
    }


def test_a_raise_that_skips_a_step_breaks_the_chain() -> None:
    raises = [
        _raise("physical_lines", 100, 110),
        _raise("files", 10, 11),
        _raise("physical_lines", 110, 120),
        _raise("physical_lines", 110, 130),  # starts where the first ended
    ]
    assert size_ledger.chain_breaks(raises) == [
        (
            "physical_lines: the raise to 130 starts from 110, but the entry"
            " before it raised to 120"
        )
    ]


@pytest.mark.xfail(
    strict=True,
    reason="the committed log has two breaks (1802-10's PR lists them);"
    " the log is never edited by hand",
)
def test_todays_log_has_an_unbroken_chain() -> None:
    raises = json.loads(
        (size_ledger.ROOT / size_ledger.RAISES).read_text(encoding="utf-8")
    )
    assert size_ledger.chain_breaks(raises) == []


def test_the_cli_fails_only_on_chain_breaks_the_pull_request_adds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A break already in the base's log is not this pull request's; one it
    appends is."""
    old = [_raise("files", 10, 11), _raise("files", 10, 12)]  # broken at base
    _git(tmp_path, "init", "-q")
    _write(tmp_path, {"src/pkg/a.py": 1})
    (tmp_path / size_ledger.RAISES).write_text(json.dumps(old), encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "commit", "-qm", "base")  # fmt: skip
    base = _git(tmp_path, "rev-parse", "HEAD")
    assert size_ledger.main(["--base", base], root=tmp_path) == 0
    capsys.readouterr()
    new = [*old, _raise("files", 11, 13)]  # the entry before it raised to 12
    (tmp_path / size_ledger.RAISES).write_text(json.dumps(new), encoding="utf-8")
    assert size_ledger.main(["--base", base], root=tmp_path) == 1
    assert capsys.readouterr().out.splitlines() == [
        "files: the raise to 13 starts from 11, but the entry before it raised to 12"
    ]


def test_a_raise_logged_as_a_file_of_its_own_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2062's per-raise form: `size_ratchet.py --raise` writes the raise to
    `tools/size_raises/`, not the older log, and the ledger reads it there."""
    _git(tmp_path, "init", "-q")
    _write(tmp_path, {"src/pkg/a.py": 1932})
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "commit", "-qm", "base")  # fmt: skip
    base = _git(tmp_path, "rev-parse", "HEAD")
    _write(tmp_path, {"src/pkg/a.py": 1942})
    folder = tmp_path / size_ledger.RAISE_DIR
    folder.mkdir()
    (folder / "2026-12-05-a-raise-0123abcd.json").write_text(
        json.dumps(
            {
                "date": "2026-12-05",
                "file": "src/pkg/a.py",
                "new_ceiling": 1942,
                "reason": "an invented raise",
            }
        ),
        encoding="utf-8",
    )
    (folder / "README.md").write_text("not a raise", encoding="utf-8")
    assert size_ledger.main(["--base", base], root=tmp_path) == 0, capsys.readouterr()
