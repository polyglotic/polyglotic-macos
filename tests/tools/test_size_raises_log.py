"""The total ceilings and their raise log agree (1850 L3, the half outside
`tools/size_ratchet.py`).

`size_ratchet.py` compares the source only against `tools/size_total.json`,
so a ceiling edited there by hand, with no entry in `tools/size_raises.json`,
would pass the guard. Here each total's ceiling must equal the newest logged
raise for that dimension (`new_ceiling`; the log is append-only, so newest
is last). When two raising pull requests are merged and the ledgers
regenerated, this checks the regeneration.

Known, not edited here (open pull requests append to the log): the two raises
1671 logged on 2026-12-04 give `prior_ceiling` 446 (files) and 167720
(physical_lines), where the entries before them end at 447 and 167812. This
test does not check that chain.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def ledger_mismatches(root: Path) -> list[str]:
    """Each total whose ceiling is not its newest logged raise."""
    ceilings = json.loads((root / "tools/size_total.json").read_text("utf-8"))
    raises = json.loads((root / "tools/size_raises.json").read_text("utf-8"))
    newest: dict[str, int] = {}
    for entry in raises:
        if "dimension" in entry:
            newest[entry["dimension"]] = entry["new_ceiling"]
    return [
        f"total {dimension}: ceiling {ceiling} in size_total.json, newest logged"
        f" raise {newest.get(dimension)} in size_raises.json"
        for dimension, ceiling in sorted(ceilings.items())
        if newest.get(dimension) != ceiling
    ]


def test_each_ceiling_is_its_newest_logged_raise() -> None:
    assert ledger_mismatches(ROOT) == []


def write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def test_a_raise_through_the_tool_keeps_them_equal(tmp_path: Path) -> None:
    # size_ratchet.py takes no root argument; it works on the tree above its
    # own file. A byte-for-byte copy in a tmp tree is that tool on that tree.
    (tmp_path / "tools").mkdir()
    shutil.copyfile(ROOT / "tools/size_ratchet.py", tmp_path / "tools/size_ratchet.py")
    (tmp_path / "src/pkg").mkdir(parents=True)
    (tmp_path / "src/pkg/a.py").write_text("a = 1\n", encoding="utf-8")
    write(tmp_path / "tools/size_baseline.json", {})
    write(tmp_path / "tools/size_total.json", {"files": 1, "physical_lines": 1})
    write(
        tmp_path / "tools/size_raises.json",
        [
            {"date": "2026-12-01", "dimension": dimension, "new_ceiling": 1}
            for dimension in ("files", "physical_lines")
        ],
    )
    assert ledger_mismatches(tmp_path) == []
    (tmp_path / "src/pkg/b.py").write_text("b = 2\nc = 3\n", encoding="utf-8")

    for dimension in ("files", "physical_lines"):
        ran = subprocess.run(
            [sys.executable, "-I", "tools/size_ratchet.py", "--raise-total"]
            + [dimension, "--reason", f"test: raise {dimension}"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )
        assert f"Raised total {dimension}" in ran.stdout, ran.stdout + ran.stderr

    assert ran.returncode == 0, ran.stdout
    assert json.loads((tmp_path / "tools/size_total.json").read_text("utf-8")) == {
        "files": 2,
        "physical_lines": 3,
    }
    assert ledger_mismatches(tmp_path) == []

    # The same check names a ceiling raised by hand, without its log entry.
    write(tmp_path / "tools/size_total.json", {"files": 3, "physical_lines": 3})
    assert ledger_mismatches(tmp_path) == [
        (
            "total files: ceiling 3 in size_total.json, newest logged raise 2 in"
            " size_raises.json"
        )
    ]
