"""Home and Settings drive the live archive through the desktop shell."""

import sys
import traceback
from pathlib import Path
from threading import get_ident

import pytest
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QToolButton
from tests.shell import recorder
from tests.shell.probe import run_probe
from tests.shell.test_recording_retention_quit import PCM, _wait_for
from tests.ui_next.capture import assert_png_capture

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows

PLAYER = "Synthetic Video Player.exe"
OTHER = "Synthetic Music Player.exe"


def choose(button: QToolButton, words: str) -> None:
    menu = button.menu()
    assert menu is not None
    menu.popup(button.mapToGlobal(button.rect().bottomLeft()))
    _wait_for(menu.isVisible, f"Menu did not open for {words!r}")
    action = next(action for action in menu.actions() if action.text() == words)
    _wait_for(
        lambda: not menu.actionGeometry(action).isEmpty(),
        f"Menu action geometry stayed empty for {words!r}",
    )
    QTest.mouseClick(
        menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center()
    )


def probe(work: Path, case: str) -> None:
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    new_server = recorder.FakeServer
    servers: list[recorder.FakeServer] = []
    errors: list[Exception] = []
    prompts: list[str] = []
    end_cards: list[bool] = []
    write_threads: set[int] = set()
    keep_for = KeepFor.ASK if case == "pin" else KeepFor.FOREVER
    add_lines = SqliteHistory.add_lines
    show_session_end = CaptionWindows.show_session_end

    def observe_write(self, *args, **kwargs):
        write_threads.add(get_ident())
        return add_lines(self, *args, **kwargs)

    def observe_end(self, *, kept, **options):
        end_cards.append(bool(kept))
        return show_session_end(self, kept=kept, **options)

    def seed_profile(path, *, settings=None, **kwargs) -> None:
        seed(
            path,
            settings={
                **(settings or {}),
                "history_enabled": True,
                "history_keep_for": keep_for.value,
                "kept_session_notice_shown": True,
                "audio_clip_notice_seen": True,
                "source_chosen": True,
                "whole_system": False,
                "apps": [PLAYER],
            },
            **kwargs,
        )

    def fake_apps(self) -> list[PlayingApp]:
        return [
            PlayingApp(101, PLAYER, True, SourceCategory.BROWSER),
            PlayingApp(102, OTHER, True, SourceCategory.MUSIC),
        ]

    def make_server():
        server = new_server()
        servers.append(server)
        return server

    def install(main_mod, log, state, *, on_exec, **kwargs) -> None:
        def answer_quit() -> None:
            dialog = QApplication.activeModalWidget()
            if isinstance(dialog, QMessageBox):
                prompts.append(dialog.objectName())
                accept = next(
                    button
                    for button in dialog.buttons()
                    if dialog.buttonRole(button) == QMessageBox.ButtonRole.AcceptRole
                )
                accept.click()

        def exercise(app) -> None:
            try:
                desktop = state["desktop"]
                interface = state["interface"]
                history = interface.history
                archive = interface.history_archive
                assert history is not None and archive is not None
                (server,) = servers
                window = interface.windows.windows[PLAYER]
                _wait_for(
                    lambda: any(
                        hello.get("purpose", "listen") == "listen"
                        for hello in server.hellos
                    ),
                    "the app did not connect its listener",
                )

                def caption(key: str):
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
                        "caption did not reach the live window",
                    )
                    return history.line_for(key)

                first = caption("Synthetic first caption.")
                assert first is not None and history.recorder.flush()
                assert write_threads and get_ident() not in write_threads
                desktop.show_window()
                hub = interface.hub
                hub.window.go_to("home")
                QApplication.processEvents()
                chip = hub.home.picker_card.rows[PLAYER].findChild(
                    QToolButton, "picker.keep_session"
                )
                if case == "pictures":
                    assert_png_capture(hub.window)
                    if chip is not None:
                        menu = chip.menu()
                        menu.popup(chip.mapToGlobal(chip.rect().bottomLeft()))
                        QApplication.processEvents()
                        assert_png_capture(menu)
                        menu.close()
                        choose(chip, "Don't keep this session")
                        _wait_for(
                            lambda: (
                                "Undo" in chip.text()
                                and chip.width() >= chip.sizeHint().width()
                            ),
                            "the Undo pill did not fit its text",
                        )
                        assert_png_capture(hub.window)
                        QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
                    hub.open_caption_settings("sessions")
                    QApplication.processEvents()
                    assert_png_capture(hub.window)
                    add = hub.settings.findChild(QToolButton, "settings.never_keep.add")
                    if add is not None:
                        choose(add, PLAYER)
                        _wait_for(
                            lambda: (
                                (
                                    chip := hub.settings.findChild(
                                        QToolButton, "settings.never_keep.remove"
                                    )
                                )
                                is not None
                                and chip.isVisible()
                            ),
                            "the exclusion chip did not appear",
                        )
                        assert_png_capture(hub.window)
                    return
                assert chip is not None and chip.isVisible()
                session = first.session_id
                if case == "pin":
                    assert chip.text() == "Ask before quitting"
                    choose(chip, "Keep it until I delete it")
                    _wait_for(lambda: chip.text() == "Kept", "Keep was not confirmed")
                    assert history.recorder.flush()
                    kept = archive.get_session(session)
                    assert kept is not None and kept.keep, (
                        "the Ask override was not saved"
                    )
                    return

                local = QPointF(window.width() // 2, 25)
                screen = QPointF(window.mapToGlobal(local.toPoint()))
                QApplication.sendEvent(window, QEnterEvent(local, local, screen))
                record = window.record_button
                _wait_for(record.isVisible, "Record is hidden")
                if not record.isChecked():
                    QTest.mouseClick(record, Qt.MouseButton.LeftButton)
                assert record.isChecked()

                clips = ClipStore(work / "data" / "audio-clips.sqlite")
                for key, mode in [
                    ("session-copy", ClipMode.SESSION),
                    ("saved-copy", ClipMode.SENTENCE),
                ]:
                    clips.append(
                        Recording(key, session, 0, mode, PLAYER, 0),
                        [(0, flac(PCM))],
                    )

                assert chip.text() == "Kept"
                if case in {"never", "settings-never"}:
                    if case == "settings-never":
                        hub.open_caption_settings("sessions")
                        add = hub.settings.findChild(
                            QToolButton, "settings.never_keep.add"
                        )
                        assert add is not None and add.isVisible()
                        choose(add, PLAYER)
                        hub.window.go_to("home")
                    else:
                        choose(
                            chip,
                            f"Never keep sessions from {hub.home.picker_card.rows[PLAYER].row.label}",
                        )
                    assert chip.text() == "Not kept"
                    assert caption("Synthetic excluded caption.") is None
                    assert PLAYER in desktop.settings.value.history_never_keep_from, (
                        "Home did not save the exclusion"
                    )
                    hub.open_caption_settings("sessions")
                    editor = hub.settings.findChild(
                        QToolButton, "settings.never_keep.remove"
                    )
                    assert editor is not None and editor.isVisible()
                    QTest.mouseClick(editor, Qt.MouseButton.LeftButton)
                    assert desktop.settings.value.history_never_keep_from == ()
                    add = hub.settings.findChild(QToolButton, "settings.never_keep.add")
                    assert add is not None and add.isVisible()
                    choose(add, PLAYER)
                    assert desktop.settings.value.history_never_keep_from == (PLAYER,)
                else:
                    choose(chip, "Don't keep this session")
                    _wait_for(
                        lambda: chip.text() == "Not kept · Undo",
                        "Undo was not offered",
                    )
                    assert caption("Synthetic caption during Undo.") is not None
                    assert history.recorder.flush()
                    assert len(archive.open_at(session, 0)) == 1, (
                        "caption reached the database during Undo"
                    )
                    if case == "undo":
                        QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
                        _wait_for(lambda: chip.text() == "Kept", "Undo was not saved")
                        assert history.recorder.flush()
                        assert len(archive.open_at(session, 0)) == 2, (
                            "Undo failed to archive the held caption"
                        )
                        assert get_ident() not in write_threads
                        assert record.isChecked()
                        return
                    QTest.qWait(1000)
                    _wait_for(lambda: not record.isChecked(), "discard did not expire")
                    assert caption("Synthetic caption after expiry.") is None
                assert history.recorder.flush()
                assert archive.get_session(session) is None, (
                    "the active archive survived"
                )
                _wait_for(
                    lambda: not clips.has("session-copy"), "session audio survived"
                )
                assert clips.has("saved-copy")
                assert not record.isChecked()
                if case == "expiry":
                    from polyglotic_desktop.main.window_wiring import (
                        show_history_session_end,
                    )

                    show_history_session_end(history, interface.windows)
                    assert end_cards == [], "the discard showed an app exclusion card"
            except Exception as error:  # noqa: BLE001 - forward Qt callback errors to pytest
                errors.append(error)
            finally:
                if case == "pin":
                    QTimer.singleShot(200, answer_quit)
                on_exec(app)

        wrap(main_mod, log, state, on_exec=exercise, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        recorder.recording_outputs(patch, persist_settings=False)
        if case in {"pin", "pictures"}:
            # These inspect the saved retention choice and rendered controls.
            recorder.memory_capture(patch)
        patch.setattr(recorder, "seed_data_folder", seed_profile)
        patch.setattr(recorder, "_install_main_wrappers", install)
        patch.setattr(recorder, "FakeServer", make_server)
        patch.setattr(recorder._FakeAppList, "playing_apps", fake_apps)
        patch.setattr(SqliteHistory, "add_lines", observe_write)
        patch.setattr(CaptionWindows, "show_session_end", observe_end)
        receipt = recorder.run_scenario("normal_tray_quit", work, record_quit=False)
    if errors:
        traceback.print_exception(errors[0])
        raise errors[0]
    assert prompts == []
    assert receipt["exit_code"] == 0


@pytest.mark.row(49, 76)
@pytest.mark.parametrize(
    "case", ["expiry", "undo", "never", "pin", "pictures", "settings-never"]
)
def test_home_retention_from_live_desktop(recording_work: Path, case: str) -> None:
    result = run_probe(__file__, recording_work, case)
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    probe(Path(sys.argv[1]), sys.argv[2])
