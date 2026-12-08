"""The size ledger holds: a file's ceiling in `tools/size_baseline.json` rises
only with a logged raise for it (desk 1865 F1): an entry in the older
`tools/size_raises.json`, or a file of its own in `tools/size_raises/`
(2062's per-raise form). The chain below is the older log's only.

`size_ratchet.py` reads one tree, so a ceiling raised by hand there looks
like any other; this compares a pull request's base with its head. A file
the base has no ceiling for is new (`--update` sets it), not a raise.

It also checks the raise log's chain (desk 1865 F2): for each file or
total dimension, in log order, a raise's `prior_ceiling` is the
`new_ceiling` of the entry before it. Breaks already in the base's log are
not the pull request's: only the ones it adds fail.

    python -m tools.size_ledger --base SHA

Standard library only: CI runs it before anything is installed.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BASELINE = "tools/size_baseline.json"
RAISES = "tools/size_raises.json"
RAISE_DIR = "tools/size_raises"


def file_ledger_mismatches(
    before: Mapping[str, int],
    after: Mapping[str, int],
    raises: Sequence[Mapping[str, Any]],
) -> list[str]:
    """One line per file whose ceiling rose from `before` to `after` with no
    log entry naming that file at its new ceiling."""
    logged = {
        (entry.get("file"), entry.get("new_ceiling"))
        for entry in raises
        if entry.get("file")
    }
    return [
        f"{name}: ceiling {before[name]} -> {ceiling} with no size_raises.json entry"
        for name, ceiling in sorted(after.items())
        if name in before and ceiling > before[name] and (name, ceiling) not in logged
    ]


def chain_breaks(raises: Sequence[Mapping[str, Any]]) -> list[str]:
    """One line per raise whose `prior_ceiling` isn't the `new_ceiling` of
    the entry before it for the same file or dimension. A key's first entry,
    and an entry with no `prior_ceiling` (`--raise` writes none), is taken
    as it is."""
    last: dict[str, int] = {}
    breaks = []
    for entry in raises:
        key = entry.get("file") or entry.get("dimension")
        prior, new = entry.get("prior_ceiling"), entry.get("new_ceiling")
        if not isinstance(key, str) or not isinstance(new, int):
            continue
        if prior is not None and key in last and prior != last[key]:
            breaks.append(
                f"{key}: the raise to {new} starts from {prior}, but the entry"
                f" before it raised to {last[key]}"
            )
        last[key] = new
    return breaks


def _at_base(root: Path, base: str, path: str) -> Any:
    shown = subprocess.run(
        ["git", "show", f"{base}:{path}"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if shown.returncode != 0:
        raise SystemExit(f"size_ledger: can't read {path} at {base}: "
                         f"{shown.stderr.strip()}")  # fmt: skip
    return json.loads(shown.stdout)


def _raise_files(root: Path) -> list[Any]:
    """The per-raise files (2062). Each records its own raise, measured on
    its own branch, so they form no chain: only the older log is chained."""
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted((root / RAISE_DIR).glob("*.json"))
    ]


def main(argv: Sequence[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", required=True, help="the pull request's base SHA")
    args = parser.parse_args(argv)
    before = _at_base(root, args.base, BASELINE)
    after = json.loads((root / BASELINE).read_text(encoding="utf-8"))
    raises = json.loads((root / RAISES).read_text(encoding="utf-8"))
    old_breaks = set(chain_breaks(_at_base(root, args.base, RAISES)))
    logged = [*raises, *_raise_files(root)]
    mismatches = file_ledger_mismatches(before, after, logged) + [
        line for line in chain_breaks(raises) if line not in old_breaks
    ]
    for line in mismatches:
        print(line)
    if not mismatches:
        print(
            f"size ledger: every ceiling raised since {args.base[:12]} is logged,"
            " and the log's new raises start where the ones before them ended"
        )
    return 1 if mismatches else 0


if __name__ == "__main__":
    sys.exit(main())
