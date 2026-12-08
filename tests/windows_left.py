"""Detect test files that leave top-level Qt windows alive."""

import os
import sys
import weakref
from collections.abc import Generator, Iterator
from pathlib import Path, PurePath
from typing import Any

import pytest

# Entries are fully qualified Qt class names and why the application must keep
# one for its lifetime. There are deliberately no exemptions today: adding one
# requires naming the singleton and documenting its application-lifetime role.
KNOWN_LONG_LIVED: dict[str, str] = {}

_made_by: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()
_made_sequence: weakref.WeakKeyDictionary[Any, int] = weakref.WeakKeyDictionary()
_next_sequence = 0
_windows_at_finish: int | None = None
_ui_leaks: dict[str, tuple[int, list[str]]] = {}
_report_path: Path | None = None


def _windows() -> list[Any]:
    """Return live, non-exempt top-level widgets without loading Qt."""
    qt_widgets = sys.modules.get("PySide6.QtWidgets")
    shiboken = sys.modules.get("shiboken6")
    if qt_widgets is None or shiboken is None:
        return []

    QApplication = qt_widgets.QApplication
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return []
    return [
        widget
        for widget in app.topLevelWidgets()
        if shiboken.isValid(widget)
        and f"{type(widget).__module__}.{type(widget).__qualname__}"
        not in KNOWN_LONG_LIVED
    ]


def _flush_deferred_deletes() -> None:
    qt_core = sys.modules.get("PySide6.QtCore")
    if qt_core is not None:
        qt_core.QCoreApplication.sendPostedEvents(
            None, qt_core.QEvent.Type.DeferredDelete
        )


def _is_swept_ui_file(path: Path) -> bool:
    if any(parent.name in {"ui", "ui_next"} for parent in path.parents):
        return True
    return path.parent.name == "tools" and path.name in {
        "test_ui_lab_open_beta.py",
        "test_ui_lab_sidebar.py",
    }


def _report_key(path: PurePath, root: PurePath) -> str:
    """Return the same report key on Windows and POSIX workers."""
    return path.relative_to(root).as_posix()


def _write_ui_report() -> None:
    if _report_path is None:
        return
    ranked = sorted(_ui_leaks.items(), key=lambda entry: (-entry[1][0], entry[0]))
    lines = ["Qt windows swept after test files (worst first):"]
    lines.extend(
        f"{count:4}  {path}: {'; '.join(details)}"
        for path, (count, details) in ranked[:20]
    )
    _report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def pytest_configure(config: pytest.Config) -> None:
    """Start a durable report which is refreshed after every leaking file."""
    global _report_path
    _ui_leaks.clear()
    cache = getattr(config, "cache", None)
    configured_path = os.environ.get("POLYGLOTIC_WINDOWS_LEFT_REPORT")
    if cache is not None:
        _report_path = Path(str(cache.makedir("windows_left"))) / "report.txt"
    elif configured_path:
        _report_path = Path(configured_path)
        _report_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        _report_path = None
    _write_ui_report()


def pytest_sessionfinish() -> None:
    """Record the process-end count after session-scoped fixture teardown."""
    global _windows_at_finish
    _flush_deferred_deletes()
    _windows_at_finish = len(_windows())


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    if _ui_leaks:
        terminalreporter.write_sep("=", "top test files whose Qt windows were swept")
        for path, (count, details) in sorted(
            _ui_leaks.items(), key=lambda entry: (-entry[1][0], entry[0])
        )[:20]:
            terminalreporter.write_line(f"{count}  {path}: {'; '.join(details)}")
    if _windows_at_finish is not None:
        terminalreporter.write_line(
            f"top-level Qt windows alive at session end: {_windows_at_finish}"
        )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, object, object]:
    """Remember the first test after whose call each surviving window appeared."""
    global _next_sequence
    result = yield
    for widget in _windows():
        if widget not in _made_by:
            _made_by[widget] = item.nodeid
            _made_sequence[widget] = _next_sequence
            _next_sequence += 1
    return result


@pytest.fixture(scope="module", autouse=True)
def _no_windows_left_by_a_test_file(request: pytest.FixtureRequest) -> Iterator[None]:
    """Count a module's windows before its UI safety sweep tears them down."""
    is_swept_ui = _is_swept_ui_file(request.path)
    if is_swept_ui:
        # Set the fixture dependency dynamically: setting up after the sweep
        # makes this fixture tear down first, so it observes leaks before cleanup.
        request.getfixturevalue("close_the_files_windows")

    before = {id(widget) for widget in _windows()}
    yield
    _flush_deferred_deletes()
    leaked = [widget for widget in _windows() if id(widget) not in before]
    if not leaked:
        return

    details = []
    first_by_class: dict[str, tuple[int, str]] = {}
    for widget in leaked:
        class_name = f"{type(widget).__module__}.{type(widget).__qualname__}"
        owner = _made_by.get(widget, "an import or fixture before its first test")
        detail = f"{class_name} (first seen after {owner})"
        details.append(detail)
        sequence = _made_sequence.get(widget, -1)
        if class_name not in first_by_class or sequence < first_by_class[class_name][0]:
            first_by_class[class_name] = (sequence, detail)
    details.sort()
    message = f"test file left {len(leaked)} top-level Qt window(s):\n" + "\n".join(
        details
    )
    if is_swept_ui:
        path = _report_key(request.path, request.config.rootpath)
        first_details = [detail for _, detail in first_by_class.values()]
        _ui_leaks[path] = (len(leaked), first_details)
        _write_ui_report()
        request.node.warn(
            pytest.PytestWarning(
                f"test file swept {len(leaked)} top-level Qt window(s): "
                + "; ".join(first_details)
            )
        )
    else:
        pytest.fail(message)
