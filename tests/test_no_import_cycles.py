"""Keep src/polyglotic_desktop free of internal import cycles (including local imports)."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src"
PACKAGE = "polyglotic_desktop"
PACKAGE_DIR = ROOT / PACKAGE


def _module_name(path: Path) -> tuple[str, bool]:
    rel = path.relative_to(ROOT)
    parts = list(rel.with_suffix("").parts)
    is_pkg = parts[-1] == "__init__"
    if is_pkg:
        parts.pop()
    return ".".join(parts), is_pkg


def _is_type_checking_guard(node: ast.If) -> bool:
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _collect_internal_deps(
    tree: ast.Module, module: str, is_pkg: bool, known: set[str]
) -> set[str]:
    """Return internal package dependencies, including function-local imports."""
    deps: set[str] = set()
    pkg_parts = module.split(".") if is_pkg else module.split(".")[:-1]

    def resolve_internal(name: str) -> str | None:
        if name in known:
            return name
        parts = name.split(".")
        while len(parts) > 1:
            parts.pop()
            candidate = ".".join(parts)
            if candidate in known:
                return candidate
        return None

    def walk(node: ast.AST) -> None:
        if isinstance(node, ast.If) and _is_type_checking_guard(node):
            for stmt in node.orelse:
                walk(stmt)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(PACKAGE):
                    target = resolve_internal(alias.name)
                    if target is not None and target != module:
                        deps.add(target)
            return
        if isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = pkg_parts[: max(0, len(pkg_parts) - (node.level - 1))]
                if node.module:
                    base = [*base, *node.module.split(".")]
                full = ".".join(base)
            else:
                full = node.module or ""
            if full.startswith(PACKAGE):
                matched = False
                for alias in node.names:
                    target = resolve_internal(f"{full}.{alias.name}")
                    if target is not None and target != module:
                        deps.add(target)
                        matched = True
                if not matched:
                    target = resolve_internal(full)
                    if target is not None and target != module:
                        deps.add(target)
            return
        for child in ast.iter_child_nodes(node):
            walk(child)

    walk(tree)
    return deps


def _find_cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Return strongly connected components with more than one module."""
    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    for root in sorted(graph):
        if root in indices:
            continue
        call_stack: list[tuple[str, list[str], int]] = [
            (root, sorted(graph.get(root, ())), 0)
        ]
        indices[root] = lowlink[root] = index
        index += 1
        stack.append(root)
        on_stack.add(root)

        while call_stack:
            node, neighbors, pos = call_stack[-1]
            if pos < len(neighbors):
                call_stack[-1] = (node, neighbors, pos + 1)
                nxt = neighbors[pos]
                if nxt not in indices:
                    indices[nxt] = lowlink[nxt] = index
                    index += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    call_stack.append((nxt, sorted(graph.get(nxt, ())), 0))
                elif nxt in on_stack:
                    lowlink[node] = min(lowlink[node], indices[nxt])
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[node])
                if lowlink[node] == indices[node]:
                    component: list[str] = []
                    while True:
                        member = stack.pop()
                        on_stack.remove(member)
                        component.append(member)
                        if member == node:
                            break
                    if len(component) > 1:
                        sccs.append(sorted(component))

    sccs.sort(key=lambda comp: (-len(comp), comp[0]))
    return sccs


def _format_cycles(cycles: list[list[str]], graph: dict[str, set[str]]) -> str:
    lines: list[str] = []
    for cycle in cycles:
        members = set(cycle)
        lines.append(f"Cycle of {len(cycle)} modules: {', '.join(cycle)}")
        for mod in cycle:
            internal = sorted(dep for dep in graph[mod] if dep in members)
            lines.append(f"  {mod} -> {', '.join(internal)}")
    return "\n".join(lines)


def _source_graph(sources: dict[str, tuple[bool, str]]) -> dict[str, set[str]]:
    known = set(sources)
    return {
        module: _collect_internal_deps(ast.parse(src), module, is_pkg, known)
        for module, (is_pkg, src) in sources.items()
    }


def test_package_has_no_import_cycles() -> None:
    files = sorted(PACKAGE_DIR.rglob("*.py"))
    assert files, f"No Python files found under {PACKAGE_DIR}"
    info = {path: _module_name(path) for path in files}
    known = {module for module, _ in info.values()}
    graph: dict[str, set[str]] = {}
    for path, (module, is_pkg) in info.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        graph[module] = _collect_internal_deps(tree, module, is_pkg, known)

    cycles = _find_cycles(graph)
    assert not cycles, (
        "Found internal import cycle(s) in src/polyglotic_desktop "
        "(including function-local imports):\n" + _format_cycles(cycles, graph)
    )


def test_cycle_detector_catches_local_imports_and_ignores_type_checking() -> None:
    cyclic = _source_graph(
        {
            f"{PACKAGE}.alpha": (
                False,
                f"from {PACKAGE} import beta\n",
            ),
            f"{PACKAGE}.beta": (
                False,
                f"def f():\n    from {PACKAGE} import alpha\n    return alpha\n",
            ),
        }
    )
    assert _find_cycles(cyclic) == [[f"{PACKAGE}.alpha", f"{PACKAGE}.beta"]]

    acyclic = _source_graph(
        {
            f"{PACKAGE}.alpha": (
                False,
                f"from {PACKAGE} import beta\n",
            ),
            f"{PACKAGE}.beta": (
                False,
                (
                    "from typing import TYPE_CHECKING\n"
                    "if TYPE_CHECKING:\n"
                    f"    from {PACKAGE} import alpha\n"
                ),
            ),
        }
    )
    assert _find_cycles(acyclic) == []
