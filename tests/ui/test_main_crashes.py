"""Record startup failures without exposing exception contents."""

import io
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
from functools import partial
from pathlib import Path
from types import TracebackType

import pytest
from PySide6.QtCore import QEventLoop, QObject, Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget
from tests.ui.fakes import Built

from polyglotic_desktop.adapters.signed_feed import public_keys
from polyglotic_desktop.adapters.sqlite_learning import VERSION as LEARNING_VERSION
from polyglotic_desktop.adapters.sqlite_learning import LearningStoreMigrationError
from polyglotic_desktop.main import (
    CAPTION_LOG,
    CrashLog,
    LastCrash,
    last_crash,
    show_start_failure,
    start_logging,
    where,
)

SECRET = "a caption: 你好, and C:\\Users\\someone\\private.txt"


def caught(
    error: BaseException,
) -> tuple[type[BaseException], BaseException, TracebackType]:
    def failing_at_start() -> None:
        raise error

    try:
        failing_at_start()
    except BaseException as e:  # noqa: BLE001 - the hook's input
        assert e.__traceback__ is not None
        return type(e), e, e.__traceback__
    raise AssertionError("didn't raise")


def test_at_start_logged_by_type_and_place_and_the_box_shown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    shown: list[str] = []
    crashes = CrashLog(lambda _: shown.append("box"))

    with caplog.at_level(logging.ERROR):
        crashes.uncaught(*caught(ValueError(SECRET)))

    assert "uncaught ValueError at start" in caplog.text
    assert "test_main_crashes.py:" in caplog.text
    assert "in failing_at_start" in caplog.text
    assert "你好" not in caplog.text and "someone" not in caplog.text
    assert shown == ["box"]


def test_while_running_logged_and_nothing_shown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Qt hands a slot's exception to the hook and carries on: no box."""
    shown: list[str] = []
    crashes = CrashLog(lambda _: shown.append("box"))
    crashes.running = True

    with caplog.at_level(logging.ERROR):
        crashes.uncaught(*caught(KeyError(SECRET)))

    assert "uncaught KeyError while running" in caplog.text
    assert "你好" not in caplog.text
    assert shown == []


def test_from_source_no_box() -> None:
    CrashLog().uncaught(*caught(ValueError("x")))


def test_a_refused_migration_is_shown_in_its_own_words(
    caplog: pytest.LogCaptureFixture,
) -> None:
    shown: list[tuple[str, str]] = []
    data = Path("made-up-data")
    crashes = CrashLog(
        lambda failure: show_start_failure(
            data, lambda title, message: shown.append((title, message)), failure
        )
    )

    with caplog.at_level(logging.ERROR):
        crashes.uncaught(*caught(LearningStoreMigrationError("private detail")))

    assert shown == [
        (
            "Polyglotic",
            (
                "Polyglotic couldn't start because upgrading your learning data would "
                "have changed information already saved there. Nothing was written. "
                "Please contact us before trying again."
            ),
        )
    ]
    assert "uncaught" in caplog.text
    assert "LearningStoreMigrationError at start" in caplog.text
    assert "private detail" not in str(shown)
    assert "private detail" not in caplog.text


def test_a_threads_exception_is_logged_by_type_and_place(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    CrashLog().install()

    def work() -> None:
        raise RuntimeError(SECRET)

    with caplog.at_level(logging.ERROR):
        thread = threading.Thread(target=work, name="worker")
        thread.start()
        thread.join()

    assert "uncaught RuntimeError on thread worker" in caplog.text
    assert "in work" in caplog.text
    assert "你好" not in caplog.text


def test_where_names_the_apps_own_frame_too() -> None:
    """Raised inside a library, the place in the app's code that called it
    is named as well."""
    try:
        public_keys(["not base64!"])
    except ValueError as e:
        place = where(e.__traceback__)
    assert place.startswith("base64.py:")
    assert ", from signed_feed.py:" in place and place.endswith(" in public_keys")
    try:
        json.loads("{")
    except ValueError as e:
        place = where(e.__traceback__)
    assert place.startswith("decoder.py:") and ", from " not in place
    assert where(None) == "an unknown place"


@pytest.mark.parametrize("from_source", [False, True])
def test_the_log_file_names_an_exception_by_type_and_place_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, from_source: bool
) -> None:
    """Use the app data folder for logs in both source and installed builds."""
    console = io.StringIO()
    monkeypatch.setattr(sys, "stderr", console if from_source else None)
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])  # start_logging adds its own
    monkeypatch.setattr(root, "level", root.level)
    captions = logging.getLogger(CAPTION_LOG)  # its file handler, likewise
    monkeypatch.setattr(captions, "handlers", [])
    monkeypatch.setattr(captions, "propagate", True)
    start_logging(tmp_path)
    try:
        raise OSError(SECRET)

    except OSError:
        logging.getLogger("polyglotic_desktop.connection.session").exception(
            "the session failed"
        )
    for handler in (*root.handlers, *captions.handlers):
        handler.close()

    text = (tmp_path / "logs" / "polyglotic.log").read_text(encoding="utf-8")
    assert "the session failed" in text
    assert "OSError at test_main_crashes.py:" in text
    assert "Traceback" not in text and str(Path(__file__).parent) not in text
    assert "你好" not in text and "someone" not in text
    if from_source:
        assert "Traceback" in console.getvalue()


@pytest.mark.windows_only  # main() itself: the OS's adapters
def test_a_real_failure_at_start_is_logged_not_printed(tmp_path: Path) -> None:
    """A newer learning store must stop startup without damage. Log the error type and
    location."""
    data = tmp_path / "data"
    data.mkdir()
    newer = sqlite3.connect(data / "learning.sqlite")
    newer.execute(f"PRAGMA user_version = {LEARNING_VERSION + 1}")
    newer.close()
    (data / "settings.json").write_text(json.dumps({"learning": "zh"}))
    empty = tmp_path / "no-dictionaries"
    empty.mkdir()
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")

    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "polyglotic_desktop.main",
            "--data",
            str(data),
            "--dictionaries",
            str(empty),
            "--credentials",
            "Polyglotic-test-never-written",
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=120,
    )

    assert run.returncode == 1
    assert "uncaught " in run.stderr and " at start, at " in run.stderr
    assert "Traceback" not in run.stderr
    log = (data / "logs" / "polyglotic.log").read_text(encoding="utf-8")
    assert "uncaught " in log and " at start, at " in log
    assert "Traceback" not in log
    noted = json.loads((data / "crashed.json").read_text(encoding="utf-8"))
    assert noted["at_start"] is True and noted["what"]


def test_an_error_is_noted_for_the_next_start_without_its_message(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    marker = tmp_path / "crashed.json"
    crashes = CrashLog(None, marker)
    crashes.session = lambda: "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b"
    with caplog.at_level(logging.ERROR):
        crashes.uncaught(*caught(ValueError(SECRET)))
    text = marker.read_text(encoding="utf-8")
    assert "你好" not in text and "someone" not in text
    noted = json.loads(text)
    assert (noted["what"], noted["at_start"]) == ("ValueError", True)
    assert "in failing_at_start" in noted["where"]
    found = last_crash(marker)
    assert found == LastCrash(True, "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b")
    assert last_crash(marker) is None  # offered once: the note is gone


def test_a_threads_error_is_noted_as_while_running(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    marker = tmp_path / "crashed.json"
    CrashLog(None, marker).install()

    def work() -> None:
        raise RuntimeError(SECRET)

    with caplog.at_level(logging.ERROR):
        thread = threading.Thread(target=work, name="worker")
        thread.start()
        thread.join()
    assert last_crash(marker) == LastCrash(False, None)


def test_no_note_or_a_broken_one_offers_nothing(tmp_path: Path) -> None:
    assert last_crash(tmp_path / "crashed.json") is None
    (tmp_path / "crashed.json").write_text("{not json", encoding="utf-8")
    assert last_crash(tmp_path / "crashed.json") is None
    assert not (tmp_path / "crashed.json").exists()


def test_home_offers_a_report_once_and_either_button_puts_it_away(
    qapp: QApplication,
) -> None:
    built = Built()
    wanted: list[bool] = []
    home = built.hub.home
    home.crash_report_wanted.connect(lambda: wanted.append(True))

    def offers() -> list[QWidget]:
        cards = (
            b.parentWidget() for b in home.findChildren(QPushButton, "home.crash.send")
        )
        return [c for c in cards if c is not None and c.isVisibleTo(home)]

    home.offer_crash_report(at_start=False)
    (card,) = offers()
    texts = " ".join(label.text() for label in card.findChildren(QLabel))
    assert "ran into an error last time" in texts
    send = card.findChild(QPushButton, "home.crash.send")
    assert send is not None
    send.click()
    assert wanted == [True] and offers() == []

    home.offer_crash_report(at_start=True)
    (card,) = offers()
    assert "couldn't start last time" in " ".join(
        label.text() for label in card.findChildren(QLabel)
    )
    dismiss = card.findChild(QPushButton, "home.crash.dismiss")
    assert dismiss is not None
    dismiss.click()
    assert offers() == [] and wanted == [True]
    built.close()


def test_crash_offer_previews_exact_text_then_sends(qapp: QApplication) -> None:
    from polyglotic_desktop.ui_next.crash_offer import CrashOffer

    exact = "Polyglotic: 0.1.14\nOS: Windows 11\n\nLog:\nlistening: 1 source\n"
    offer = CrashOffer(exact)
    sent: list[str] = []
    offer.send_wanted.connect(sent.append)
    offer.show()
    see = offer.findChild(QPushButton, "crash_offer.see")
    assert see is not None
    see.click()
    assert offer.preview.isVisible()
    assert offer.preview.toPlainText() == exact
    send = offer.findChild(QPushButton, "crash_offer.send")
    assert send is not None
    send.click()
    assert sent == [exact]


def test_crash_offer_details_link_says_what_it_will_do(qapp: QApplication) -> None:
    from polyglotic_desktop.ui_next.crash_offer import CrashOffer

    offer = CrashOffer("Polyglotic: 0.1.14\nOS: Windows 11\n")
    offer.show()
    assert offer.see.text() == "See what's sent"
    offer.see.click()
    assert offer.preview.isVisible() and offer.see.text() == "Hide what's sent"
    opened = offer.height()
    offer.see.click()
    assert not offer.preview.isVisible() and offer.see.text() == "See what's sent"
    assert offer.height() < opened
    offer.see.click()
    assert offer.preview.isVisible() and offer.see.text() == "Hide what's sent"
    offer.close()


def test_previous_crash_offer_requires_evidence_and_opens_problem_report(
    qapp: QApplication,
) -> None:
    from polyglotic_desktop.ui_next.crash_offer import offer_previous_crash

    parent = QWidget()
    attached: list[str] = []
    assert offer_previous_crash(None, parent, attached.append) is None

    exact = "Polyglotic: 0.1.14\n\nStack frames:\napp/main.py:17 in beat\n"
    offer = offer_previous_crash(exact, parent, attached.append)
    assert offer is not None and offer.isVisible()
    send = offer.findChild(QPushButton, "crash_offer.send")
    assert send is not None
    send.click()
    assert attached == [exact]
    parent.close()


QUESTIONS = {
    "en": (
        "Polyglotic closed unexpectedly last time. Send the crash details "
        "to help fix it?"
    ),
    "de": (
        "Polyglotic wurde beim letzten Mal unerwartet beendet. Absturzdetails "
        "senden, damit der Fehler behoben werden kann?"
    ),
}


@pytest.mark.parametrize("language", QUESTIONS)
def test_the_offers_question_never_ends_on_a_word_alone(
    qapp: QApplication, language: str
) -> None:
    """Balance the question across lines without leaving its final word alone."""
    from polyglotic_desktop.ui_next.crash_offer import balanced_width
    from polyglotic_desktop.ui_next.kit.controls import label

    text = QUESTIONS[language]
    full = label(text, wrap=True)
    without_last = label(text.rsplit(" ", 1)[0], wrap=True)
    one_line = full.heightForWidth(100_000)
    for room in range(200, 760, 6):
        width = balanced_width(full, room)
        lines = full.heightForWidth(width)
        assert width <= room
        assert lines == full.heightForWidth(room), f"more lines at {room} px"
        if lines > one_line:
            assert without_last.heightForWidth(width) == lines, (
                f"{language}: the last word alone at {room} px (width {width})"
            )


@pytest.mark.parametrize("with_main_window", [False, True])
def test_start_failure_stops_queued_startup_work_before_the_box(
    qapp: QApplication, tmp_path: Path, with_main_window: bool
) -> None:
    """Cancel pending startup work before the failure dialog starts its nested event
    loop."""

    class StartupBridge(QObject):
        queued = Signal(str)

    bridge = StartupBridge()
    ran: list[str] = []
    bridge.queued.connect(ran.append, Qt.ConnectionType.QueuedConnection)

    window: QWidget | None = None
    window_timer: QTimer | None = None
    if with_main_window:
        window = QWidget()
        window.show()
        window_timer = QTimer(window, interval=0)
        window_timer.timeout.connect(lambda: ran.append("window_timer"))
        window_timer.start()

    app_timer = QTimer(qapp, interval=0)
    app_timer.timeout.connect(lambda: ran.append("app_timer"))
    app_timer.start()

    # Queue start-up work just like main's open_added / show_opened / signals.
    bridge.queued.emit("queued_before_crash")
    QTimer.singleShot(0, lambda: ran.append("single_shot_before_crash"))

    shown: list[tuple[str, str]] = []
    stopped: list[str] = []
    exited: list[int] = []
    marker = tmp_path / "crashed.json"

    def fake_error_box(title: str, text: str) -> None:
        shown.append((title, text))
        # Simulate Windows' MessageBoxW pumping Qt events while the box is open.
        QApplication.processEvents()
        # Simulate a background thread emitting a queued signal while the box is up.
        worker = threading.Thread(
            target=lambda: bridge.queued.emit("queued_during_box")
        )
        worker.start()
        worker.join(timeout=5)
        QApplication.processEvents()
        assert ran == []

    crashes = CrashLog(
        partial(show_start_failure, tmp_path, fake_error_box),
        marker,
        run_id="0123456789abcdef",
        on_start_failure=lambda: stopped.append("freeze_watch"),
        exit_process=exited.append,
    )
    try:
        crashes.uncaught(*caught(RuntimeError(SECRET)))
        # A second uncaught error during start-up must not show a second box
        # or overwrite the primary crash marker.
        crashes.uncaught(*caught(ValueError("secondary")))

        assert ran == []
        assert len(shown) == 1
        assert shown[0][0] == "Polyglotic"
        assert "Polyglotic couldn't start" in shown[0][1]
        assert stopped == ["freeze_watch"]
        assert exited == [1]
        if window is not None:
            assert not window.isVisible()

        noted = json.loads(marker.read_text(encoding="utf-8"))
        assert noted["at_start"] is True
        assert noted["what"] == "RuntimeError"
        assert noted["run_id"] == "0123456789abcdef"
        assert "你好" not in marker.read_text(encoding="utf-8")

        # After the fake exit_process returns in tests, qapp still delivers events.
        after: list[str] = []
        QTimer.singleShot(0, lambda: after.append("ok"))
        QApplication.processEvents()
        assert after == ["ok"]
    finally:
        app_timer.stop()
        app_timer.setParent(None)
        if window_timer is not None:
            window_timer.stop()
        if window is not None:
            window.close()


def test_start_failure_box_works_before_qapplication_exists(tmp_path: Path) -> None:
    """A failure before QApplication exists must still leave a crash marker."""
    marker = tmp_path / "crashed.json"
    script = (
        "import json, sys\n"
        "from functools import partial\n"
        "from pathlib import Path\n"
        "from PySide6.QtCore import QCoreApplication\n"
        "from polyglotic_desktop.main import CrashLog, show_start_failure\n"
        "assert QCoreApplication.instance() is None\n"
        "shown = []\n"
        "exited = []\n"
        f"data = Path({str(tmp_path)!r})\n"
        "crashes = CrashLog(\n"
        "    partial(show_start_failure, data, lambda t, m: shown.append((t, m))),\n"
        f"    Path({str(marker)!r}),\n"
        "    run_id='abcdef0123456789',\n"
        "    exit_process=exited.append,\n"
        ")\n"
        "try:\n"
        "    raise RuntimeError('early boom')\n"
        "except RuntimeError as e:\n"
        "    crashes.uncaught(type(e), e, e.__traceback__)\n"
        "assert len(shown) == 1 and 'Polyglotic couldn\\'t start' in shown[0][1]\n"
        "assert exited == [1]\n"
    )
    run = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert run.returncode == 0, run.stderr
    noted = json.loads(marker.read_text(encoding="utf-8"))
    assert noted["at_start"] is True
    assert noted["what"] == "RuntimeError"
    assert noted["run_id"] == "abcdef0123456789"


def test_in_process_start_failure_leaves_nested_event_loop_usable(
    qapp: QApplication,
) -> None:
    """A start-up failure outside app.exec() must not poison later QEventLoops."""
    assert QThread.currentThread().loopLevel() == 0
    shown: list[str] = []
    crashes = CrashLog(lambda _: shown.append("box"))
    crashes.uncaught(*caught(ValueError(SECRET)))
    assert shown == ["box"]

    loop = QEventLoop()
    QTimer.singleShot(0, lambda: loop.exit(42))
    assert loop.exec() == 42


def test_start_failure_exits_running_qt_event_loop() -> None:
    """A start-up failure inside app.exec() must exit the Qt event loop with 1."""
    script = (
        "from PySide6.QtCore import QThread, QTimer\n"
        "from PySide6.QtWidgets import QApplication\n"
        "from polyglotic_desktop.main import CrashLog\n"
        "app = QApplication([])\n"
        "shown = []\n"
        "crashes = CrashLog(lambda _: shown.append('box'))\n"
        "def trigger() -> None:\n"
        "    assert QThread.currentThread().loopLevel() > 0\n"
        "    try:\n"
        "        raise RuntimeError('exec boom')\n"
        "    except RuntimeError as exc:\n"
        "        crashes.uncaught(type(exc), exc, exc.__traceback__)\n"
        "    QTimer.singleShot(2000, lambda: app.exit(99))\n"
        "QTimer.singleShot(0, trigger)\n"
        "code = app.exec()\n"
        "assert shown == ['box'], shown\n"
        "assert code == 1, f'expected 1, got {code}'\n"
    )
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    run = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
    )
    assert run.returncode == 0, run.stderr
