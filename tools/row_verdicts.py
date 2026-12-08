"""Per-row verdicts for the 0.2.0 parity rows on one commit (1802).

Prints every row in the row file once, in its order, as ``PASS``, ``FAIL``,
``NO-EVIDENCE``, ``WITHDRAWN`` or ``RETIRED``, followed by the tests (or reason) behind
it, then one count line::

    row 5: FAIL | passed tests/test_a.py::test_one | failed tests/test_a.py::test_two
    row 18: WITHDRAWN | <decision>
    row 43: RETIRED | <reason>
    120 rows: PASS 1, FAIL 1, NO-EVIDENCE 114, WITHDRAWN 1, RETIRED 3

Inputs:

- ``--rows``: the committed row list, ``tools/parity_rows_0_2_0.json``:
  ``{"rows": [1, ..., 120], "withdrawn": {"<row>": "<decision>"}}``.
  Claude signs withdrawals; they live only in that data.
- ``--tests`` (default ``tests``): scanned with ``ast``, not imported, for
  ``@pytest.mark.row(N)`` on test functions, on ``Test*`` classes and in a
  module's ``pytestmark`` (one mark or a list). Every integer argument of a
  ``row`` mark is a row. A mark naming a row not in the row file is an
  error that names the test (exit 2).
- ``--junit``: one or more JUnit XML reports (shell globs are expanded here
  too), joined by ``classname`` (the dotted path from the ``tests``
  directory's parent, plus ``.Class``) and ``name`` (``[...]`` stripped, so
  every parametrized case counts).
- ``--matrix`` and ``--evidence`` (together, optional): 1206's picture half.
  A row then also needs ``tools.parity_evidence.check()`` to report nothing
  for it. Its messages are keyed by their ``row N`` prefix; a message that
  names no row (an invalid index record, a stale producer manifest) counts
  against every row. ``check()`` is used unchanged.

The SHA. Each report must come from ``--commit``: record it as the JUnit
testsuite name when the suite runs::

    uv run pytest --junitxml=build/junit-NAME.xml -o junit_suite_name=$(git rev-parse HEAD)

A report with any other testsuite name is refused (exit 2, naming the file).
The tool also refuses (exit 2) when ``git rev-parse HEAD`` of the checkout
holding ``--tests`` is not ``--commit``, so the marks are read at the same
commit. ``--no-head-check`` skips that check; it is for this tool's own tests,
which scan tmp trees outside any checkout.

The cases a row owes. The files holding row marks are collected with
``python -m pytest --collect-only -q`` in the ``--tests`` checkout (which the
head check pins to ``--commit``), never read from the reports being judged.
Every collected case of a marked test that no report holds is ``absent``, so
a ``-k``-filtered, sharded or affected-tests run cannot make a row PASS.
Collection that fails is refused (exit 2).

Verdicts:

- PASS: at least one marked test, and every marked case passed in at least
  one report and failed in none (with ``--evidence``, and no picture gap).
- FAIL: any marked case failed or errored in any report; a failure beats a
  pass from another report.
- NO-EVIDENCE: no marked test, a marked case only skipped or absent from
  every report, or (tests passing) a picture gap. A skip never makes a pass,
  but skipped in one report and passed in another counts as passed.
- WITHDRAWN: listed in the row file's ``withdrawn`` map.
- RETIRED: a row the signed Settings crosswalk retired
  (``parity_evidence.RETIRED_ROWS``, with its reason). Never PASS and never
  NO-EVIDENCE, whatever its marks; with ``--evidence``, a gap ``check()``
  names for that row (it is still mapped as an as-today requirement) makes it
  FAIL instead.

Exit 0 when every row not withdrawn or retired passes, 1 otherwise, 2 on refused input.

Example::

    uv run python -m tools.row_verdicts --rows tools/parity_rows_0_2_0.json \\
        --commit $(git rev-parse HEAD) --junit build/junit-*.xml
"""

from __future__ import annotations

import argparse
import ast
import glob
import json
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from tools import parity_evidence

ROW_MESSAGE = re.compile(r"^row (\d+)\b")
# check()'s own lines that are not findings: its summary and its work counts.
NOT_A_GAP = re.compile(r"^(rows \d+; incomplete/failed \d+|work: .*)$")


class Refused(Exception):
    """Input that cannot give a verdict on one commit."""


@dataclass(frozen=True)
class Marked:
    """A test function carrying a row mark: its node id and JUnit key."""

    node_id: str
    classname: str
    name: str


def load_rows(path: Path) -> tuple[list[int], dict[int, str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = [int(row) for row in data["rows"]]
        withdrawn = {int(row): str(why) for row, why in data["withdrawn"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Refused(f"cannot read row file {path}: {exc}") from exc
    if len(set(rows)) != len(rows):
        raise Refused(f"row file {path}: a row is listed twice")
    if unknown := sorted(set(withdrawn) - set(rows)):
        raise Refused(f"row file {path}: withdrawn rows not listed: {unknown}")
    return rows, withdrawn


def _row_marks(node: ast.expr) -> list[int]:
    """The rows of a ``pytest.mark.row(...)`` (or ``mark.row(...)``) call."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return []
    owner = node.func.value
    is_mark = (isinstance(owner, ast.Attribute) and owner.attr == "mark") or (
        isinstance(owner, ast.Name) and owner.id == "mark"
    )
    if node.func.attr != "row" or not is_mark:
        return []
    return [
        arg.value
        for arg in node.args
        if isinstance(arg, ast.Constant) and isinstance(arg.value, int)
    ]


def _decorated(decorators: list[ast.expr]) -> list[int]:
    return [row for decorator in decorators for row in _row_marks(decorator)]


def _module_marks(tree: ast.Module) -> list[int]:
    rows: list[int] = []
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            targets, value = statement.targets, statement.value
        elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
            targets, value = [statement.target], statement.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets):
            items = value.elts if isinstance(value, ast.List | ast.Tuple) else [value]
            rows.extend(row for item in items for row in _row_marks(item))
    return rows


def scan(tests: Path) -> dict[int, list[Marked]]:
    """Row -> marked test functions in ``tests``, read with ``ast``."""
    marked: dict[int, list[Marked]] = defaultdict(list)
    base = tests.resolve().parent
    for path in sorted(tests.resolve().rglob("*.py")):
        relative = path.relative_to(base)
        module = ".".join(relative.with_suffix("").parts)
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for classes, name, rows in _tests(tree.body, _module_marks(tree), []):
            test = Marked(
                "::".join([relative.as_posix(), *classes, name]),
                ".".join([module, *classes]),
                name,
            )
            for row in dict.fromkeys(rows):
                marked[row].append(test)
    return marked


def _tests(
    body: list[ast.stmt], inherited: list[int], classes: list[str]
) -> Iterator[tuple[list[str], str, list[int]]]:
    """(classes, function name, rows) for each test function in ``body``."""
    for node in body:
        if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            rows = inherited + _decorated(node.decorator_list)
            yield from _tests(node.body, rows, [*classes, node.name])
        elif isinstance(
            node, ast.FunctionDef | ast.AsyncFunctionDef
        ) and node.name.startswith("test"):
            rows = inherited + _decorated(node.decorator_list)
            yield classes, node.name, rows


def _outcome(case: ElementTree.Element) -> str:
    if case.find("failure") is not None or case.find("error") is not None:
        return "failed"
    if case.find("skipped") is not None:
        return "skipped"
    return "passed"


def read_reports(
    paths: list[Path], commit: str
) -> dict[tuple[str, str], dict[str, list[str]]]:
    """(classname, name without [...]) -> full case name -> outcome per report."""
    cases: dict[tuple[str, str], dict[str, list[str]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for path in paths:
        try:
            root = ElementTree.parse(path).getroot()
        except (OSError, ElementTree.ParseError) as exc:
            raise Refused(f"cannot read JUnit report {path}: {exc}") from exc
        suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
        for suite in suites:
            name = suite.get("name")
            if name != commit:
                raise Refused(
                    f"JUnit report {path} is from {name!r}, not --commit {commit}"
                    " (run pytest with -o junit_suite_name=$(git rev-parse HEAD))"
                )
            for case in suite.iter("testcase"):
                full = case.get("name", "")
                key = (case.get("classname", ""), full.split("[", 1)[0])
                cases[key][full].append(_outcome(case))
    return cases


def collect(tests: Path, marked: dict[int, list[Marked]]) -> dict[str, list[str]]:
    """Marked test function's node id -> the case names pytest collects for it.

    The cases a row owes come from collecting the marked files in the
    ``--tests`` checkout (which ``--commit`` pins), never from the reports
    being judged: a parametrized case no report holds is then absent."""
    base = tests.resolve().parent
    functions = {test.node_id for tests_ in marked.values() for test in tests_}
    files = sorted({node.split("::", 1)[0] for node in functions})
    if not files:
        return {}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q"]
        + ["-p", "no:cacheprovider", "--rootdir", str(base), *files],
        cwd=base,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode not in (0, 5):  # 5: nothing collected
        tail = (done.stdout + done.stderr).strip().splitlines()[-3:]
        raise Refused(
            f"collecting the marked tests failed (pytest exit {done.returncode}): "
            + " / ".join(tail)
        )
    cases: dict[str, list[str]] = defaultdict(list)
    for line in done.stdout.splitlines():
        function = line.split("[", 1)[0]
        if function in functions:
            cases[function].append(function.rsplit("::", 1)[1] + line[len(function) :])
    return cases


def case_status(outcomes: list[str]) -> str:
    """One case across every report: a failure anywhere wins, then a pass."""
    if "failed" in outcomes:
        return "failed"
    if "passed" in outcomes:
        return "passed"
    return "skipped"


def picture_gaps(
    matrix: Path, evidence: Path, commit: str
) -> dict[int | None, list[str]]:
    """1206's ``check()`` messages by row; ``None`` holds those naming no row."""
    try:
        _, messages, _ = parity_evidence.check(matrix, evidence, commit)
    except parity_evidence.InputError as exc:
        raise Refused(f"picture evidence: {exc}") from exc
    gaps: dict[int | None, list[str]] = defaultdict(list)
    for message in messages:
        if NOT_A_GAP.match(message):
            continue
        match = ROW_MESSAGE.match(message)
        gaps[int(match.group(1)) if match else None].append(message)
    return gaps


def verdicts(
    rows: list[int],
    withdrawn: dict[int, str],
    marked: dict[int, list[Marked]],
    cases: dict[tuple[str, str], dict[str, list[str]]],
    gaps: dict[int | None, list[str]] | None,
    collected: dict[str, list[str]] | None = None,
) -> list[tuple[int, str, list[str]]]:
    results = []
    for row in rows:
        if row in withdrawn:
            results.append((row, "WITHDRAWN", [withdrawn[row]]))
            continue
        if row in parity_evidence.RETIRED_ROWS:
            # Only the row's own gaps: an unrelated index fault is not this row's.
            stale = gaps.get(row, []) if gaps is not None else []
            results.append(
                (
                    row,
                    "FAIL" if stale else "RETIRED",
                    [parity_evidence.RETIRED_ROWS[row]]
                    + [f"pictures: {message}" for message in stale],
                )
            )
            continue
        if not marked.get(row):
            results.append((row, "NO-EVIDENCE", ["no marked test"]))
            continue
        evidence: list[tuple[str, str]] = []
        for test in marked[row]:
            found = cases.get((test.classname, test.name), {})
            owed = (collected or {}).get(test.node_id, [])
            if not found and not owed:
                evidence.append(("absent", test.node_id))
            prefix = test.node_id.rsplit("::", 1)[0] + "::"
            for full, outcomes in found.items():
                evidence.append((case_status(outcomes), prefix + full))
            # A collected case that no report holds never ran on this SHA.
            evidence += [
                ("absent", prefix + full) for full in owed if full not in found
            ]
        statuses = [status for status, _ in evidence]
        if "failed" in statuses:
            verdict = "FAIL"
        elif all(status == "passed" for status in statuses):
            verdict = "PASS"
        else:
            verdict = "NO-EVIDENCE"
        details = [f"{status} {node}" for status, node in evidence]
        if gaps is not None:
            missing = gaps.get(row, []) + gaps.get(None, [])
            if missing and verdict == "PASS":
                verdict = "NO-EVIDENCE"
            details += [f"pictures: {message}" for message in missing]
        results.append((row, verdict, details))
    return results


def _junit_paths(patterns: list[str]) -> list[Path]:
    paths: list[Path] = []
    for pattern in patterns:
        matches = sorted(glob.glob(pattern)) if glob.has_magic(pattern) else []
        if glob.has_magic(pattern) and not matches:
            raise Refused(f"no JUnit report matches {pattern}")
        paths.extend(Path(match) for match in matches or [pattern])
    return paths


def _check_head(tests: Path, commit: str) -> None:
    head = subprocess.run(
        ["git", "-C", str(tests), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    found = head.stdout.strip() if head.returncode == 0 else "no git checkout"
    if found != commit:
        raise Refused(
            f"{tests} is at {found}, not --commit {commit}: marks must be read at"
            " the commit the reports ran"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.row_verdicts",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--rows", required=True, type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--junit", required=True, nargs="+", metavar="XML")
    parser.add_argument("--tests", default=Path("tests"), type=Path)
    parser.add_argument("--matrix", type=Path)
    parser.add_argument("--evidence", type=Path)
    parser.add_argument(
        "--no-head-check",
        action="store_true",
        help="tests only: don't require the --tests checkout to be at --commit",
    )
    args = parser.parse_args(argv)
    if (args.matrix is None) != (args.evidence is None):
        parser.error("--matrix and --evidence go together")
    try:
        rows, withdrawn = load_rows(args.rows)
        if not args.no_head_check:
            _check_head(args.tests, args.commit)
        marked = scan(args.tests)
        if unknown := sorted(set(marked) - set(rows)):
            tests = [f"{t.node_id} (row {row})" for row in unknown for t in marked[row]]
            raise Refused(
                "a row mark names a row not in the row file: " + ", ".join(tests)
            )
        collected = collect(args.tests, marked)
        cases = read_reports(_junit_paths(args.junit), args.commit)
        gaps = (
            picture_gaps(args.matrix, args.evidence, args.commit)
            if args.evidence is not None
            else None
        )
    except Refused as exc:
        print(f"row_verdicts: {exc}", file=sys.stderr)
        return 2
    results = verdicts(rows, withdrawn, marked, cases, gaps, collected)
    for row, verdict, details in results:
        print(" | ".join([f"row {row}: {verdict}", *details]))
    counts = {
        name: 0 for name in ("PASS", "FAIL", "NO-EVIDENCE", "WITHDRAWN", "RETIRED")
    }
    for _, verdict, _ in results:
        counts[verdict] += 1
    print(f"{len(results)} rows: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    passed = all(
        verdict in ("PASS", "WITHDRAWN", "RETIRED") for _, verdict, _ in results
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
