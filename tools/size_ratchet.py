"""Gate growth of already-large Python source files.

Raises are logged. In a ledger with a `tools/size_raises/` folder (2062),
each raise is a file of its own there, so two pull requests that both raise
add two new files and merge without a conflict. The total ceilings are then
measured, not stored: the source at a base revision plus the `by` of each
raise file added since it. The base is HEAD while the source or the raise
files have uncommitted changes, and HEAD's first parent otherwise (in CI,
the pull request's base). Git has already merged the source there, so a
line both branches add counts once and neither branch's raise is lost to
the other's (desk FIX at 828be58e17d5). Outside a git checkout, or at its
first commit, the ceilings are the frozen anchor in `size_total.json` plus
every raise's `by`. Without the folder the older form is used: each raise
rewrites `size_total.json` and is appended to `size_raises.json`.
"""

import argparse
import ast
import json
import re
import subprocess
import uuid
from collections.abc import Sequence
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = PROJECT_ROOT / "src"
BASELINE = PROJECT_ROOT / "tools/size_baseline.json"
RAISES = PROJECT_ROOT / "tools/size_raises.json"
TOTALS = PROJECT_ROOT / "tools/size_total.json"
# Files above 800 lines are costly to understand and are candidates for splitting.
LARGE_FILE_LINES = 800
# A 50-line total allowance avoids noise while preventing indefinite growth.
ALLOWED_GROWTH_LINES = 50
TOP_FILE_COUNT = 10
TOTAL_DIMENSIONS = ("physical_lines", "files")


def raise_dir() -> Path:
    """One file per raise (2062): `size_raises.json`'s name without `.json`.
    Its existence selects that form; the older log stays as the history."""
    return RAISES.with_suffix("")


def per_raise_files() -> bool:
    return raise_dir().is_dir()


def read_raises() -> list[dict[str, object]]:
    """Every logged raise: the older log, then one file per raise by name."""
    logged = json.loads(RAISES.read_text("utf-8")) if RAISES.exists() else []
    if per_raise_files():
        logged += _raise_files()
    return list(logged)


def _git(*args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *args], cwd=PROJECT_ROOT, input=stdin, capture_output=True, check=False
    )


def git_base() -> str | None:
    """The revision the totals are measured from: HEAD while the source or
    the raise files have uncommitted changes, else HEAD's first parent. None
    outside a git checkout of this tree, or when that revision doesn't exist."""
    try:
        prefix = _git("rev-parse", "--show-prefix")
    except OSError:  # no git
        return None
    if prefix.returncode or prefix.stdout.strip():
        return None
    folder = raise_dir().relative_to(PROJECT_ROOT).as_posix()
    changed = _git(
        "status", "--porcelain", "--untracked-files=all", "--", "src", folder
    )
    base = "HEAD" if changed.stdout.strip() else "HEAD^1"
    if _git("rev-parse", "--verify", "-q", f"{base}^{{commit}}").returncode:
        return None
    return base


def _tree_names(base: str, path: str) -> list[str]:
    listed = _git("ls-tree", "-r", "-z", "--name-only", base, "--", path)
    return [name for name in listed.stdout.decode("utf-8").split("\0") if name]


def source_sizes_at(base: str) -> dict[str, int]:
    """`source_sizes()` of the committed tree at `base`."""
    names = [n for n in _tree_names(base, "src") if n.endswith(".py")]
    batch = _git(
        "cat-file",
        "--batch",
        stdin="".join(f"{base}:{name}\n" for name in names).encode("utf-8"),
    ).stdout
    sizes, at = {}, 0
    for name in names:
        header_end = batch.index(b"\n", at)
        size = int(batch[at:header_end].split()[2])
        text = batch[header_end + 1 : header_end + 1 + size].decode("utf-8")
        sizes[name] = len(text.splitlines())
        at = header_end + 1 + size + 1
    return sizes


def _raise_files(names: set[str] | None = None) -> list[dict[str, object]]:
    return [
        json.loads(path.read_text("utf-8"))
        for path in sorted(raise_dir().glob("*.json"))
        if names is None or path.name not in names
    ]


def read_total_ceilings() -> dict[str, int]:
    """The total ceilings. With per-raise files and git: the totals measured
    at `git_base()` plus the `by` of each raise file added since. Otherwise
    `size_total.json`, plus each per-raise file's `by`."""
    base = git_base() if per_raise_files() else None
    if base is not None:
        ceilings = source_totals(source_sizes_at(base))
        folder = raise_dir().relative_to(PROJECT_ROOT).as_posix()
        logged = {Path(name).name for name in _tree_names(base, folder)}
        entries = _raise_files(logged)
    else:
        ceilings = {
            dimension: int(value)
            for dimension, value in json.loads(TOTALS.read_text("utf-8")).items()
        }
        entries = _raise_files() if per_raise_files() else []
    for entry in entries:
        if "dimension" in entry:
            ceilings[str(entry["dimension"])] += int(str(entry["by"]))
    return ceilings


def record_raise(entry: dict[str, object]) -> None:
    """Log one raise: a new file in the folder, or appended to the older log."""
    if per_raise_files():
        slug = re.sub(r"[^a-z0-9]+", "-", str(entry["reason"]).lower())[:40]
        name = f"{entry['date']}-{slug.strip('-')}-{uuid.uuid4().hex[:8]}.json"
        write_json(entry, raise_dir() / name)
        return
    raises = json.loads(RAISES.read_text("utf-8")) if RAISES.exists() else []
    raises.append(entry)
    write_json(raises, RAISES)


def line_counts(path: Path) -> tuple[int, int]:
    """Return physical and code lines, excluding blanks, comments and docstrings."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    physical = len(lines)
    tree = ast.parse(text)
    docstring_lines: set[int] = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if not isinstance(body, list) or not body:
            continue
        first = body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            end_lineno = first.end_lineno or first.lineno
            docstring_lines.update(range(first.lineno, end_lineno + 1))
    comment_lines = {
        number for number, line in enumerate(lines, 1) if line.lstrip().startswith("#")
    }
    blank_lines = {number for number, line in enumerate(lines, 1) if not line.strip()}
    # The release metric deliberately reports each excluded category independently;
    # an interior blank or comment in a docstring belongs to both reported categories.
    code = physical - len(docstring_lines) - len(comment_lines) - len(blank_lines)
    return physical, code


def source_sizes(source_root: Path | None = None) -> dict[str, int]:
    """Return line counts for every Python source file, relative to the project."""
    source_root = source_root or SOURCE_ROOT
    return {
        p.relative_to(PROJECT_ROOT).as_posix(): line_counts(p)[0]
        for p in sorted(source_root.rglob("*.py"))
    }


def read_baseline(path: Path | None = None) -> dict[str, int]:
    return json.loads((path or BASELINE).read_text(encoding="utf-8"))


def source_totals(sizes: dict[str, int]) -> dict[str, int]:
    return {"physical_lines": sum(sizes.values()), "files": len(sizes)}


def write_json(value: object, path: Path) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def warnings(sizes: dict[str, int], baseline: dict[str, int]) -> list[str]:
    messages = []
    for name, lines in sorted(sizes.items()):
        ceiling = baseline.get(name)
        if ceiling is None and lines > LARGE_FILE_LINES:
            messages.append(
                f"{name}: baseline missing, size now {lines}; move code out (see polyglotic-hq 763's SPLIT-PLAN), or record a raise"
            )
        elif (
            ceiling is not None
            and lines > LARGE_FILE_LINES
            and lines > ceiling + ALLOWED_GROWTH_LINES
        ):
            messages.append(
                f"{name}: baseline {ceiling}, size now {lines}; move code out (see polyglotic-hq 763's SPLIT-PLAN), or record a raise"
            )
    return messages


def total_warnings(totals: dict[str, int], ceilings: dict[str, int]) -> list[str]:
    return [
        f"total {dimension}: ceiling {ceilings[dimension]}, now {totals[dimension]}; remove source or record an explicit total raise"
        for dimension in TOTAL_DIMENSIONS
        if totals[dimension] > ceilings[dimension]
    ]


def print_report(
    sizes: dict[str, int], baseline: dict[str, int], total_messages: list[str]
) -> None:
    for message in [*warnings(sizes, baseline), *total_messages]:
        print(f"::error file={message.split(':', 1)[0]}::{message}")
    totals = source_totals(sizes)
    print(
        f"Source totals: {totals['physical_lines']:,} physical lines in {totals['files']:,} files"
    )
    print(f"Top {min(TOP_FILE_COUNT, len(sizes))} Python source files by size:")
    for name, lines in sorted(sizes.items(), key=lambda item: (-item[1], item[0]))[
        :TOP_FILE_COUNT
    ]:
        print(f"{lines:>6}  {name}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--update", action="store_true", help="lower ceilings to current sizes"
    )
    parser.add_argument(
        "--raise",
        dest="raised_file",
        metavar="FILE",
        help="raise FILE's ceiling to its current size",
    )
    parser.add_argument("--reason", help="reviewable reason for --raise")
    parser.add_argument(
        "--raise-total",
        choices=TOTAL_DIMENSIONS,
        help="raise this total to its current value",
    )
    args = parser.parse_args(argv)
    raise_target = args.raised_file or args.raise_total
    if raise_target and not args.reason:
        parser.error("--raise and --raise-total require a non-empty --reason")
    if args.reason and not raise_target:
        parser.error("--reason requires --raise or --raise-total")
    if args.raised_file and args.raise_total:
        parser.error("--raise and --raise-total are mutually exclusive")
    sizes, baseline = source_sizes(), read_baseline()
    totals = source_totals(sizes)
    total_ceilings = read_total_ceilings()
    if args.update:
        total_messages = total_warnings(totals, total_ceilings)
        if total_messages:
            print_report(sizes, baseline, total_messages)
            return 1
        baseline = {
            name: min(lines, baseline.get(name, lines)) for name, lines in sizes.items()
        }
        write_json(baseline, BASELINE)
        lowered = {
            dimension: min(totals[dimension], total_ceilings[dimension])
            for dimension in TOTAL_DIMENSIONS
        }
        if per_raise_files() and git_base() is not None:
            pass  # measured from the base: nothing stored to lower
        elif per_raise_files():
            for dimension in TOTAL_DIMENSIONS:
                if lowered[dimension] < total_ceilings[dimension]:
                    record_raise(
                        {
                            "date": date.today().isoformat(),
                            "dimension": dimension,
                            "by": lowered[dimension] - total_ceilings[dimension],
                            "prior_ceiling": total_ceilings[dimension],
                            "new_ceiling": lowered[dimension],
                            "reason": "--update: the source shrank",
                        }
                    )
        else:
            write_json(lowered, TOTALS)
        total_ceilings = lowered
        print(
            f"Lowered {BASELINE.relative_to(PROJECT_ROOT)} where source files shrank."
        )
    if args.raised_file:
        if args.raised_file not in sizes:
            parser.error(f"unknown source file: {args.raised_file}")
        baseline[args.raised_file] = sizes[args.raised_file]
        write_json(baseline, BASELINE)
        record_raise(
            {
                "date": date.today().isoformat(),
                "file": args.raised_file,
                "new_ceiling": sizes[args.raised_file],
                "reason": args.reason,
            }
        )
        print(
            f"Raised {args.raised_file} to {sizes[args.raised_file]} lines: {args.reason}"
        )
    if args.raise_total:
        prior = total_ceilings[args.raise_total]
        new = totals[args.raise_total]
        if new <= prior:
            parser.error(f"{args.raise_total} is not above its ceiling")
        total_ceilings[args.raise_total] = new
        entry: dict[str, object] = {
            "date": date.today().isoformat(),
            "dimension": args.raise_total,
            "prior_ceiling": prior,
            "new_ceiling": new,
            "reason": args.reason,
        }
        if per_raise_files():
            # The ceiling grows by `by`, whatever else merges beside it.
            entry["by"] = new - prior
        else:
            write_json(total_ceilings, TOTALS)
        record_raise(entry)
        print(f"Raised total {args.raise_total} from {prior} to {new}: {args.reason}")
    total_messages = total_warnings(totals, total_ceilings)
    print_report(sizes, baseline, total_messages)
    if per_raise_files():
        base = git_base()
        print(
            f"Total ceilings: the source at {base} plus the raise files added since"
            if base
            else "Total ceilings: size_total.json plus every raise file"
        )
    return bool(warnings(sizes, baseline) or total_messages)


if __name__ == "__main__":
    raise SystemExit(main())
