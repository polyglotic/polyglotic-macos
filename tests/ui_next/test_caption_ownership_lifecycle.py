"""Caption ownership through the real Study, keyboard and restart paths."""

import sys
from dataclasses import replace
from pathlib import Path
from types import FrameType
from typing import Any
from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QSignalBlocker, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from tests.shell.offscreen import run_journey
from tests.shell.probe import send_result
from tests.ui.conftest import bundled_dictionaries  # noqa: F401 - shell_inputs dependency
from tests.ui.fakes import MemorySettingsStore
from tests.ui.test_signed_out_sample import share_shell_inputs, single_launch  # noqa: F401 - fixture
from tests.ui_next.test_on_top import Band
from tests.ui_next.test_side_panel_narrow_playback import _render_argb
from tests.ui_next.test_study_page import APP, running

from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.kit.above_all import THROUGH
from polyglotic_desktop.ui_next.main_window import InParts
from polyglotic_desktop.ui_next.study_page import StudyPage


def _check_button(column: CaptionWindow, opened: bool) -> None:
    action = column.controls["transcript"]
    button = column.buttons["transcript"]
    assert column._side_panel_open is opened
    assert action.isChecked() is button.isChecked() is opened
    assert button.accessibleName() == ("Hide side panel" if opened else "Side panel")
    img = _render_argb(button)
    tint = min(img.pixelColor(x, 2).alpha() for x in (8, img.width() - 9))
    assert tint >= 30 if opened else tint < 30, tint


def _check_flags(widget: QWidget, floating: bool) -> None:
    assert widget.isWindow() is floating
    assert widget.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is floating
    assert widget.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating) is floating
    if not floating:
        assert not widget.windowFlags() & THROUGH
        assert widget.windowOpacity() == 1.0


@pytest.mark.parametrize("joined", [False, True])
def test_caption_host_round_trips(qapp: QApplication, joined: bool) -> None:
    store = MemorySettingsStore({"whole_system": True, "history_enabled": False})
    with running(store, joined=joined) as built:
        windows, hub = built.windows, built.hub.window
        caption = windows.windows[APP]
        host = windows.joined_window or caption
        band = Band()
        windows.on_top = band

        def check(docked: bool, opened: bool) -> None:
            qapp.processEvents()
            assert host.in_study is docked
            _check_flags(host, not docked)
            for column in windows.windows.values():
                _check_flags(column, not (joined or docked))
                _check_button(column, opened)
            band.put.clear()
            windows.keep_on_top()
            assert bool(band.put) is (not docked and host.isVisible())

        check(False, False)
        with QSignalBlocker(caption):
            caption.buttons["transcript"].click()
        check(False, False)
        move = host._system_move
        before_parent: list[tuple[bool, bool, bool]] = []
        set_parent = host.setParent

        def reparent(parent: QWidget, flags: Qt.WindowType) -> None:
            before_parent.append((host.isHidden(), move.moving, move.tried))
            set_parent(parent, flags)

        for _ in range(2):
            caption.buttons["transcript"].click()
            check(False, True)
            panel = built.transcripts.side_panels.shown[host]
            panel.hide()
            check(False, False)
            caption.buttons["transcript"].click()
            assert panel.isVisible()
            check(False, True)
            move.moving = move.tried = True
            host.setWindowOpacity(0.5)
            before_parent.clear()
            with patch.object(host, "setParent", reparent):
                panel.popout_button.click()
            assert before_parent == [(True, False, False)]
            check(True, True)
            study = hub.pages["study"]
            assert isinstance(study, StudyPage) and isinstance(study, InParts)
            assert not study.styleSheet() and not study.split.styleSheet()
            assert panel.parentWidget() is study._side
            assert host.parentWidget() is study._captions
            before = hub.theme
            try:
                hub.set_theme(
                    replace(before, tokens={**before.tokens, "BG": "#242823"})
                )
                assert (
                    study.header.styleSheet()
                    == study._controls_bar.styleSheet()
                    == hub.sheet
                )
                assert hub.sheet not in (
                    study.styleSheet(),
                    panel.styleSheet(),
                    host.styleSheet(),
                )
                check(True, True)
            finally:
                hub.set_theme(before)
            study._swap.click()
            check(True, True)
            captions, both, side = study._choice.buttons
            for button, opened in ((captions, False), (side, True), (both, True)):
                button.click()
                check(True, opened)
            for page in ("home", "settings", "study"):
                hub.go_to(page)
                check(True, page == "study")
            hub.hide()
            check(True, False)
            hub.show()
            check(True, True)
            windows.set_locked(True)
            study._pop.click()
            assert host.windowFlags() & THROUGH
            windows.set_locked(False)
            check(False, False)
            for page in ("settings", "study"):
                hub.go_to(page)
                check(False, False)
            study._return.click()
            check(True, True)
            study._pop.click()
            check(False, False)
            caption.buttons["transcript"].click()
            check(False, True)
            assert panel.parentWidget() is host
            panel.close_button.click()
            check(False, False)

        if joined:
            caption.buttons["transcript"].click()
            check(False, True)
            windows.separate()
            for column in windows.windows.values():
                _check_flags(column, True)
                _check_button(column, False)
            windows.join()
            for column in windows.windows.values():
                _check_flags(column, False)
                _check_button(column, False)
        windows.set_captioned([])
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert not built.transcripts.side_panels.shown
        windows.set_captioned([(APP, WHOLE_SYSTEM)])
        qapp.processEvents()
        _check_button(windows.windows[APP], False)


def test_editor_bypasses_host_search_and_keys_defer_reparenting(
    qapp: QApplication,
) -> None:
    with running(
        MemorySettingsStore({"whole_system": True, "history_enabled": False})
    ) as built:
        caption = built.windows.windows[APP]
        panels = built.transcripts.side_panels
        QTest.keyClick(caption, Qt.Key.Key_O)
        assert "study" not in built.hub.window.pages
        qapp.processEvents()
        study = built.hub.window.pages["study"]
        assert isinstance(study, StudyPage) and caption.in_study
        panel = panels.shown[caption]
        panel.tabs["transcript"].click()
        panel.search.setFocus()
        qapp.processEvents()
        with (
            patch.object(panels, "_columns", wraps=panels._columns) as columns,
            patch.object(study, "isAncestorOf", wraps=study.isAncestorOf) as ancestor,
        ):
            QTest.keyClicks(panel.search, "open")
            assert panel.search.text() == "open"
            columns.assert_not_called()
            ancestor.assert_not_called()
        panel.search.clearFocus()
        study._pop.click()
        qapp.processEvents()
        QTest.keyClick(caption, Qt.Key.Key_P)
        assert panel.parentWidget() is study._side
        qapp.processEvents()
        assert panel.parentWidget() is caption and panel.isVisible()
        _check_button(caption, True)


def drive_start(work: str, translated: bool, chosen: bool, show_mic: bool) -> None:
    from polyglotic_desktop.ui.apps_with_sound import AppsWithSound

    stored = {"caption_windows": {"windows": {"player": {"show_mic": True}}}}
    journey = single_launch(
        work,
        {
            "learning": "en",
            "targets": ["en"],
            "first_run_step": "done",
            "whole_system": False,
            "apps": ["player"] if chosen else [],
            "caption_mic": not chosen,
            **(stored if show_mic else {}),
            "window_theme": "light",
            "preset_languages": {"player": {"translate_into": "zh"}},
            "show_translation": translated,
            "long_lines": "display_new_lines",
            "history_enabled": False,
        },
    )
    ready: list[str] = []
    sessions: list[object] = []
    captures: list[str] = []
    follow_mic: list[bool] = []
    seen: dict[str, object] = {
        "startup": ready,
        "sessions": sessions,
        "captures": captures,
        "follow_mic": follow_mic,
    }

    def observe(frame: FrameType, event: str, arg: object) -> None:
        name = frame.f_code.co_qualname
        if event == "return" and name in (
            "wire_transcripts",
            "start_capture.<locals>.follow_songs",
            "start_shortcuts",
            "Sources.seed_titles",
            "CaptionWindows.set_captioned",
            "CaptureSettings.connect",
            "wire_auth.<locals>.start",
            "Sources.follow",
        ):
            ready.append(name)
        if event != "call":
            return
        if name.endswith("RecordingQApplication.exec"):
            # Timers can refresh the app list once the event loop starts.
            sys.setprofile(None)
        elif name == "wire_auth.<locals>.start":
            seen["auth_mic"] = journey.state["desktop"].settings.value.caption_mic
        elif name == "Connection.start_listening":
            settings = frame.f_locals["settings"]
            sessions.append(
                [
                    settings.source_targets,
                    settings.source_spoken,
                    settings.translate_live,
                ]
            )
        elif name == "Sources.follow":
            follow_mic.append(frame.f_locals["value"].caption_mic)
        elif name == "SpeechPipeline.add_source":
            captures.append(frame.f_locals["source"].id)
        elif name == "CaptionWindows.set_captioned" and "ready" not in seen:
            windows = frame.f_locals["self"]
            transcripts = journey.state["interface"].transcripts
            seen["ready"] = ready.copy()
            seen["reading"] = windows.reading == transcripts.is_open
            seen["original"] = windows.original_only
            seen["lines"] = windows.line_choices.long_lines.value
            if chosen:
                seen["label"] = windows.labels["app-1"].name

    def exercise(app: QApplication) -> None:
        desktop = journey.state["desktop"]
        built = journey.state["interface"]
        try:
            if not chosen:
                seen["closed"] = not built.windows.windows
                return
            for when in ("first", "reopened"):
                app.processEvents()
                window = built.windows.windows["player"]
                panel = built.transcripts.side_panels.shown[window]
                seen[when] = [
                    window.label.name,
                    window.choices.target,
                    window.line_choices.long_lines.value,
                    "zh" in window.look.reading_lines,
                    built.transcripts.theme.dark,
                    panel.lifecycle.theme == built.hub.window.theme,
                    panel.isHidden(),
                    window.buttons["transcript"].isChecked(),
                ]
                if when == "first":
                    window.buttons["transcript"].click()
                    desktop.settings.update(apps=())
                    app.processEvents()
                    seen["closed"] = not built.windows.windows
                    desktop.settings.update(apps=("player",))
        finally:
            desktop.quit.trigger()

    app = PlayingApp(
        42, "player", True, SourceCategory.OTHER, known_name="Player title"
    )
    with patch.object(AppsWithSound, "playing_apps", return_value=[app]):
        sys.setprofile(observe)
        try:
            journey.run(exercise, signed_in=True)
        finally:
            sys.setprofile(None)
    send_result(seen)


def _restart(
    tmp_path: Path, *, translated: bool, chosen: bool, show_mic: bool
) -> dict[str, Any]:
    code = (
        "import sys; from tests.ui_next.test_caption_ownership_lifecycle import drive_start; "
        "drive_start(sys.argv[1], *(v == 'True' for v in sys.argv[2:]))"
    )
    return run_journey(tmp_path, code, str(translated), str(chosen), str(show_mic))


@pytest.mark.parametrize(
    ("translated", "show_mic"), [(False, False), (True, False), (True, True)]
)
@pytest.mark.usefixtures("shell_inputs")
def test_restart_matches_reopening(
    tmp_path: Path, translated: bool, show_mic: bool
) -> None:
    seen = _restart(tmp_path, translated=translated, chosen=True, show_mic=show_mic)
    assert len(seen["sessions"]) == 1
    targets, spoken, live = seen["sessions"][0]
    assert targets["app-1"] == (["zh"] if translated else [])
    assert spoken["app-1"] is None
    assert live is translated
    assert seen["auth_mic"] is show_mic
    assert seen["follow_mic"] == [show_mic]
    assert seen["captures"] == (["app-1", "mic"] if show_mic else ["app-1"])
    assert set(seen["ready"]) >= {
        "wire_transcripts",
        "start_capture.<locals>.follow_songs",
        "start_shortcuts",
        "Sources.seed_titles",
    }
    startup = seen["startup"]
    assert (
        startup.index("CaptionWindows.set_captioned")
        < startup.index("CaptureSettings.connect")
        < startup.index("wire_auth.<locals>.start")
        < startup.index("Sources.follow")
    )
    assert seen["reading"] and seen["closed"]
    assert seen["original"] is not translated
    assert seen["lines"] == "display_new_lines"
    assert seen["label"] == "Player title"
    assert (
        seen["first"]
        == seen["reopened"]
        == [
            "Player title",
            "zh" if translated else None,
            "display_new_lines",
            not translated,
            False,
            True,
            True,
            False,
        ]
    )


@pytest.mark.usefixtures("shell_inputs")
def test_restart_without_windows_clears_stale_mic_before_listening(
    tmp_path: Path,
) -> None:
    seen = _restart(tmp_path, translated=False, chosen=False, show_mic=False)
    assert seen["closed"]
    assert seen["sessions"] == []
    assert seen["captures"] == []
    assert seen["auth_mic"] is False
    assert seen["follow_mic"] == [False]
