"""2301 (A9)'s journey: 0.2.0 keeps Instant only, and no presets
(polyglotic-hq DECISIONS #325).

A learner's 0.1.x file named a personal preset and Steady. The real
interface starts from it offscreen, on Everyday's look as the learner last
saved it, on Instant (the founder, 2026-12-06: "Basically just want
everyday mode left over on instant"). Captions show as Instant shows them:
a live update at once, then its finished caption in its place. No preset
or timing control is anywhere: not on the main window, the Settings page
or a caption window's settings. A save keeps every retired key as it was
filed, the presets' maps whole, for a rollback (1663's DELETION-MAP
section 1), with Everyday as the preset. All of it is made up: no
learner's file or audio.
"""

import os
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shiboken6
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel
from tests.ui.fakes import FakeAppList
from tests.ui.test_main_wiring import CHAT, ChangingAppList, FakePipeline, sources_with
from tests.ui_next.made_up import finished_updates, live_update
from tools.settings_corpus.corpus import corpus_cases

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.main import (
    follow_settings,
    listening_settings,
    new_interface,
    wire_caption_windows,
)
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.interface_language import install
from polyglotic_desktop.ui.settings import RETIRED

OWN = "own-1"
OLD_FILE: dict[str, object] = {
    **{
        key: value
        for _, document in corpus_cases()
        for key, value in document.items()
        if key in RETIRED
    },
    "translate_live": False,
    "learning": "zh",
    "targets": ["en"],
    "whole_system": False,
    "apps": ["Chat App"],
    # a personal preset, chosen, with its own values, name and parent:
    # 0.1.x copied its look into the flat settings
    "opacity": 0.45,
    "word_links": "arrows",
    "preset": OWN,
    "own_presets": [OWN],
    "built_ins": 7,
    "preset_values": {
        OWN: {"caption_mode_chosen": "words", "opacity": 0.45, "lyrics": True},
        "everyday": {"opacity": 0.62, "word_links": "hover"},
        "learning": {"caption_mode_chosen": "calm", "caption_path": "acquisition"},
    },
    "preset_names": {OWN: "Evening drama"},
    "preset_parents": {OWN: "learning"},
    # Steady, with its playout's own settings
    "caption_mode_chosen": "words",
    "caption_timing": "words",
    "caption_path": "acquisition",
    "translation_after": 2.0,
    "steady_cards": False,
    "steady_two_zones": False,
    "steady_newest_word": True,
    "steady_words_ahead": "none",
    "video_timing_explained": {"words": "live"},
    # Video's, retired by 2401
    "subtitles": False,
    "subtitle_size": 0.05,
    "subtitle_width": 0.75,
    "video_layout": 1,
    "video_lines_shown": 2,
    # Dormant look, transcript and dictation preferences kept for rollback.
    "caption_arrival": "step",
    "show_hidden_on_speech": False,
    "reading_custom_color": "#123456",
    "quiet_view": True,
    "caption_vibrance": 40,
    "caption_weight": 700,
    "caption_edge": "outline",
    "original_color": "#ffcc00",
    "translation_color": "#00ccff",
    "background_color": "#102030",
    "colour_links_by_word_class": True,
    "link_words_coloured": False,
    "said_in_link_colours": False,
    "translation_in_link_colours": False,
    "caption_font": "Noto Serif",
    "caption_faces": {"ja": "Noto Serif JP"},
    "common_words_only": False,
    "marks_off": True,
    "learning_load": True,
    "history_game_notice_seen": True,
    "call_notices_shown": ["Chat App"],
    "transcript_length": "session",
    "transcript_ask_at_quit": False,
    "dictation_language": "en",
    "dictation_australian": True,
    "type_what": "translation",
    "last_respeak_key": "F9",
    "respeak_key": "F9",
    "respeak_key_v2": "Ctrl+F9",
    "type_theirs": True,
    "legacy_respeaking": True,
    "caption_lab": {"older": 0.75, "future": {"kept": [1, 2]}},
    "changed": ["preset", "caption_mode_chosen", "opacity", "word_links"],
}
"""A made-up 0.1.x file with every retired key and a non-default active preset."""

RETIRED_NAMES = re.compile(
    r"^(presets?\.|timings?\.|settings\.preset|settings_popover\.(bar_)?(timing|preset)"
    r"|caption_window\.(band\.)?(presets?|timings?)$)"
)
"""The object names the presets' and the timings' controls had."""

RETIRED_WORDS = (
    "Steady",
    "Calm",
    "Whole captions",
    "Quick preview",
    "Subtitle blocks",
    "Presets",
    "Customise preset",
    "Save as preset",
    "Next preset",
)
"""The words they showed (the Look's colour presets are the Look's)."""


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    if not app.property("interface_language"):
        app.setProperty("interface_language", "en")
        install(app, "en")
    yield app


@pytest.fixture(autouse=True)
def windows_gone(qapp: QApplication) -> Iterator[None]:
    """The windows the test opened go with it, as at the app's quit."""
    before = set(qapp.topLevelWidgets())
    yield
    for widget in set(qapp.topLevelWidgets()) - before:
        if shiboken6.isValid(widget):
            widget.close()
            shiboken6.delete(widget)
    qapp.processEvents()


def shown_soon(lines: object, wanted: int) -> None:
    """Up to 3 s for `wanted` lines (a busy runner's paint)."""
    for _ in range(150):
        if len(lines()) >= wanted:  # type: ignore[operator]
            return
        QTest.qWait(20)


def retired_controls(app: QApplication) -> list[str]:
    """Every widget there is that names or shows a preset or a timing."""
    found = []
    for widget in app.allWidgets():
        name = widget.objectName()
        if RETIRED_NAMES.match(name):
            found.append(name)
        if isinstance(widget, QAbstractButton | QLabel):
            text = widget.text().replace("&", "")
            if any(
                word == text or text.startswith(f"{word} ") for word in RETIRED_WORDS
            ):
                found.append(f"{type(widget).__name__} {name!r}: {text!r}")
    return found


def test_an_old_preset_and_steady_start_as_instant_and_are_kept_on_disk(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "settings.json"
    filed = JsonSettingsStore(path)
    filed.save(OLD_FILE)
    filed.close()

    # the app starts on the old file, wired as `main` wires it: Instant, no error
    store = JsonSettingsStore(path)
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    sources = sources_with(FakePipeline(), ChangingAppList(CHAT))
    try:
        sources.follow(desktop.settings.value)
        follow_settings(built.windows, desktop, sources)
        value = desktop.settings.value
        assert not hasattr(value, "caption_mode")
        # Everyday's look as last saved, not the personal preset's
        assert (value.opacity, value.word_links) == (0.62, "hover")
        session = listening_settings(value)
        assert session.translate_live  # Acquisition's held translation went
        built.hub.window.resize(960, 680)
        built.hub.window.show()
        picture = built.hub.window.grab()
        assert not picture.isNull() and picture.width() >= 960

        # captions show as Instant shows them
        assert list(built.windows.windows) == ["Chat App"]
        window = built.windows.windows["Chat App"]
        failed: list[Exception] = []  # the canvas logs a paint's error, not raises it
        monkeypatch.setattr(window.canvas, "_log_paint_failure", failed.append)
        window.show()
        assert not hasattr(built.windows, "timing") and not hasattr(window, "timing")
        first, second = finished_updates(2, source=window.source)
        live = live_update(str(first.caption_id), window.source)
        desktop.feed.apply(live)
        shown_soon(lambda: window.view.lines, 1)
        (line,) = window.view.lines
        assert line.live and not line.provisional  # at once, not held or dimmed
        assert line.caption_id == first.caption_id and line.rows
        desktop.feed.apply(first)
        desktop.feed.apply(second)
        shown_soon(lambda: [ln for ln in window.view.lines if not ln.live], 2)
        lines = window.view.lines
        assert [ln.caption_id for ln in lines] == [first.caption_id, second.caption_id]
        assert not any(ln.live or ln.provisional for ln in lines)
        assert not window.grab().isNull()
        window.canvas.repaint()  # and its paint, now
        qapp.processEvents()
        assert not failed, failed
        # drawn on Everyday's look: its word links (the panel's opacity is
        # fixed since Settings was flattened, decision 0306)
        assert window.look.word_links.value == "hover"

        # no preset or timing control anywhere
        assert not hasattr(built.panels, "timing")
        assert not hasattr(built.panels, "presets")
        for gone in ("preset_chip", "timing_chip", "toggle_presets", "toggle_timings"):
            assert not hasattr(window, gone), gone
        built.hub.window.go_to("settings")
        qapp.processEvents()
        window.toggle_settings()
        qapp.processEvents()
        assert retired_controls(qapp) == []

        # a change is saved: every retired key stays as it was filed, on Everyday
        desktop.settings.update(opacity=0.55)
    finally:
        built.close()
        desktop.close()
        store.close()
    saved = JsonSettingsStore(path).load()
    assert saved["opacity"] == 0.55
    changed = saved["changed"]
    assert isinstance(changed, list)
    assert {"preset", "caption_mode_chosen"} <= set(changed)  # as filed
    assert sorted(RETIRED & OLD_FILE.keys()) == sorted(RETIRED)  # names every one
    kept = sorted(RETIRED - {"preset"})
    assert {key: saved.get(key) for key in kept} == {key: OLD_FILE[key] for key in kept}
    assert saved["preset"] == "everyday"
    maps = saved["preset_values"]
    assert isinstance(maps, dict)
    assert maps[OWN]["opacity"] == 0.45  # for a rollback
