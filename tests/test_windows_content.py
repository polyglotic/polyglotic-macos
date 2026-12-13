"""The Windows roaming-to-local content move, using only temporary folders."""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from polyglotic_desktop import main
from polyglotic_desktop.adapters.app_log import RUN_LOG
from polyglotic_desktop.adapters.crash_trace import CRASH_TRACE_NAME, header
from polyglotic_desktop.platform.windows.content import log_warnings, move_content


def database(path: Path, value: str = "heard") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # closing(): an unclosed connection keeps the file locked on Windows.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE learner (value TEXT)")
        db.execute("INSERT INTO learner VALUES (?)", (value,))


def test_clean_move_keeps_settings_in_roaming(tmp_path: Path) -> None:
    roaming, local = tmp_path / "roaming", tmp_path / "local"
    database(roaming / "learning.sqlite")
    settings = roaming / "settings.json"
    settings.write_text('{"theme": "dark"}')

    move_content(roaming, local)

    assert (local / "learning.sqlite").is_file()
    assert not (roaming / "learning.sqlite").exists()
    assert settings.read_text() == '{"theme": "dark"}'


def test_crash_after_verified_copy_is_finished_next_start(tmp_path: Path) -> None:
    roaming, local = tmp_path / "roaming", tmp_path / "local"
    database(roaming / "history.db")

    with pytest.raises(RuntimeError, match="crash"):
        move_content(
            roaming,
            local,
            after_copy=lambda _path: (_ for _ in ()).throw(RuntimeError("crash")),
        )

    assert (roaming / "history.db").is_file()
    assert (local / "history.db").is_file()
    move_content(roaming, local)
    assert not (roaming / "history.db").exists()


def test_equal_copies_remove_only_roaming_copy(tmp_path: Path) -> None:
    roaming, local = tmp_path / "roaming", tmp_path / "local"
    database(roaming / "learning.sqlite")
    local.mkdir()
    (local / "learning.sqlite").write_bytes((roaming / "learning.sqlite").read_bytes())

    move_content(roaming, local)

    assert (local / "learning.sqlite").is_file()
    assert not (roaming / "learning.sqlite").exists()


def test_different_copies_are_both_kept_and_logged(tmp_path: Path) -> None:
    roaming, local = tmp_path / "roaming", tmp_path / "local"
    database(roaming / "learning.sqlite", "old")
    database(local / "learning.sqlite", "new")

    warnings = move_content(roaming, local)

    assert (local / "learning.sqlite").is_file()
    assert (roaming / "learning.sqlite.roaming-copy").is_file()
    assert warnings == [
        "content migration kept differing roaming file: learning.sqlite"
    ]


def test_locked_roaming_file_is_retried_without_losing_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roaming, local = tmp_path / "roaming", tmp_path / "local"
    source = roaming / "history.db"
    database(source)
    unlink = Path.unlink

    def locked(path: Path, missing_ok: bool = False) -> None:
        if path == source:
            raise PermissionError("locked content must not be logged")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", locked)
    warnings = move_content(roaming, local)

    assert source.is_file() and (local / "history.db").is_file()
    assert "PermissionError" in warnings[0]
    assert "locked content must not be logged" not in warnings[0]


def _close_log_handlers() -> None:
    for logger in (logging.getLogger(), logging.getLogger(main.CAPTION_LOG)):
        for handler in logger.handlers[:]:
            handler.close()
            logger.removeHandler(handler)


def test_a_clash_warning_reaches_the_new_local_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roaming, local = tmp_path / "roaming", tmp_path / "local"
    database(roaming / "learning.sqlite", "old")
    database(local / "learning.sqlite", "new")
    monkeypatch.setattr(logging.getLogger(), "handlers", [])

    warnings = move_content(roaming, local)
    main.start_logging(local)
    log_warnings(warnings)
    _close_log_handlers()

    written = (local / "logs" / "polyglotic.log").read_text("utf-8")
    assert "content migration kept differing roaming file: learning.sqlite" in written


@pytest.mark.parametrize(
    "version",
    [pytest.param("0.1.15", id="updated"), pytest.param("0.1.14", id="same-version")],
)
def test_first_start_after_upgrade_moves_evidence_before_reading_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    roaming, local = tmp_path / "roaming", tmp_path / "local"
    logs = roaming / "logs"
    logs.mkdir(parents=True)
    failed = "0123456789abcdef"
    settings = roaming / "settings.json"
    settings.write_text('{"interface_language":"en"}', "utf-8")
    (roaming / "running.json").write_text(
        json.dumps(
            {
                "version": "0.1.14",
                "started_at": "2026-11-29T10:00:00+00:00",
                "process_id": -1,
                "run_id": failed,
            }
        ),
        "utf-8",
    )
    (logs / "polyglotic.log").write_text(
        "2026-11-29 10:00:00,000 INFO "
        f"{RUN_LOG}: run {failed}\n"
        "2026-11-29 10:00:01,000 INFO polyglotic_desktop.main: old log line\n",
        "utf-8",
    )
    trace = (
        header(failed)
        + "Fatal Python error: Segmentation fault\n"
        + '  File "polyglotic_desktop/main.py", line 42 in caption_worker\n'
    )
    (logs / CRASH_TRACE_NAME).write_text(trace, "utf-8")
    database(roaming / "learning.sqlite")
    monkeypatch.setattr(logging.getLogger(), "handlers", [])

    try:
        _, _, previous, report = main._start_run_evidence(
            local, roaming, version, "Windows 11", migrate=True
        )
    finally:
        _close_log_handlers()

    assert previous is not None and previous.version == "0.1.14"
    assert previous.run_id == failed
    if version == "0.1.14":
        assert report is not None and "old log line" in report
        assert "main.py:42 in caption_worker" in report
    else:
        assert report is None
    assert (local / "learning.sqlite").is_file()
    assert "old log line" in (local / "logs" / "polyglotic.log").read_text("utf-8")
    assert (local / "logs" / CRASH_TRACE_NAME).read_text("utf-8") == trace
    assert settings.is_file() and settings.read_text("utf-8") == (
        '{"interface_language":"en"}'
    )
    assert sorted(path.name for path in roaming.iterdir()) == ["settings.json"]
    assert not list(tmp_path.rglob("*.roaming-copy*"))
