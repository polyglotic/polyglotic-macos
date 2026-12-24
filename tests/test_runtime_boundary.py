"""Check the real launch path without importing the desktop or Qt."""

import ast
from pathlib import Path

import grimp
from tools.import_set import MAIN

STARTUP = Path(__file__).resolve().parents[1] / "src/polyglotic_desktop/main"
RUNTIME = f"{MAIN}.runtime"


def _dispatch() -> ast.FunctionDef:
    entry = ast.parse((STARTUP / "__init__.py").read_bytes())
    return next(
        node
        for node in entry.body
        if isinstance(node, ast.FunctionDef) and node.name == "_start_and_run"
    )


def _refresh(launch: ast.FunctionDef) -> ast.Call:
    (refresh,) = [
        node
        for node in ast.walk(launch)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) == "interface.refresh_recent_sessions"
    ]
    return refresh


def test_only_a_successful_first_window_refreshes_home() -> None:
    launch = _dispatch()
    prepare, no_boot, show, no_window, *after = launch.body[1:]  # docstring
    assert isinstance(prepare, ast.Assign) and isinstance(prepare.value, ast.Call)
    assert ast.unparse(prepare.value.func) == "prepare_start"
    assert isinstance(show, ast.Assign) and isinstance(show.value, ast.Call)
    assert ast.unparse(show.value.func) == "show_first_window"
    assert ast.unparse(show.value.args[1]) == "shown"
    assert "partial(new_interface, defer_recent_sessions=True)" in ast.unparse(show)
    for guard, name in ((no_boot, "boot"), (no_window, "opened")):
        assert (
            isinstance(guard, ast.If) and ast.unparse(guard.test) == f"{name} is None"
        )
        assert len(guard.body) == 1 and isinstance(guard.body[0], ast.Return)
    refresh = _refresh(launch)
    assert any(isinstance(step, ast.Expr) and step.value is refresh for step in after)


def test_runtime_stays_behind_first_paint() -> None:
    graph = grimp.build_graph(
        "polyglotic_desktop", exclude_type_checking_imports=True, cache_dir=None
    )
    imports = graph.find_modules_directly_imported_by(MAIN)
    assert RUNTIME in imports
    assert not graph.find_shortest_chain(RUNTIME, MAIN)
    speech = "polyglotic_desktop.platform.speech_pipeline"
    assert speech not in imports
    assert speech in graph.find_modules_directly_imported_by(RUNTIME)

    launch = _dispatch()
    (deferred,) = [
        step
        for step in launch.body
        if isinstance(step, ast.ImportFrom) and step.module == RUNTIME
    ]
    # Grimp sees imports inside functions too. This must be the only edge.
    edges = graph.get_import_details(importer=MAIN, imported=RUNTIME)
    assert [edge["line_number"] for edge in edges] == [deferred.lineno]
    (call,) = [
        node
        for node in ast.walk(launch)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "start_runtime"
    ]
    (refused,) = [
        node
        for node in launch.body
        if isinstance(node, ast.If) and ast.unparse(node.test) == "opened is None"
    ]
    assert refused.lineno < _refresh(launch).lineno < deferred.lineno < call.lineno
    assert [ast.unparse(arg) for arg in call.args] == ["boot", "opened"]
    # Launch observers are installed after importing main. They must be
    # read at dispatch, with conditional imports deferred to their callbacks.
    supplied = {arg.arg: arg.value for arg in call.keywords}
    assert {
        "show_whats_new": "show_whats_new",
        "submit": "submit_report_dialog",
        "installed": "installed",
        "make_update_shown": "UpdateShown",
        "open_pack_url": "_open_pack_url",
        "load_pack": "pack_learner_tools",
    }.items() <= {name: ast.unparse(expr) for name, expr in supplied.items()}.items()
    for name, lookup in (
        ("offer_previous_crash", "_lazy('offer_previous_crash')"),
        ("load_full", "learner_tools("),
        ("facts", "report_facts("),
        ("reach_server", "captions_reach_server("),
    ):
        callback = supplied[name]
        assert isinstance(callback, ast.Lambda) and lookup in ast.unparse(callback.body)


def test_shutdown_flushes_words_and_sentences_before_draining_feed() -> None:
    launch = _dispatch()
    (parts,) = [
        node.value
        for node in ast.walk(launch)
        if isinstance(node, ast.Assign)
        and [ast.unparse(t) for t in node.targets] == ["application_parts"]
        and isinstance(node.value, ast.Tuple)
    ]
    labels = [ast.unparse(item) for item in parts.elts]
    words_undo = labels.index("hub.flush_words_undo")
    sentence_saves = labels.index("exchanged.finish_pending_sentence_saves")
    drain = next(i for i, label in enumerate(labels) if "drain_feed_learning" in label)
    ui_close = labels.index("interface.close")
    close_learning = next(
        i for i, label in enumerate(labels) if "exchanged.close_learning" in label
    )
    assert words_undo < sentence_saves < drain < ui_close < close_learning
