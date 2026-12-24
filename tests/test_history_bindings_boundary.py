"""Check the History composition boundary without starting Qt."""

import ast
from pathlib import Path

import grimp
from tools.import_set import MAIN, read_snapshot, snapshot_modules

STARTUP = Path(__file__).resolve().parents[1] / "src/polyglotic_desktop/main"
BINDINGS = f"{MAIN}.history_bindings"


def test_history_wiring_has_no_reverse_import() -> None:
    graph = grimp.build_graph(
        "polyglotic_desktop",
        include_external_packages=True,
        exclude_type_checking_imports=True,
        cache_dir=None,
    )
    assert BINDINGS in graph.find_modules_directly_imported_by(MAIN)
    assert not graph.find_shortest_chain(BINDINGS, MAIN)

    entry = ast.parse((STARTUP / "__init__.py").read_text(encoding="utf-8"))
    factory = next(
        node
        for node in entry.body
        if isinstance(node, ast.FunctionDef) and node.name == "new_interface"
    )
    attach_calls = {
        f"{target.id}.attach"
        for node in factory.body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Call)
        and ast.unparse(node.value.func) == "HistoryBindings.prepare"
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    assert any(
        isinstance(node, ast.Call) and ast.unparse(node.func) in attach_calls
        for node in ast.walk(factory)
    )

    binding = ast.parse((STARTUP / "history_bindings.py").read_text(encoding="utf-8"))
    eager = _eager_imports(graph, MAIN, entry) | _eager_imports(
        graph, BINDINGS, binding
    )
    added = snapshot_modules(eager) - read_snapshot()
    assert not added


def _eager_imports(graph: grimp.ImportGraph, module: str, tree: ast.Module) -> set[str]:
    # Grimp includes function-local imports. Only compare imports executed
    # at module load with the application's startup inventory.
    local = {
        child.lineno
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
        for child in ast.walk(function)
        if isinstance(child, ast.Import | ast.ImportFrom)
    }
    return {
        target
        for target in graph.find_modules_directly_imported_by(module)
        for edge in graph.get_import_details(importer=module, imported=target)
        if edge["line_number"] not in local
    }
