"""The patch guard (859's S3): a patch on a facade that its code no longer reads fails.

`monkeypatch.setattr(main, "X", fake)` works today because `main`'s own code
looks `X` up in `main`'s globals. Once the code that reads `X` moves to
another module, the patch still "succeeds" but changes nothing, and the test
goes on passing without testing anything. So on every app module
(`polyglotic_desktop` and below; 859 began with the fourteen split modules,
`tools.facades.SPLITS`), a patch fails when the module's own source never
reads the name and the value belongs to another module (defined there, or
imported from there); the failure names the owner to patch instead.

The patches that did this when the guard widened (1722 F4) are listed in
`patch_baseline.json` with the tests that make them, and pass; the list
only shrinks. Rewrite it after fixing one:

    uv run python -m tests.facades.patch_guard
"""

from __future__ import annotations

import ast
import json
from collections.abc import Callable, Collection, Container, Iterator
from functools import cache
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from tools.facades import export_owner

APP = "polyglotic_desktop"
TESTS = Path(__file__).parents[1]
SOURCE = TESTS.parent / "src" / APP
BASELINE = Path(__file__).with_name("patch_baseline.json")
COMMAND = "uv run python -m tests.facades.patch_guard"


class AppModules:
    """Every app module by name, loaded or not, real or a test's own:
    `polyglotic_desktop` and everything below it."""

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and (name == APP or name.startswith(f"{APP}."))


APP_MODULES = AppModules()


class FacadePatch(AssertionError):
    """A patch on a facade that the facade's own code doesn't read."""


@cache
def _reads(filename: str) -> frozenset[str]:
    """Names the module's own code reads (not its import lines)."""
    tree = ast.parse(Path(filename).read_bytes(), filename=filename)
    return frozenset(
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    )


def problem(module: ModuleType, name: str, guarded: Container[str]) -> str | None:
    """Why patching `module.name` would be a facade patch, or None."""
    if module.__name__ not in guarded or not hasattr(module, name):
        return None
    filename = getattr(module, "__file__", None)
    if not filename or not filename.endswith(".py"):
        return None
    if name in _reads(filename):
        return None
    owner = export_owner(module, name, getattr(module, name))
    if owner.module == module.__name__:
        return None
    return (
        f"{module.__name__}.{name} is a re-export its own code doesn't read:"
        f" patch {owner.path} instead"
    )


def guard(
    guarded: Container[str], allowed: Collection[str] = frozenset()
) -> Callable[..., Any]:
    """A replacement for `MonkeyPatch.setattr` that checks `guarded` modules,
    letting the `allowed` patches (`module.name`) through."""
    original = pytest.MonkeyPatch.setattr

    def check(module: ModuleType, name: str) -> None:
        reason = problem(module, name, guarded)
        if reason and f"{module.__name__}.{name}" not in allowed:
            raise FacadePatch(reason)

    def setattr(
        self: pytest.MonkeyPatch, target: object, *args: Any, **kwargs: Any
    ) -> Any:
        if isinstance(target, str):
            if "." in target:
                module_name, _, name = target.rpartition(".")
                try:
                    module: object = import_module(module_name)
                except ImportError:
                    module = None
                if isinstance(module, ModuleType):
                    check(module, name)
        elif isinstance(target, ModuleType) and args and isinstance(args[0], str):
            check(target, args[0])
        return original(self, target, *args, **kwargs)

    setattr.__wrapped__ = original  # type: ignore[attr-defined]
    return setattr


def app_modules() -> frozenset[str]:
    """The app's modules, by their files under `src/`."""
    found = set()
    for path in SOURCE.rglob("*.py"):
        parts = path.relative_to(SOURCE.parent).with_suffix("").parts
        found.add(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    return frozenset(found)


def patch_sites(
    modules: Collection[str], tests: Path = TESTS
) -> Iterator[tuple[str, str, str, str]]:
    """(test file, test, module, name) for each `monkeypatch.setattr` on one
    of `modules`, by alias (`setattr(main, "X", ...)`) or by string; the
    test is the function (or fixture) the call is in, or "" at the top."""
    for path in sorted(tests.rglob("*.py")):
        tree = ast.parse(path.read_bytes(), filename=str(path))
        aliases: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for item in node.names:
                    if item.name in modules:
                        aliases[item.asname or item.name] = item.name
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                for item in node.names:
                    if f"{node.module}.{item.name}" in modules:
                        aliases[item.asname or item.name] = f"{node.module}.{item.name}"
        where = path.relative_to(tests).as_posix()
        for test, node in _calls(tree, ""):
            if not (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "setattr"
                and node.args
            ):
                continue
            first = node.args[0]
            if (
                isinstance(first, ast.Name)
                and first.id in aliases
                and len(node.args) > 1
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
            ):
                yield where, test, aliases[first.id], node.args[1].value
            elif isinstance(first, ast.Constant) and isinstance(first.value, str):
                module, _, name = first.value.rpartition(".")
                if module in modules:
                    yield where, test, module, name


def _calls(node: ast.AST, test: str) -> Iterator[tuple[str, ast.Call]]:
    """Each call under `node`, with the innermost function it is in."""
    for child in ast.iter_child_nodes(node):
        inside = (
            child.name
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
            else test
        )
        if isinstance(child, ast.Call):
            yield inside, child
        yield from _calls(child, inside)


def loads_here(module: str) -> ModuleType | None:
    """The module, or None where it doesn't load (Windows' own, on Linux)."""
    try:
        return import_module(module)
    except (ImportError, AttributeError, OSError):
        return None


def dead_patches(tests: Path = TESTS) -> dict[str, list[str]]:
    """Each patch on an app module that its own code doesn't read
    (`module.name`), with the tests that make it (`file::test`); a module
    that doesn't load here is judged where it does."""
    found: dict[str, set[str]] = {}
    for where, test, module_name, name in patch_sites(app_modules(), tests):
        module = loads_here(module_name)
        if module and problem(module, name, APP_MODULES):
            found.setdefault(f"{module_name}.{name}", set()).add(f"{where}::{test}")
    return {patch: sorted(found[patch]) for patch in sorted(found)}


def judged_here(listed: dict[str, list[str]]) -> dict[str, list[str]]:
    """The entries of `listed` whose module loads here."""
    return {
        patch: tests
        for patch, tests in listed.items()
        if loads_here(patch.rpartition(".")[0])
    }


def baseline() -> dict[str, list[str]]:
    """The dead patches listed in `patch_baseline.json`."""
    listed: dict[str, list[str]] = json.loads(BASELINE.read_text(encoding="utf-8"))[
        "dead_patches"
    ]
    return listed


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    if not hasattr(pytest.MonkeyPatch.setattr, "__wrapped__"):
        pytest.MonkeyPatch.setattr = guard(APP_MODULES, frozenset(baseline()))  # type: ignore[method-assign]


def write_baseline() -> None:
    """`patch_baseline.json` as this OS finds it; entries for modules that
    don't load here (Windows' own, on Linux) are kept as they were."""
    listed = baseline() if BASELINE.is_file() else {}
    here = judged_here(listed)
    kept = {patch: tests for patch, tests in listed.items() if patch not in here}
    BASELINE.write_text(
        json.dumps(
            {
                "about": "Patches on app modules that change nothing, from before"
                " the patch guard covered every module (1722 F4): fix them, then"
                f" rewrite this with `{COMMAND}`.",
                "dead_patches": dict(sorted((dead_patches() | kept).items())),
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    write_baseline()
