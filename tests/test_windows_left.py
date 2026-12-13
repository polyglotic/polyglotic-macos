"""The file-level guard against Qt windows surviving their tests."""

from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest
from tests import windows_left

pytest_plugins = ("pytester",)


def _isolate_plugin(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    # Node IDs and the window baseline belong to the synthetic suite.
    pytester.makeini("[pytest]\n")
    assert windows_left.__file__ is not None
    monkeypatch.setenv("PYTHONPATH", str(Path(windows_left.__file__).parents[1]))


@pytest.mark.parametrize("lane", ["ui", "ui_next"])
def test_ui_fixture_removes_a_window_before_the_next_test(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _isolate_plugin(pytester, monkeypatch)
    source = Path(__file__).parent / lane / "conftest.py"
    target = pytester.path / lane
    target.mkdir()
    (target / "conftest.py").write_text(
        source.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (target / "test_isolation.py").write_text(
        """
import pytest
import shiboken6
from PySide6.QtWidgets import QWidget

first_window = None
deferred_child = None

@pytest.fixture(scope="module")
def shared_control(qapp):
    control = QWidget()
    control.show()
    yield control
    control.close()
    control.deleteLater()

def test_1_makes_widgets(shared_control):
    global first_window, deferred_child
    first_window = QWidget()
    first_window.show()
    deferred_child = QWidget(first_window)
    deferred_child.deleteLater()
    assert shiboken6.isValid(shared_control)

def test_2_gets_only_the_shared_control(shared_control):
    assert shiboken6.isValid(shared_control)
    assert not shiboken6.isValid(first_window)
    assert not shiboken6.isValid(deferred_child)
""",
        encoding="utf-8",
    )

    result = pytester.runpytest_subprocess("-q", target)

    result.assert_outcomes(passed=2)


@pytest.mark.parametrize("lane", ["ui", "ui_next"])
def test_per_test_sweep_preserves_lazily_created_module_fixture_windows(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _isolate_plugin(pytester, monkeypatch)
    source = Path(__file__).parent / lane / "conftest.py"
    target = pytester.path / lane
    target.mkdir()
    (target / "conftest.py").write_text(
        source.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (target / "test_lazy_module_window.py").write_text(
        """
from collections.abc import Callable, Iterable
import pytest
import shiboken6
from PySide6.QtWidgets import QWidget

module_window = None
test_window = None

@pytest.fixture(scope="module")
def module_owner(
    qapp,
    retained_module_windows: list[Callable[[], Iterable[QWidget]]],
):
    owned = []
    retained_module_windows.append(lambda: owned)
    yield owned
    for window in owned:
        window.close()
        window.deleteLater()

def test_1_lazily_makes_both_windows(module_owner):
    global module_window, test_window
    module_window = QWidget()
    module_window.show()
    module_owner.append(module_window)
    test_window = QWidget()
    test_window.show()

def test_2_reuses_only_the_module_window(module_owner):
    assert module_owner == [module_window]
    assert shiboken6.isValid(module_window)
    module_window.setWindowTitle("still responsive")
    assert module_window.windowTitle() == "still responsive"
    assert not shiboken6.isValid(test_window)
""",
        encoding="utf-8",
    )

    result = pytester.runpytest_subprocess("-q", target)

    result.assert_outcomes(passed=2)
    assert result.ret == pytest.ExitCode.OK


def test_windows_manifest_keys_are_slash_separated_on_windows() -> None:
    root = PureWindowsPath(r"C:\\work\\tests")
    path = root / "ui" / "test_caption.py"

    assert windows_left._report_key(path, root) == "ui/test_caption.py"


@pytest.mark.parametrize(
    ("relative_parts", "expected"),
    [
        (("ui", "test_caption.py"), "ui/test_caption.py"),
        (
            ("ui_next", "rules", "test_instrument.py"),
            "ui_next/rules/test_instrument.py",
        ),
    ],
)
def test_report_keys_are_portable_between_windows_and_posix(
    relative_parts: tuple[str, ...], expected: str
) -> None:
    windows_root = PureWindowsPath(r"C:\\work\\tests")
    posix_root = PurePosixPath("/work/tests")

    windows_key = windows_left._report_key(
        windows_root.joinpath(*relative_parts), windows_root
    )
    posix_key = windows_left._report_key(
        posix_root.joinpath(*relative_parts), posix_root
    )

    assert windows_key == posix_key == expected


def test_a_file_that_leaves_a_window_fails_with_its_class_and_test(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _isolate_plugin(pytester, monkeypatch)
    pytester.makeconftest('pytest_plugins = ("tests.windows_left",)')
    pytester.makepyfile(
        test_leaker="""
        from PySide6.QtWidgets import QApplication, QWidget

        app = QApplication.instance() or QApplication([])
        left_open = None

        def test_leaks_one_window():
            global left_open
            left_open = QWidget()
            left_open.show()
        """
    )

    result = pytester.runpytest_subprocess("-q")

    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(
        [
            "*test file left 1 top-level Qt window(s):*",
            "*PySide6.QtWidgets.QWidget*test_leaker.py::test_leaks_one_window*",
        ]
    )


def test_a_leaking_ui_file_is_reported_then_swept(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _isolate_plugin(pytester, monkeypatch)
    pytester.makeconftest('pytest_plugins = ("tests.windows_left",)')
    ui = pytester.path / "ui"
    ui.mkdir()
    (ui / "conftest.py").write_text(
        """
from collections.abc import Iterator
import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

@pytest.fixture(scope="module", autouse=True)
def close_the_files_windows() -> Iterator[None]:
    app = QApplication.instance() or QApplication([])
    before = {id(widget) for widget in app.topLevelWidgets()}
    yield
    for widget in app.topLevelWidgets():
        if id(widget) not in before:
            widget.close()
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
""",
        encoding="utf-8",
    )
    (ui / "test_leaker.py").write_text(
        """
from PySide6.QtWidgets import QApplication, QWidget
left_open = None

def test_leaks_one_window():
    global left_open
    left_open = QWidget()
    left_open.show()
""",
        encoding="utf-8",
    )

    result = pytester.runpytest_subprocess("-q", "ui")

    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(
        [
            "*test file swept 1 top-level Qt window(s):*QWidget*ui/test_leaker.py::test_leaks_one_window*",
            "*top test files whose Qt windows were swept*",
            "1  ui/test_leaker.py:*QWidget*ui/test_leaker.py::test_leaks_one_window*",
            "top-level Qt windows alive at session end: 0",
        ]
    )


def test_a_ui_file_above_its_window_baseline_fails(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _isolate_plugin(pytester, monkeypatch)
    pytester.makeconftest('pytest_plugins = ("tests.windows_left",)')
    ui = pytester.path / "ui"
    ui.mkdir()
    (ui / "conftest.py").write_text(
        """
from collections.abc import Iterator
import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

@pytest.fixture(scope="module", autouse=True)
def close_the_files_windows() -> Iterator[None]:
    app = QApplication.instance() or QApplication([])
    before = {id(widget) for widget in app.topLevelWidgets()}
    yield
    for widget in app.topLevelWidgets():
        if id(widget) not in before:
            widget.close()
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
""",
        encoding="utf-8",
    )
    (ui / "test_over_baseline.py").write_text(
        """
from PySide6.QtWidgets import QWidget
left_open = None

def test_first_owner():
    global left_open
    left_open = QWidget()
    left_open.show()
""",
        encoding="utf-8",
    )

    result = pytester.runpytest_subprocess("-q", "ui/test_over_baseline.py")

    result.assert_outcomes(passed=1, warnings=1)
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(
        [
            "*test file swept 1 top-level Qt window(s):*PySide6.QtWidgets.QWidget*ui/test_over_baseline.py::test_first_owner*",
            "1  ui/test_over_baseline.py:*PySide6.QtWidgets.QWidget*ui/test_over_baseline.py::test_first_owner*",
        ]
    )


def test_a_ui_file_reports_windows_without_failing(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _isolate_plugin(pytester, monkeypatch)
    pytester.makeconftest('pytest_plugins = ("tests.windows_left",)')
    ui = pytester.path / "ui"
    ui.mkdir()
    (ui / "conftest.py").write_text(
        """
from collections.abc import Iterator
import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

@pytest.fixture(scope="module", autouse=True)
def close_the_files_windows() -> Iterator[None]:
    app = QApplication.instance() or QApplication([])
    before = {id(widget) for widget in app.topLevelWidgets()}
    yield
    for widget in app.topLevelWidgets():
        if id(widget) not in before:
            widget.close()
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
""",
        encoding="utf-8",
    )
    (ui / "test_two_extra_windows.py").write_text(
        """
from PySide6.QtWidgets import QWidget
left_open = []

def test_leaves_two_extra_windows():
    left_open.extend([QWidget(), QWidget()])
    for window in left_open:
        window.show()
""",
        encoding="utf-8",
    )

    result = pytester.runpytest_subprocess("-q", "ui")

    result.assert_outcomes(passed=1, warnings=1)
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(
        [
            "*test file swept 2 top-level Qt window(s):*QWidget*ui/test_two_extra_windows.py::test_leaves_two_extra_windows*",
            "2  ui/test_two_extra_windows.py:*QWidget*ui/test_two_extra_windows.py::test_leaves_two_extra_windows*",
        ]
    )


def test_a_leaking_window_making_tools_file_is_reported_then_swept(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _isolate_plugin(pytester, monkeypatch)
    pytester.makeconftest('pytest_plugins = ("tests.windows_left",)')
    tools = pytester.path / "tools"
    tools.mkdir()
    (tools / "conftest.py").write_text(
        """
from collections.abc import Iterator
import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

@pytest.fixture(scope="module", autouse=True)
def close_the_files_windows() -> Iterator[None]:
    app = QApplication.instance() or QApplication([])
    before = {id(widget) for widget in app.topLevelWidgets()}
    yield
    for widget in app.topLevelWidgets():
        if id(widget) not in before:
            widget.close()
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
""",
        encoding="utf-8",
    )
    (tools / "test_ui_lab_open_beta.py").write_text(
        """
from PySide6.QtWidgets import QWidget
left_open = None

def test_leaks_one_window():
    global left_open
    left_open = QWidget()
    left_open.show()
""",
        encoding="utf-8",
    )

    result = pytester.runpytest_subprocess(
        "-q", "-p", "no:cacheprovider", "tools/test_ui_lab_open_beta.py"
    )

    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(
        [
            "*test file swept 1 top-level Qt window(s):*QWidget*tools/test_ui_lab_open_beta.py::test_leaks_one_window*",
            "1  tools/test_ui_lab_open_beta.py:*QWidget*tools/test_ui_lab_open_beta.py::test_leaks_one_window*",
            "top-level Qt windows alive at session end: 0",
        ]
    )


def test_ui_report_works_without_pytest_cache(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("POLYGLOTIC_WINDOWS_LEFT_REPORT", raising=False)
    _isolate_plugin(pytester, monkeypatch)
    pytester.makeconftest('pytest_plugins = ("tests.windows_left",)')
    ui = pytester.path / "ui"
    ui.mkdir()
    (ui / "conftest.py").write_text(
        """
from collections.abc import Iterator
import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

@pytest.fixture(scope="module", autouse=True)
def close_the_files_windows() -> Iterator[None]:
    app = QApplication.instance() or QApplication([])
    before = {id(widget) for widget in app.topLevelWidgets()}
    yield
    for widget in app.topLevelWidgets():
        if id(widget) not in before:
            widget.close()
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
""",
        encoding="utf-8",
    )
    (ui / "test_leaker.py").write_text(
        """
from PySide6.QtWidgets import QApplication, QWidget
left_open = None

def test_leaks_one_window():
    global left_open
    left_open = QWidget()
    left_open.show()
""",
        encoding="utf-8",
    )
    pytester.makepyfile(
        test_clean="""
        def test_does_not_use_qt():
            pass
        """
    )

    result = pytester.runpytest_subprocess("-q", "-p", "no:cacheprovider")

    result.assert_outcomes(passed=2, warnings=1)
    result.stdout.fnmatch_lines(
        [
            "*test file swept 1 top-level Qt window(s):*QWidget*ui/test_leaker.py::test_leaks_one_window*",
            "*top test files whose Qt windows were swept*",
            "1  ui/test_leaker.py:*QWidget*ui/test_leaker.py::test_leaks_one_window*",
            "top-level Qt windows alive at session end: 0",
        ]
    )


def test_a_non_qt_run_does_not_load_qt(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_plugin(pytester, monkeypatch)
    pytester.makeconftest('pytest_plugins = ("tests.windows_left",)')
    pytester.makepyfile(
        test_plain="""
        import sys

        def test_first_plain_test():
            assert "PySide6" not in sys.modules

        def test_plugin_did_not_load_qt_after_the_first_call():
            assert "PySide6" not in sys.modules
        """
    )

    result = pytester.runpytest_subprocess("-q")

    result.assert_outcomes(passed=2)


def test_a_file_that_deletes_its_window_passes(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _isolate_plugin(pytester, monkeypatch)
    pytester.makeconftest('pytest_plugins = ("tests.windows_left",)')
    pytester.makepyfile(
        test_clean="""
        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtWidgets import QApplication, QWidget

        app = QApplication.instance() or QApplication([])

        def test_deletes_its_window():
            window = QWidget()
            window.show()
            window.close()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        """
    )

    result = pytester.runpytest_subprocess("-q")

    result.assert_outcomes(passed=1)
