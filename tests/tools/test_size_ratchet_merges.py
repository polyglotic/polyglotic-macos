"""Two raising pull requests merge without a conflict.

The ratchet's ledger keeps one file per raise in `tools/size_raises/`. In a
git checkout the total ceiling is the source measured at the base revision
plus the `by` of each raise file added since; without one it is the anchor
in `tools/size_total.json` plus each raise's `by`. Each test runs a byte-for-byte copy
of `tools/size_ratchet.py` on a
tree of its own (the tool works on the tree above its file), as
`test_size_raises_log.py` does.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from tests.tools.git_repo import GIT, isolate_git

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _isolate_ratchet_git(monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_git(monkeypatch)


def write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", "utf-8")


def ledger(root: Path, *, physical_lines: int = 1) -> None:
    """A tree with the ratchet, one source file, and an opted-in ledger."""
    (root / "tools/size_raises").mkdir(parents=True)
    shutil.copyfile(ROOT / "tools/size_ratchet.py", root / "tools/size_ratchet.py")
    (root / "tools/size_raises/README.md").write_text("one file per raise\n")
    (root / "src/pkg").mkdir(parents=True)
    (root / "src/pkg/a.py").write_text("a = 1\n", encoding="utf-8")
    write(root / "tools/size_baseline.json", {})
    write(
        root / "tools/size_total.json", {"files": 1, "physical_lines": physical_lines}
    )
    write(
        root / "tools/size_raises.json",
        [
            {
                "date": "2026-12-01",
                "dimension": d,
                "new_ceiling": ceiling,
                "reason": "x",
            }
            for d, ceiling in (("files", 1), ("physical_lines", physical_lines))
        ],
    )


def ratchet(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", "-B", "tools/size_ratchet.py", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*GIT, *args], cwd=root, capture_output=True, text=True, check=False
    )


def raise_both(root: Path, reason: str) -> None:
    for dimension in ("physical_lines", "files"):
        ran = ratchet(root, "--raise-total", dimension, "--reason", reason)
        assert f"Raised total {dimension}" in ran.stdout, ran.stdout + ran.stderr


def merge_two(root: Path, *, shared_import: bool) -> None:
    """Commit the tree as `base`; branch `one` adds a 2-line `b.py` and `two`
    a 3-line `c.py`, each raising both totals with a reason and passing
    alone; then both merge into `base` without a conflict. With
    `shared_import`, both branches also add the same import to `a.py`."""
    assert git(root, "init", "-q", "--template=", "-b", "base").returncode == 0
    # The tool reads only source and per-raise files from Git. The script
    # and fallback ledger stay on disk across both branch switches.
    assert git(root, "add", "src", "tools/size_raises").returncode == 0
    assert git(root, "commit", "-q", "-m", "base").returncode == 0
    assert ratchet(root).returncode == 0

    for branch, name, lines in (("one", "b.py", 2), ("two", "c.py", 3)):
        assert git(root, "switch", "-q", "-c", branch, "base").returncode == 0
        if shared_import:
            a = root / "src/pkg/a.py"
            a.write_text("import os\n" + a.read_text("utf-8"), "utf-8")
        (root / "src/pkg" / name).write_text("x = 1\n" * lines, "utf-8")
        raise_both(root, f"pull request {branch}")
        alone = ratchet(root)
        assert alone.returncode == 0, alone.stdout
        assert git(root, "add", "src", "tools/size_raises").returncode == 0
        assert git(root, "commit", "-q", "-m", branch).returncode == 0

    assert git(root, "switch", "-q", "base").returncode == 0
    assert git(root, "merge", "-q", "--no-edit", "one").returncode == 0
    merged = git(root, "merge", "--no-edit", "two")
    assert merged.returncode == 0, merged.stdout + merged.stderr
    conflicts = git(root, "diff", "--name-only", "--diff-filter=U")
    assert conflicts.returncode == 0, conflicts.stderr
    assert conflicts.stdout == ""


def test_two_raising_pull_requests_merge_and_unexplained_growth_still_fails(
    tmp_path: Path,
) -> None:
    ledger(tmp_path)
    merge_two(tmp_path, shared_import=False)

    # Both raises are in force: 1 + 2 + 3 lines in 3 files.
    passed = ratchet(tmp_path)
    assert passed.returncode == 0, passed.stdout
    assert "6 physical lines in 3 files" in passed.stdout

    (tmp_path / "src/pkg/d.py").write_text("unexplained = 1\n", "utf-8")
    failed = ratchet(tmp_path)
    assert failed.returncode == 1
    assert "total physical_lines: ceiling 6, now 7" in failed.stdout
    assert "total files: ceiling 3, now 4" in failed.stdout


def test_update_lowers_the_total_with_a_file_of_its_own(tmp_path: Path) -> None:
    ledger(tmp_path)
    (tmp_path / "src/pkg/b.py").write_text("b = 1\nc = 2\n", "utf-8")
    raise_both(tmp_path, "grow")
    anchor = (tmp_path / "tools/size_total.json").read_bytes()
    (tmp_path / "src/pkg/b.py").unlink()

    assert ratchet(tmp_path, "--update").returncode == 0

    assert (tmp_path / "tools/size_total.json").read_bytes() == anchor
    lowered = [
        json.loads(p.read_text("utf-8"))
        for p in (tmp_path / "tools/size_raises").glob("*.json")
        if "--update" in p.read_text("utf-8")
    ]
    assert sorted((e["dimension"], e["by"]) for e in lowered) == [
        ("files", -1),
        ("physical_lines", -2),
    ]
    (tmp_path / "src/pkg/b.py").write_text("b = 1\n", "utf-8")
    assert ratchet(tmp_path).returncode == 1  # the lowered ceiling holds


def test_a_file_raise_is_logged_in_a_file_of_its_own(tmp_path: Path) -> None:
    ledger(tmp_path)
    big = tmp_path / "src/pkg/big.py"
    big.write_text("x = 1\n" * 900, "utf-8")
    write(tmp_path / "tools/size_baseline.json", {"src/pkg/big.py": 800})
    write(tmp_path / "tools/size_total.json", {"files": 2, "physical_lines": 901})
    log = (tmp_path / "tools/size_raises.json").read_bytes()

    ran = ratchet(tmp_path, "--raise", "src/pkg/big.py", "--reason", "a seam")

    assert ran.returncode == 0, ran.stdout
    baseline = json.loads((tmp_path / "tools/size_baseline.json").read_text())
    assert baseline == {"src/pkg/big.py": 900}
    assert (tmp_path / "tools/size_raises.json").read_bytes() == log
    [entry] = [
        json.loads(p.read_text("utf-8"))
        for p in (tmp_path / "tools/size_raises").glob("*.json")
    ]
    assert entry == {
        "date": entry["date"],
        "file": "src/pkg/big.py",
        "new_ceiling": 900,
        "reason": "a seam",
    }


def test_every_raise_file_in_the_repository_is_complete() -> None:
    """Each per-raise file names its reason and what it raised; a total's
    `by` is its step from `prior_ceiling` to `new_ceiling`."""
    problems = []
    for path in sorted((ROOT / "tools/size_raises").glob("*.json")):
        entry = json.loads(path.read_text("utf-8"))
        if not str(entry.get("reason", "")).strip() or "date" not in entry:
            problems.append(f"{path.name}: no reason or date")
        elif "dimension" in entry:
            step = entry["new_ceiling"] - entry["prior_ceiling"]
            if entry.get("by") != step:
                problems.append(f"{path.name}: by {entry.get('by')} != {step}")
        elif "file" not in entry or "new_ceiling" not in entry:
            problems.append(f"{path.name}: names neither a total nor a file")
    assert problems == []


def test_shared_import_leaves_no_unexplained_headroom(tmp_path: Path) -> None:
    """Both pull requests add the same import; Git keeps it once, so the
    merged tree's 7 lines pass and the next unexplained line fails (desk
    FIX at 828be58e17d5)."""
    ledger(tmp_path)
    merge_two(tmp_path, shared_import=True)
    passed = ratchet(tmp_path)
    assert passed.returncode == 0, passed.stdout
    assert "7 physical lines in 3 files" in passed.stdout
    with (tmp_path / "src/pkg/b.py").open("a", encoding="utf-8") as source:
        source.write("unexplained = 1\n")
    failed = ratchet(tmp_path)
    assert failed.returncode == 1, failed.stdout
    assert "total physical_lines: ceiling 7, now 8" in failed.stdout


def test_two_raises_from_spare_capacity_cover_both_changes(tmp_path: Path) -> None:
    """The base's ceiling (2) is above its source (1 line). Each pull request
    raises to its own measure; after the merge all 6 explained lines pass
    (desk FIX at 828be58e17d5)."""
    ledger(tmp_path, physical_lines=2)
    merge_two(tmp_path, shared_import=False)
    passed = ratchet(tmp_path)
    assert passed.returncode == 0, passed.stdout
    assert "6 physical lines in 3 files" in passed.stdout
