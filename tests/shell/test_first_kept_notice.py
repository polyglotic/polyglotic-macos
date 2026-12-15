"""Change opens retention settings. Both notice actions preserve the session and audio."""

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
NEIGHBOUR = "Neighbour player.exe"
NOTICE_PC = "Sessions and their audio are kept on this PC until you delete them."
NOTICE_MAC = "Sessions and their audio are kept on this Mac until you delete them."


def _expected_notice(platform: str | None = None) -> str:
    current = sys.platform if platform is None else platform
    return NOTICE_MAC if current == "darwin" else NOTICE_PC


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
                "apps": [EXCLUDED, TARGET, NEIGHBOUR],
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
            PlayingApp(103, NEIGHBOUR, True, SourceCategory.OTHER),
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

                def visible_kept_notices() -> list:
                    bars = [w.kept_notice for w in windows.values()]
                    if interface.windows.joined_window is not None:
                        bars.append(interface.windows.joined_window.kept_notice)
                    return [bar for bar in bars if bar.isVisible()]

                if reopening:
                    caption(TARGET, "Later synthetic caption after restart.")
                    assert not visible_kept_notices()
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
                    if not button.isChecked():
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
                if action == "ok":
                    assert caption(EXCLUDED, "Excluded synthetic caption.") is None
                    assert not visible_kept_notices(), (
                        "A source excluded from History consumed the first-kept notice"
                    )
                    assert not desktop.settings.value.kept_session_notice_shown
                    desktop.show_window()
                    interface.hub.window.go_to("home")
                    separate = interface.hub.home.join
                    assert (
                        separate.isVisible() and separate.text() == "Separate windows"
                    )
                    QTest.mouseClick(separate, Qt.MouseButton.LeftButton)
                    assert interface.windows.joined_window is None
                    assert not windows[EXCLUDED].record_button.isEnabled()
                    record(NEIGHBOUR)
                    recording_id = record(TARGET)

                reference = caption(TARGET, "Notice-triggering synthetic caption.")
                assert reference is not None
                if recording_id is not None:
                    assert reference.session_id == recording_id
                identity.write_text(reference.session_id, encoding="utf-8")
                _wait_for(
                    lambda: bool(visible_kept_notices()),
                    "first kept caption did not show its notice",
                )
                shown_notices = visible_kept_notices()
                if interface.windows.joined_window is not None:
                    assert len(shown_notices) == 1, [
                        b.objectName() for b in shown_notices
                    ]
                notice = shown_notices[0]
                assert notice.findChild(QLabel).text() == _expected_notice()
                buttons = {
                    button.text(): button for button in notice.findChildren(QPushButton)
                }
                assert set(buttons) == {"Change", "OK"}, set(buttons)
                assert all(
                    button.focusPolicy() == Qt.FocusPolicy.NoFocus
                    for button in buttons.values()
                )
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
                    QTest.mouseClick(buttons["OK"], Qt.MouseButton.LeftButton)
                    assert (
                        desktop.settings.value.history_keep_for == KeepFor.FOREVER.value
                    )
                    target = windows[TARGET]
                    neighbour = windows[NEIGHBOUR]
                    assert capture.mode(target.source) == ClipMode.SESSION
                    assert target.record_button.isChecked()
                    assert capture.mode(neighbour.source) == ClipMode.SESSION
                    assert neighbour.record_button.isChecked()
                    capture.frame(
                        target.source, capture.clock(), PCM.astype(np.float32) / 32768
                    )
                    assert caption(TARGET, "Caption after acknowledging.") is not None
                    assert history.recorder.flush()
                    capture.drain()
                assert not visible_kept_notices()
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
    expected = KeepFor.FOREVER
    assert settings["history_keep_for"] == expected.value
    archive = SqliteHistory(
        data / "history.db", rules=Retention(expected), now=datetime.now(UTC)
    )
    try:
        old = archive.get_session(OLD)
        assert old is not None and not old.keep
        assert archive.open_at(OLD, 0)[0].original == OLDER_TEXT
        heard = archive.get_session(session)
        assert heard is not None and heard.app_category == category.value
    finally:
        archive.close()

    store = ClipStore(data / "audio-clips.sqlite")
    assert store.has("notice-session-audio")
    assert list(store.playback("saved-copy")) == [(PCM.tobytes(), VAD_SAMPLE_RATE)]


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        (
            "darwin",
            "Sessions and their audio are kept on this Mac until you delete them.",
        ),
        (
            "win32",
            "Sessions and their audio are kept on this PC until you delete them.",
        ),
        (
            "linux",
            "Sessions and their audio are kept on this PC until you delete them.",
        ),
    ],
)
def test_expected_notice_matches_platform_wording(
    monkeypatch: pytest.MonkeyPatch, platform: str, expected: str
) -> None:
    assert _expected_notice(platform) == expected
    monkeypatch.setattr(sys, "platform", platform)
    assert _expected_notice() == expected


@pytest.mark.parametrize("action", ["change", "ok"])
def test_first_kept_notice_stays_dismissed_and_recordings_survive_restart(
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
