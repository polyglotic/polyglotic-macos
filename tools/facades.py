"""Shared facade-ownership helpers for the patch guard and import checks."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from importlib import import_module
from importlib.util import resolve_name
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
SPLITS = {
    "polyglotic_desktop.main": "polyglotic_desktop.main",
    "polyglotic_desktop.ui_next.caption_window": "polyglotic_desktop.ui_next.caption",
    "polyglotic_desktop.ui_next.render.caption_layout": "polyglotic_desktop.ui_next.layout",
    "polyglotic_desktop.ui_next.caption_windows": "polyglotic_desktop.ui_next.caption_windows",
    "polyglotic_desktop.ui_next.home": "polyglotic_desktop.ui_next.home",
    "polyglotic_desktop.ui_next.transcript_window": "polyglotic_desktop.ui_next.transcript_canvas",
    "polyglotic_desktop.ui_next.lookup_card": "polyglotic_desktop.ui_next.lookup",
    "polyglotic_desktop.ui_next.panels": "polyglotic_desktop.ui_next.panels",
    "polyglotic_desktop.ui_next.settings_page": "polyglotic_desktop.ui_next.settings",
    "polyglotic_desktop.ui.settings": "polyglotic_desktop.ui.settings",
    "polyglotic_desktop.core.learning.vocabulary": "polyglotic_desktop.core.learning.vocabulary",
    "polyglotic_desktop.adapters.sqlite_learning": "polyglotic_desktop.adapters.sqlite_learning",
    "polyglotic_desktop.connection.session": "polyglotic_desktop.connection.session",
}


@dataclass(frozen=True)
class Export:
    module: str
    name: str

    @property
    def path(self) -> str:
        return f"{self.module}.{self.name}"


class FacadeError(ValueError):
    """An old import or a recorded owner could not be resolved."""


def python_files(folder: Path) -> Iterator[Path]:
    yield from sorted(folder.rglob("*.py"))


def parse(path: Path) -> ast.Module:
    return ast.parse(path.read_bytes(), filename=str(path))


def module_path(root: Path, module: str) -> Path:
    return root.joinpath(*module.split("."))


def package_at(root: Path, path: Path) -> str:
    return ".".join(path.relative_to(root).parts[:-1])


def from_module(node: ast.ImportFrom, package: str) -> str:
    if node.level:
        return resolve_name("." * node.level + (node.module or ""), package)
    return node.module or ""


@cache
def source_bindings(path: Path, package: str) -> tuple[set[str], dict[str, Export]]:
    """Read names used by the implementation and the sources of imported bindings."""
    tree = parse(path)
    reads = {
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    imports: dict[str, Export] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            origin = from_module(node, package)
            imports.update(
                (item.asname or item.name, Export(origin, item.name))
                for item in node.names
            )
    return reads, imports


def export_owner(module: ModuleType, name: str, obj: object) -> Export:
    """Locate the same object at its defining module, including aliased imports."""
    module_name = module.__name__
    filename = getattr(module, "__file__", None)
    if filename and filename.endswith(".py") and Path(filename).is_file():
        _, imports = source_bindings(Path(filename), module.__package__ or "")
    else:
        imports = {}

    declared = getattr(obj, "__module__", None)
    if isinstance(declared, str) and declared != module_name:
        owner = import_module(declared)
        for candidate in (name, getattr(obj, "__name__", name)):
            if getattr(owner, candidate, object()) is obj:
                return Export(declared, candidate)

    origin = imports.get(name)
    if origin and getattr(import_module(origin.module), origin.name, object()) is obj:
        return origin
    return Export(module_name, name)


def imported_export(module: str, name: str) -> object:
    """Resolve a from-import, including a child module loaded on demand."""
    return getattr(__import__(module, fromlist=(name,)), name)


def check_identity(old: ModuleType, name: str, owner: Export) -> None:
    old_path = f"{old.__name__}.{name}"
    try:
        obj = imported_export(old.__name__, name)
    except AttributeError as error:
        raise FacadeError(f"Missing facade export {old_path}") from error
    try:
        original = imported_export(owner.module, owner.name)
    except (ImportError, AttributeError) as error:
        raise FacadeError(
            f"Missing recorded owner {owner.path} for {old_path}"
        ) from error
    if obj is not original:
        raise FacadeError(f"{old_path} is not the same object as {owner.path}")


def _is_type_checking(node: ast.If) -> bool:
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _runtime_nodes(tree: ast.AST) -> Iterator[ast.AST]:
    """Yield AST nodes executed at runtime (skipping `if TYPE_CHECKING:` blocks)."""
    stack = [tree]
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, ast.If) and _is_type_checking(node):
            stack.extend(node.orelse)
        else:
            stack.extend(ast.iter_child_nodes(node))


def internal_facade_imports(source: Path, facade: str, split: str) -> Iterator[str]:
    """A split's implementations can import each other directly (outside TYPE_CHECKING)."""
    split_path = module_path(source, split)
    module = split_path.with_suffix(".py")
    paths = (module,) if module.is_file() else python_files(split_path)
    for path in paths:
        if facade == split and path == split_path / "__init__.py":
            continue
        package = package_at(source, path)
        for node in _runtime_nodes(parse(path)):
            if isinstance(node, ast.Import):
                bad = any(item.name == facade for item in node.names)
            elif isinstance(node, ast.ImportFrom):
                parent = from_module(node, package)
                bad = any(
                    f"{parent}.{item.name}" == facade
                    or (
                        parent == facade
                        and not (split_path / f"{item.name}.py").is_file()
                        and not (split_path / item.name / "__init__.py").is_file()
                    )
                    for item in node.names
                )
            else:
                continue
            if bad:
                yield f"{path.relative_to(source).as_posix()}:{node.lineno}: imports facade {facade} ({ast.unparse(node)})"
