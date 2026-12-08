"""Every wall-clock budget test carries the `timing` mark (polyglotic-hq
1784), so a shared runner can skip what it can't judge
(`tests/shared_runner.py` where it has landed; `CODEX_CI` before it).

A test function that calls `tests/budget_judge.py`'s wall-clock entry
points - `timed`, `sampled` or `within` - must be marked `timing`: on
itself, on its class, or through its class's or module's `pytestmark`.
The ones unmarked when this guard came are listed in
`tests/timing_marks_baseline.json`; the list only shrinks. A new unmarked
budget test fails, and so does a listed one that is now marked or gone.

python -m tests.test_timing_marks --update   # write the baseline from the tree
"""

from __future__ import annotations

import ast
import json
import sys
from collections.abc import Iterator
from pathlib import Path

TESTS = Path(__file__).resolve().parent
BASELINE = TESTS / "timing_marks_baseline.json"
UPDATE = "python -m tests.test_timing_marks --update"

ENTRY_POINTS = frozenset({"timed", "sampled", "within"})
"""`budget_judge`'s wall-clock entry points (`tests/budget_judge.py`)."""
JUDGE = "tests.budget_judge"


def _is_timing(mark: ast.expr) -> bool:
    """`pytest.mark.timing` (or `mark.timing`), called or not."""
    if isinstance(mark, ast.Call):
        mark = mark.func
    return isinstance(mark, ast.Attribute) and mark.attr == "timing"


def _marks(value: ast.expr) -> list[ast.expr]:
    """A `pytestmark` value's marks: one mark, or a list or tuple of them."""
    if isinstance(value, ast.List | ast.Tuple):
        return list(value.elts)
    return [value]


def _pytestmark_timing(body: list[ast.stmt]) -> bool:
    for node in body:
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets, value = list(node.targets), node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        if not any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets):
            continue
        if value is not None and any(_is_timing(m) for m in _marks(value)):
            return True
    return False


def _aliases(module: ast.Module) -> tuple[set[str], set[str]]:
    """The names the entry points go by in `module` (imported anywhere in
    it, inside functions too), and the names `budget_judge` itself goes by."""
    functions: set[str] = set()
    modules: set[str] = set()
    for node in ast.walk(module):
        if isinstance(node, ast.ImportFrom) and node.module == JUDGE:
            functions |= {
                a.asname or a.name for a in node.names if a.name in ENTRY_POINTS
            }
        elif isinstance(node, ast.ImportFrom) and node.module == "tests":
            modules |= {
                a.asname or a.name for a in node.names if a.name == "budget_judge"
            }
        elif isinstance(node, ast.Import):
            modules |= {a.asname for a in node.names if a.name == JUDGE and a.asname}
    return functions, modules


def _calls_the_judge(test: ast.AST, functions: set[str], modules: set[str]) -> bool:
    for node in ast.walk(test):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in functions:
            return True
        if (
            isinstance(func, ast.Attribute)
            and func.attr in ENTRY_POINTS
            and isinstance(func.value, ast.Name)
            and func.value.id in modules
        ):
            return True
    return False


def _tests(
    module: ast.Module,
) -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef, bool]]:
    """Each test function: its name (`Class::test` in a class), its node, and
    whether its class says `timing` (decorator or `pytestmark`)."""
    for node in module.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if node.name.startswith("test"):
                yield node.name, node, False
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            marked = any(_is_timing(d) for d in node.decorator_list)
            marked = marked or _pytestmark_timing(node.body)
            for each in node.body:
                if isinstance(
                    each, ast.FunctionDef | ast.AsyncFunctionDef
                ) and each.name.startswith("test"):
                    yield f"{node.name}::{each.name}", each, marked


def unmarked_budget_tests(root: Path) -> list[str]:
    """Every test under `root` that calls the judge and isn't marked
    `timing`, as `path::name` with `path` relative to `root`'s parent."""
    found: list[str] = []
    for path in sorted(root.rglob("test_*.py")):
        module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        functions, modules = _aliases(module)
        if not functions and not modules:
            continue
        module_marked = _pytestmark_timing(module.body)
        for name, test, class_marked in _tests(module):
            if module_marked or class_marked:
                continue
            if any(_is_timing(d) for d in test.decorator_list):
                continue
            if _calls_the_judge(test, functions, modules):
                found.append(f"{path.relative_to(root.parent).as_posix()}::{name}")
    return found


def baseline() -> list[str]:
    listed: list[str] = json.loads(BASELINE.read_text(encoding="utf-8"))
    return listed


def test_the_baseline_lists_exactly_todays_unmarked_budget_tests() -> None:
    found = set(unmarked_budget_tests(TESTS))
    listed = set(baseline())
    new = sorted(found - listed)
    stale = sorted(listed - found)
    assert not new, (
        f"budget tests with no `timing` mark: {new}. Mark each "
        "`@pytest.mark.timing` (a test that also checks behaviour may stay "
        f"unmarked only by an explicit baseline change: {UPDATE})"
    )
    assert not stale, (
        f"listed as unmarked but now marked or gone: {stale}. The list only "
        f"shrinks: {UPDATE}"
    )


def test_a_new_unmarked_budget_test_fails(tmp_path: Path) -> None:
    """A tree of fake test modules: only the unmarked one is found -
    marked by decorator, by class, by `pytestmark` (one mark or a list),
    or calling no judge, it isn't."""
    root = tmp_path / "tests"
    root.mkdir()
    (root / "test_unmarked.py").write_text(
        "from tests.budget_judge import sampled, within\n"
        "def test_new_budget(qapp):\n"
        "    within(BUDGET, sampled(qapp, lambda: None))\n"
        "def test_behaviour():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    (root / "test_module_attribute.py").write_text(
        "from tests import budget_judge as judge\n"
        "def test_by_attribute(qapp):\n"
        "    judge.timed(qapp, lambda: None)\n",
        encoding="utf-8",
    )
    (root / "test_decorated.py").write_text(
        "import pytest\n"
        "from tests.budget_judge import within\n"
        "@pytest.mark.timing\n"
        "def test_marked():\n"
        "    within(BUDGET, SAMPLE)\n"
        "@pytest.mark.timing\n"
        "class TestFrames:\n"
        "    def test_in_a_marked_class(self):\n"
        "        within(BUDGET, SAMPLE)\n",
        encoding="utf-8",
    )
    (root / "test_pytestmark.py").write_text(
        "import pytest\n"
        "pytestmark = pytest.mark.timing\n"
        "def test_marked_by_the_module():\n"
        "    from tests.budget_judge import within\n"
        "    within(BUDGET, SAMPLE)\n",
        encoding="utf-8",
    )
    (root / "test_pytestmark_list.py").write_text(
        "import pytest\n"
        "from tests.budget_judge import timed\n"
        "pytestmark = [pytest.mark.skipif(False, reason=''), pytest.mark.timing]\n"
        "def test_marked_in_a_list(qapp):\n"
        "    timed(qapp, lambda: None)\n",
        encoding="utf-8",
    )
    assert unmarked_budget_tests(root) == [
        "tests/test_module_attribute.py::test_by_attribute",
        "tests/test_unmarked.py::test_new_budget",
    ]


def main(argv: list[str]) -> int:
    if argv != ["--update"]:
        print(__doc__)
        return 2
    found = unmarked_budget_tests(TESTS)
    BASELINE.write_text(json.dumps(found, indent=2) + "\n", encoding="utf-8")
    print(f"{BASELINE.name}: {len(found)} unmarked budget tests")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
