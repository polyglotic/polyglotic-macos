"""Smoke test: the package layout imports, and each module says what belongs in it.

Also keeps the import-linter contracts in step with the layout: a new
context in `core` must be added to the independence contract.
"""

import ast
import importlib
import pkgutil
import tomllib
from pathlib import Path
from typing import Any

import pytest

import polyglotic_desktop

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "src" / "polyglotic_desktop" / "core"


def all_modules() -> list[str]:
    found = [
        info.name
        for info in pkgutil.walk_packages(
            polyglotic_desktop.__path__, prefix="polyglotic_desktop."
        )
    ]
    return ["polyglotic_desktop", *found]


def contract(contract_id: str) -> dict[str, Any]:
    config = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    contracts: list[dict[str, Any]] = config["tool"]["importlinter"]["contracts"]
    return next(c for c in contracts if c["id"] == contract_id)


def contexts_in_core() -> set[str]:
    return {
        f"polyglotic_desktop.core.{path.name}"
        for path in CORE.iterdir()
        if (path / "__init__.py").exists() and path.name != "shared"
    }


WINDOWS_ONLY = (
    "polyglotic_desktop.platform.windows",
    "polyglotic_desktop.adapters.windows_credentials",
    "polyglotic_desktop.harness",
)
"""Windows' own modules, which load Windows' libraries as they're imported,
and the developer's harness, which imports them (decision 0038)."""


def importable_here(names: list[str]) -> list[object]:
    return [
        pytest.param(name, marks=pytest.mark.windows_only)
        if name.startswith(WINDOWS_ONLY)
        else name
        for name in names
    ]


@pytest.mark.parametrize("name", importable_here(all_modules()))
def test_module_imports_and_has_a_docstring(name: str) -> None:
    module = importlib.import_module(name)
    assert module.__doc__ and module.__doc__.strip(), (
        f"{name} needs a docstring saying what belongs in it"
    )


def test_layout_matches_architecture() -> None:
    expected = {
        "polyglotic_desktop.main",
        "polyglotic_desktop.core",
        "polyglotic_desktop.core.shared",
        "polyglotic_desktop.core.listening",
        "polyglotic_desktop.core.learning",
        "polyglotic_desktop.core.lexicon",
        "polyglotic_desktop.core.releases",
        "polyglotic_desktop.platform",
        "polyglotic_desktop.platform.windows",
        "polyglotic_desktop.connection",
        "polyglotic_desktop.ui",
        "polyglotic_desktop.ui_next",
        "polyglotic_desktop.ui_next.views",
        "polyglotic_desktop.perf",
        "polyglotic_desktop.ports",
        "polyglotic_desktop.adapters",
    }
    missing = expected - set(all_modules())
    assert not missing, f"missing from the layout in ARCHITECTURE.md: {missing}"


def test_every_context_is_kept_independent() -> None:
    assert set(contract("contexts-independent")["modules"]) == contexts_in_core()


def test_shared_may_not_import_any_context() -> None:
    forbidden = set(contract("shared-imports-no-context")["forbidden_modules"])
    assert forbidden == contexts_in_core()


def _is_type_checking_guard(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _runtime_qt_imports(path: Path, forbidden: set[str]) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []

    def walk(node: ast.AST, in_type_checking: bool) -> None:
        if isinstance(node, ast.If) and _is_type_checking_guard(node.test):
            for stmt in node.body:
                walk(stmt, True)
            for stmt in node.orelse:
                walk(stmt, in_type_checking)
            return
        if not in_type_checking:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in forbidden:
                        found.append(f"L{node.lineno}: import {alias.name}")
            elif (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.split(".")[0] in forbidden
            ):
                found.append(f"L{node.lineno}: from {node.module} import ...")
        for child in ast.iter_child_nodes(node):
            walk(child, in_type_checking)

    walk(tree, False)
    return found


def test_qt_free_ui_modules_have_no_runtime_qt_imports() -> None:
    locked = contract("ui-qt-free-modules-no-direct-qt")
    forbidden = set(locked["forbidden_modules"])
    offenders: dict[str, list[str]] = {}
    for module in locked["source_modules"]:
        path = REPO / "src" / Path(*module.split(".")).with_suffix(".py")
        assert path.is_file(), f"missing locked module {module}: {path}"
        hits = _runtime_qt_imports(path, forbidden)
        if hits:
            offenders[module] = hits
    assert not offenders, f"runtime Qt imports in locked modules: {offenders}"


def test_developer_harness_stays_out_of_the_shipping_entry() -> None:
    """The packaged entry reaches the app, not the checkout-only harness."""
    package_entry = (REPO / "tools" / "package" / "entry.py").read_text(
        encoding="utf-8"
    )
    shim = (REPO / "src" / "polyglotic_desktop" / "harness.py").read_text(
        encoding="utf-8"
    )
    assert "harness" not in package_entry
    assert "from tools.desktop_harness import main" in shim
    assert len(shim.splitlines()) < 20
