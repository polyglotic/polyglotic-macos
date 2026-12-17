"""Wall-clock budgets run in the timing lane. Judge policy stays functional."""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator
from pathlib import Path

TESTS = Path(__file__).resolve().parent
CLOCKS = {
    "perf_counter",
    "perf_counter_ns",
    "monotonic",
    "monotonic_ns",
    "process_time",
}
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


def _imports(module: ast.Module) -> dict[str, str]:
    names = {}
    for node in ast.walk(module):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    names[alias.asname] = alias.name
    return names


def _name(call: ast.Call, imports: dict[str, str]) -> str:
    name, dot, attr = ast.unparse(call.func).partition(".")
    return imports.get(name, name) + dot + attr


def _elapsed(node: ast.AST, imports: dict[str, str]) -> bool:
    return (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Sub)
        and isinstance(node.left, ast.Call)
        and _name(node.left, imports).removeprefix("time.") in CLOCKS
    )


def _durations(body: ast.AST, imports: dict[str, str]) -> set[str]:
    """Track named stopwatch readings even when scaled to milliseconds."""
    names: set[str] = set()
    for node in ast.walk(body):
        if not isinstance(node, ast.Assign | ast.AnnAssign) or node.value is None:
            continue
        if any(_elapsed(part, imports) for part in ast.walk(node.value)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(t.id for t in targets if isinstance(t, ast.Name))
    return names


def _ceiling(
    check: ast.Compare,
    helpers: dict[str, ast.FunctionDef],
    imports: dict[str, str],
    durations: set[str],
) -> bool:
    """Common manual budgets, excluding polling deadlines and two-sided pacing checks."""
    if len(check.ops) != 1 or not isinstance(check.ops[0], ast.Lt | ast.LtE | ast.Gt):
        return False
    # A deadline (clock() < deadline) bounds a wait for correctness. A
    # stopwatch (clock() - start < limit) gates measured performance.
    left = check.left
    if any(_elapsed(node, imports) for node in ast.walk(left)):
        return True
    if isinstance(left, ast.Name):
        return left.id in durations or left.id.startswith(
            ("elapsed", "took", "overhead", "write_overhead")
        )
    if isinstance(left, ast.Call):
        return ast.unparse(left.func) in {
            *helpers,
            "median",
            "statistics.median",
            "max",
        }
    return False


def _budget(
    test: ast.AST,
    helpers: dict[str, ast.FunctionDef],
    imports: dict[str, str],
    fake_clock: bool,
) -> bool | None:
    """True for measurements, False for synthetic judge tests, None otherwise."""
    pending = [test]
    seen = set()
    judged = fixed = elapsed = ceiling = False
    while pending:
        body = pending.pop()
        if body in seen:
            continue
        seen.add(body)
        durations = _durations(body, imports)
        for node in ast.walk(body):
            if isinstance(node, ast.Call):
                name = _name(node, imports)
                if name in helpers:
                    pending.append(helpers[name])
                if name in {f"{JUDGE}.timed", f"{JUDGE}.sampled"}:
                    if not fake_clock:
                        return True
                    judged = True
                if name == f"{JUDGE}.within":
                    judged = True
                if name == f"{JUDGE}.Sampled" and node.args:
                    runs = node.args[0]
                    # Policy tests feed literal runs or repeat a supplied value.
                    if isinstance(runs, ast.BinOp) and isinstance(runs.op, ast.Mult):
                        fixed |= isinstance(runs.left, ast.Tuple) and all(
                            isinstance(n, ast.Constant | ast.Name)
                            for n in runs.left.elts
                        )
                    elif isinstance(runs, ast.Tuple):
                        fixed |= all(isinstance(n, ast.Constant) for n in runs.elts)
            elapsed |= _elapsed(node, imports)
            if isinstance(node, ast.Assert) and isinstance(node.test, ast.Compare):
                ceiling |= _ceiling(node.test, helpers, imports, durations)
    if elapsed and ceiling:
        return True
    return not (fixed or fake_clock) if judged else None


def _fake_judge_clock(module: ast.Module, imports: dict[str, str]) -> bool:
    """An autouse fixture can replace the judge's clock for every sample."""
    for fixture in module.body:
        if not isinstance(fixture, ast.FunctionDef) or not any(
            isinstance(d, ast.Call)
            and _name(d, imports) == "pytest.fixture"
            and any(
                k.arg == "autouse" and ast.unparse(k.value) == "True"
                for k in d.keywords
            )
            for d in fixture.decorator_list
        ):
            continue
        for call in ast.walk(fixture):
            match call:
                case ast.Call(
                    func=ast.Attribute(attr="setattr"),
                    args=[
                        ast.Name(id=target),
                        ast.Constant(value="time"),
                        ast.Call() as clock,
                    ],
                ) if (
                    imports.get(target) == JUDGE
                    and _name(clock, imports) == "tests.fakes.BudgetClock"
                ):
                    return True
    return False


def misclassified(sources: Iterable[tuple[str, str]]) -> list[str]:
    found = []
    for name_in_repo, source in sources:
        if not any(word in source for word in (*CLOCKS, "budget_judge")):
            continue
        module = ast.parse(source, filename=name_in_repo)
        imports = _imports(module)
        helpers = {
            n.name: n
            for n in module.body
            if isinstance(n, ast.FunctionDef) and not n.name.startswith("test")
        }
        module_marked = _pytestmark_timing(module.body)
        fake_clock = _fake_judge_clock(module, imports)
        for name, test, class_marked in _tests(module):
            marked = (
                module_marked
                or class_marked
                or any(_is_timing(d) for d in test.decorator_list)
            )
            budget = _budget(test, helpers, imports, fake_clock)
            if budget is not None and budget != marked:
                found.append(f"{name_in_repo}::{name}")
    return found


def test_every_wall_clock_budget_is_marked() -> None:
    sources = (
        (path.relative_to(TESTS.parent).as_posix(), path.read_text(encoding="utf-8"))
        for path in sorted(TESTS.rglob("test_*.py"))
    )
    assert misclassified(sources) == []


def test_a_new_unmarked_budget_test_fails() -> None:
    """Allow marks inherited from the module or class and imports inside tests."""
    sources = {
        "tests/test_unmarked.py": (
            "from tests.budget_judge import sampled, within\n"
            "def test_new_budget(qapp):\n"
            "    within(BUDGET, sampled(qapp, lambda: None))\n"
            "def test_behaviour():\n"
            "    assert True\n"
        ),
        "tests/test_module_attribute.py": (
            "from tests import budget_judge as judge\n"
            "def test_by_attribute(qapp):\n"
            "    judge.timed(qapp, lambda: None)\n"
        ),
        "tests/test_decorated.py": (
            "import pytest\n"
            "from tests.budget_judge import within\n"
            "@pytest.mark.timing\n"
            "def test_marked():\n"
            "    within(BUDGET, SAMPLE)\n"
            "@pytest.mark.timing\n"
            "class TestFrames:\n"
            "    def test_in_a_marked_class(self):\n"
            "        within(BUDGET, SAMPLE)\n"
        ),
        "tests/test_pytestmark.py": (
            "import pytest\n"
            "pytestmark = pytest.mark.timing\n"
            "def test_marked_by_the_module():\n"
            "    from tests.budget_judge import within\n"
            "    within(BUDGET, SAMPLE)\n"
        ),
        "tests/test_pytestmark_list.py": (
            "import pytest\n"
            "from tests.budget_judge import timed\n"
            "pytestmark = [pytest.mark.skipif(False, reason=''), pytest.mark.timing]\n"
            "def test_marked_in_a_list(qapp):\n"
            "    timed(qapp, lambda: None)\n"
        ),
    }
    assert misclassified(sorted(sources.items())) == [
        "tests/test_module_attribute.py::test_by_attribute",
        "tests/test_unmarked.py::test_new_budget",
    ]


def test_helpers_fixed_samples_and_deadlines() -> None:
    sources = {
        "tests/test_checks.py": (
            """import pytest
import tests.budget_judge as judge
from tests.budget_judge import within as enforce, Sampled as Runs
from time import monotonic as clock, perf_counter

def measure():
    enforce(BUDGET, take)

def test_indirect():
    measure()

def seconds():
    start = clock()
    work()
    return clock() - start

def test_ratio():
    overhead = seconds() / seconds() - 1
    assert overhead < 0.1

def test_stopwatch():
    start = perf_counter()
    work()
    assert perf_counter() - start < 0.01

def test_direct_monotonic():
    import time
    started = time.monotonic()
    work()
    assert time.monotonic() - started < 0.01

def test_alias():
    started = clock()
    work()
    assert (clock() - started) * 1000 <= 10

def test_stored_duration():
    started = clock()
    work()
    paint_ms = (clock() - started) * 1000
    assert paint_ms < 16

def test_annotated_duration():
    started = perf_counter()
    work()
    opened: float = perf_counter() - started
    assert opened <= 0.05

def test_configured_timeout():
    deadline = clock() + timeout
    stop()
    assert clock() < deadline

def test_deadline():
    deadline = clock() + 3
    while waiting():
        assert clock() < deadline

def test_fixed():
    enforce(BUDGET, lambda: Runs((60.0,)))

@pytest.mark.timing
def test_misplaced_policy():
    judge.within(BUDGET, lambda: judge.Sampled((60.0,)))

def test_real():
    enforce(BUDGET, lambda: Runs((seconds(),)))
"""
        ),
    }
    assert misclassified(sorted(sources.items())) == [
        "tests/test_checks.py::test_indirect",
        "tests/test_checks.py::test_ratio",
        "tests/test_checks.py::test_stopwatch",
        "tests/test_checks.py::test_direct_monotonic",
        "tests/test_checks.py::test_alias",
        "tests/test_checks.py::test_stored_duration",
        "tests/test_checks.py::test_annotated_duration",
        "tests/test_checks.py::test_misplaced_policy",
        "tests/test_checks.py::test_real",
    ]


def test_a_fake_judge_clock_does_not_exempt_manual_stopwatches() -> None:
    sources = {
        "tests/test_policy.py": (
            """import pytest
import time
from tests import budget_judge
from tests.fakes import BudgetClock

@pytest.fixture(autouse=True)
def fake_time(monkeypatch):
    monkeypatch.setattr(budget_judge, "time", BudgetClock())

def test_policy():
    budget_judge.sampled(qapp, actions)

def test_manual():
    started = time.monotonic()
    work()
    assert time.monotonic() - started < 1
"""
        ),
    }
    assert misclassified(sorted(sources.items())) == [
        "tests/test_policy.py::test_manual"
    ]
