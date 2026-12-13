"""Derive PyInstaller hidden imports for lazily loaded app modules (2963).

`polyglotic_desktop.main` loads a small set of modules through
`importlib.import_module` from `_LAZY_EXPORTS` so startup stays fast (2930).
Because nothing imports those modules statically, PyInstaller omits them unless
`tools/package/polyglotic.spec` lists them in `hiddenimports`.

This helper parses `_LAZY_EXPORTS` directly from source with `ast` so the spec
and tests stay in sync on Windows, macOS and Linux without importing the app or
Qt.
"""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE_PREFIX = "polyglotic_desktop."
MAIN_INIT = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "polyglotic_desktop"
    / "main"
    / "__init__.py"
)


def _find_lazy_exports_node(tree: ast.Module) -> ast.expr | None:
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "_LAZY_EXPORTS"
        ):
            return node.value
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "_LAZY_EXPORTS":
                    return node.value
    return None


def lazy_exports(source: Path = MAIN_INIT) -> dict[str, tuple[str, str]]:
    """Map each `_LAZY_EXPORTS` name in `source` to `(full_module, attr)`."""
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    value = _find_lazy_exports_node(tree)
    if value is None:
        raise ValueError(f"_LAZY_EXPORTS not found in {source}")
    raw = ast.literal_eval(value)
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"_LAZY_EXPORTS in {source} must be a non-empty dict literal")
    parsed: dict[str, tuple[str, str]] = {}
    for export_name, target in raw.items():
        if (
            not isinstance(export_name, str)
            or not isinstance(target, tuple)
            or len(target) != 2
            or not isinstance(target[0], str)
            or not isinstance(target[1], str)
        ):
            raise ValueError(
                f"Unexpected _LAZY_EXPORTS entry {export_name!r} in {source}: {target!r}"
            )
        module_name, attr_name = target
        full_module = (
            module_name
            if module_name.startswith(PACKAGE_PREFIX)
            else f"{PACKAGE_PREFIX}{module_name}"
        )
        parsed[export_name] = (full_module, attr_name)
    return parsed


def hidden_imports(source: Path = MAIN_INIT) -> list[str]:
    """Sorted, deduplicated module names for PyInstaller's `hiddenimports`."""
    return sorted({module_name for module_name, _attr in lazy_exports(source).values()})
