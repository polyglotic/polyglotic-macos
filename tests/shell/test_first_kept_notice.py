"""The first-kept notice follows the real recording and archive choices."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton
from tests.shell import recorder
from tests.shell.test_recording_retention_quit import PCM, _wait_for

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine

OLD = "older-kept-unmarked"
OLDER_TEXT = "Older synthetic History, with its original unmarked state."
EXCLUDED = "Excluded player.exe"
TARGET = "Synthetic player.exe"
NOTICE = "Sessions are kept on this PC until you delete them."


def probe(work: Path, action: str, *, reopening: bool) -> None:
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    fake_server = recorder.FakeServer
    real_recorder = ClipRecorder.__init__
    servers: list[recorder.FakeServer] = []
    captures: list[ClipRecorder] = []
    failures: list[Exception] = []
    identity = work / "notice-session.txt"
    category = SourceCategory.BROWSER if action == "change" else SourceCategory.GAME
    data = work / "data"
    old_at = datetime.now(UTC)

    def seed_profile(path, *, settings=None, **kwargs) -> None:
        if reopening:
            return
        seed(
            path,
            settings={
                **(settings or {}),
                "history_enabled": True,
                "history_never_keep_from": [EXCLUDED],
                "source_chosen": True,
                "whole_system": False,
                "apps": [EXCLUDED, TARGET],
                "audio_clip_mode": ClipMode.SESSION.value,
                "audio_clip_notice_seen": True,
            },
            **kwargs,
        )
        stamp = old_at.isoformat()
        archive = SqliteHistory(path / "history.db", rules=Retention(), now=old_at)
        try:
            archive.add_lines(
                SessionHeader(OLD, stamp, stamp, "video", "old", "en", "", "", False),
                [SessionLine(OLD, 1, stamp, OLDER_TEXT, "")],
            )
        finally:
            archive.close()

    def fake_apps(self) -> list[PlayingApp]:
        return [
            PlayingApp(101, EXCLUDED, True, SourceCategory.GAME),
            PlayingApp(102, TARGET, True, category),
        ]

    def observe_server():
        server = fake_server()
        servers.append(server)
        return server

    def observe_recorder(self, *args, **kwargs) -> None:
        real_recorder(self, *args, **kwargs)
        captures.append(self)

    def install(main_mod, log, state, *, on_exec, **kwargs) -> None:
        assert on_exec is not None

        def act(app) -> None:
            try:
                desktop = state["desktop"]
                interface = state["interface"]
                history = interface.history
                assert history is not None
                (server,) = servers
                (capture,) = captures
                windows = interface.windows.windows
                _wait_for(
                    lambda: any(
                        hello.get("purpose", "listen") == "listen"
                        for hello in server.hellos
                    ),
                    "no real listening connection",
                )

                def caption(name: str, key: str):
                    window = windows[name]
                    server.send_to_all(
                        {
                            "type": "caption_update",
                            "caption_id": key,
                            "source_id": str(window.source),
                            "kind": "finished",
                            "language": "en",
                            "languages_heard": ["en"],
                            "clauses": [{"original": key}],
                        }
                    )
                    _wait_for(
                        lambda: any(
                            str(line.caption_id) == key
                            for line in window.canvas.lines_in_view()
                        ),
                        f"the {name} caption did not reach its window",
                    )
                    return history.line_for(key)

                if reopening:
                    caption(TARGET, "Later synthetic caption after restart.")
                    assert not any(w.kept_notice.isVisible() for w in windows.values())
                    return

                def record(name: str) -> str:
                    window = windows[name]
                    local = QPointF(window.width() // 2, 25)
                    global_point = QPointF(window.mapToGlobal(local.toPoint()))
                    QApplication.sendEvent(
                        window, QEnterEvent(local, local, global_point)
                    )
                    button = window.record_button
                    _wait_for(button.isVisible, "the Caption Record control is hidden")
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                    assert button.isChecked()
                    assert capture.mode(window.source) == ClipMode.SESSION
                    session_id = history.session_id_for(window.source)
                    capture.frame(
                        window.source, capture.clock(), PCM.astype(np.float32) / 32768
                    )
                    capture.drain()
                    sidecars = data / "session-recordings" / session_id
                    assert list(sidecars.glob("*.json")), "no active Opus sidecar"
                    return session_id

                recording_id = None
                if action == "discard":
                    assert caption(EXCLUDED, "Excluded synthetic caption.") is None
                    assert not any(
                        w.kept_notice.isVisible() for w in windows.values()
                    ), "A source excluded from History consumed the first-kept notice"
                    assert not desktop.settings.value.kept_session_notice_shown
                    desktop.show_window()
                    interface.hub.window.go_to("home")
                    separate = interface.hub.home.join
                    assert (
                        separate.isVisible() and separate.text() == "Separate windows"
                    )
                    QTest.mouseClick(separate, Qt.MouseButton.LeftButton)
                    assert interface.windows.joined_window is None
                    record(EXCLUDED)
                    recording_id = record(TARGET)

                reference = caption(TARGET, "Notice-triggering synthetic caption.")
                assert reference is not None
                if recording_id is not None:
                    assert reference.session_id == recording_id
                identity.write_text(reference.session_id, encoding="utf-8")
                _wait_for(
                    lambda: any(w.kept_notice.isVisible() for w in windows.values()),
                    "first kept caption did not show its notice",
                )
                notice = next(
                    w.kept_notice for w in windows.values() if w.kept_notice.isVisible()
                )
                assert notice.findChild(QLabel).text() == NOTICE
                buttons = {
                    button.text(): button for button in notice.findChildren(QPushButton)
                }
                assert set(buttons) == {"Change", "Don't keep"}, set(buttons)
                assert desktop.settings.value.kept_session_notice_shown
                store = ClipStore(data / "audio-clips.sqlite")
                for key, mode in [
                    ("notice-session-audio", ClipMode.SESSION),
                    ("saved-copy", ClipMode.SENTENCE),
                ]:
                    store.append(
                        Recording(key, reference.session_id, 0, mode, TARGET, 0),
                        [(0, flac(PCM))],
                    )
                if action == "change":
                    QTest.mouseClick(buttons["Change"], Qt.MouseButton.LeftButton)
                    assert interface.hub.window.current == "settings"
                    assert interface.hub.settings.keep_for.isVisible()
                else:
                    QTest.mouseClick(buttons["Don't keep"], Qt.MouseButton.LeftButton)
                    _wait_for(
                        lambda: (
                            desktop.settings.value.history_keep_for
                            == KeepFor.NEVER.value
                        ),
                        "Don't keep did not switch the visible preference",
                    )
                    target = windows[TARGET]
                    neighbour = windows[EXCLUDED]
                    _wait_for(
                        lambda: capture.mode(target.source) is None,
                        "Don't keep did not stop recording",
                    )
                    assert not target.record_button.isChecked(), (
                        "Don't keep left the stopped Record control checked"
                    )
                    assert capture.mode(neighbour.source) == ClipMode.SESSION
                    assert neighbour.record_button.isChecked()
                    capture.frame(
                        target.source, capture.clock(), PCM.astype(np.float32) / 32768
                    )
                    assert caption(TARGET, "Caption after opting out.") is None
                    assert history.recorder.flush()
                    capture.drain()
                    assert not (
                        data / "session-recordings" / reference.session_id
                    ).exists()
                assert not any(w.kept_notice.isVisible() for w in windows.values())
            except (AssertionError, AttributeError, KeyError, RuntimeError) as error:
                failures.append(error)
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=act, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recorder, "seed_data_folder", seed_profile)
        patch.setattr(recorder, "_install_main_wrappers", install)
        patch.setattr(recorder, "FakeServer", observe_server)
        patch.setattr(ClipRecorder, "__init__", observe_recorder)
        patch.setattr(recorder._FakeAppList, "playing_apps", fake_apps)
        receipt = recorder.run_scenario("normal_tray_quit", work)
    if failures:
        print(f"First-kept notice fixture: {failures[0]}", file=sys.stderr)
        raise failures[0]
    assert receipt["exit_code"] == 0

    session = identity.read_text(encoding="utf-8")
    settings = json.loads((data / "settings.json").read_bytes())
    expected = KeepFor.FOREVER if action == "change" else KeepFor.NEVER
    assert settings["history_keep_for"] == expected.value
    archive = SqliteHistory(
        data / "history.db", rules=Retention(expected), now=datetime.now(UTC)
    )
    try:
        old = archive.get_session(OLD)
        assert old is not None and not old.keep
        assert archive.open_at(OLD, 0)[0].original == OLDER_TEXT
        heard = archive.get_session(session)
        if action == "change":
            assert heard is not None and heard.app_category == category.value
        else:
            assert heard is None
            assert archive.list_sessions() == [old]
    finally:
        archive.close()

    store = ClipStore(data / "audio-clips.sqlite")
    assert store.has("notice-session-audio") == (action == "change")
    assert list(store.playback("saved-copy")) == [(PCM.tobytes(), VAD_SAMPLE_RATE)]
    if action == "discard":
        assert not list((data / "session-recordings").glob("*/*.json"))


@pytest.mark.parametrize("action", ["change", "discard"])
def test_first_kept_notice_and_selective_discard_survive_restart(
    tmp_path: Path, action: str
) -> None:
    for stage in ("first", "reopen"):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "tests.shell.test_first_kept_notice",
                str(tmp_path),
                action,
                stage,
            ],
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
            capture_output=True,
            text=True,
            timeout=70,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    probe(Path(sys.argv[1]), sys.argv[2], reopening=sys.argv[3] == "reopen")
