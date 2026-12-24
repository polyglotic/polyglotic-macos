"""Release timing gate for MainWindow Light <-> Dark theme switching."""

from __future__ import annotations

import gc
import time
from dataclasses import asdict
from pathlib import Path

import pytest
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication
from tests.budget_judge import Sampled, within
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import tools_for
from tests.ui_next.test_home import home as make_home

from polyglotic_desktop.adapters.sqlite_collections import SqliteCollections
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.collections import CollectionKind
from polyglotic_desktop.core.history import AppCategory, KeepFor, Retention
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.entries import DEFAULT_CHINESE_SCHEME
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ports.history import SessionHeader
from polyglotic_desktop.ui.theme import MARGIN, palette
from polyglotic_desktop.ui_next.collections.page import TranscriptEntry
from polyglotic_desktop.ui_next.exposure.exposure_page import ExposurePage
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.home import Picker
from polyglotic_desktop.ui_next.views.panels import LookView
from polyglotic_desktop.ui_next.words_page import WordsPage

THEME_SWITCH_HOME = Budget(
    "theme_switch_home", 50.0, "Light/Dark MainWindow.set_theme on Home"
)
THEME_SWITCH_LIBRARY = Budget(
    "theme_switch_library",
    50.0,
    "Light/Dark MainWindow.set_theme on Library (12 collections + History)",
)
THEME_SWITCH_PROGRESS = Budget(
    "theme_switch_progress", 50.0, "Light/Dark MainWindow.set_theme on Progress"
)
THEME_SWITCH_SETTINGS = Budget(
    "theme_switch_settings", 50.0, "Light/Dark MainWindow.set_theme on Settings"
)


def _header(idx: int) -> SessionHeader:
    return SessionHeader(
        id=f"ts-{idx:03d}",
        started_at=f"2026-12-22T{idx % 24:02d}:{idx % 60:02d}:00Z",
        ended_at=f"2026-12-22T{idx % 24:02d}:{min(59, idx % 60 + 5):02d}:00Z",
        app_category=AppCategory.VIDEO.value,
        source_id="video",
        languages="zh",
        title=f"Episode {idx}",
        notes="",
        keep=False,
    )


def _measure_switches(
    window: MainWindow,
    qapp: QApplication,
    dark: style.Theme,
    light: style.Theme,
    label: str,
    rounds: int = 6,
) -> Sampled:
    # Warm both cached QSS strings before measuring steady-state switches.
    warm: list[float] = []
    for target in (light, dark):
        t0 = time.perf_counter()
        window.set_theme(target)
        qapp.processEvents()
        warm.append((time.perf_counter() - t0) * 1000.0)

    times: list[float] = []
    collecting = gc.isenabled()
    gc.disable()
    try:
        for i in range(rounds):
            target = light if i % 2 == 0 else dark
            t0 = time.perf_counter()
            window.set_theme(target)
            qapp.processEvents()
            times.append((time.perf_counter() - t0) * 1000.0)
    finally:
        if collecting:
            gc.enable()
    sample = Sampled(tuple(times), tuple(warm))
    print(f"\ntheme_switch_{label}: {sample.describe()}")
    return sample


@pytest.mark.timing
def test_mainwindow_theme_switch_within_budget_across_pages(
    qapp: QApplication, tmp_path: Path
) -> None:
    prev = style.current()
    dark = style.Theme(dict(style.MARGIN_DARK), MARGIN.heading_family, dark=True)
    light = style.Theme(asdict(palette("light")), MARGIN.heading_family, dark=False)
    style.use(dark)

    history = SqliteHistory(
        tmp_path / "history.sqlite", rules=Retention(KeepFor.FOREVER)
    )
    store = SqliteCollections(tmp_path / "collections.sqlite")
    tools = tools_for(ChineseDictionary(chinese_sample()), DEFAULT_CHINESE_SCHEME.id)
    for i in range(30):
        history.add_session(_header(i))
    for i in range(12):
        col = store.create_collection(f"Topic {i}")
        store.add_item(col.id, CollectionKind.TRANSCRIPT, "zh", f"ts-{i:03d}")

    home_page, _cmds = make_home(Picker())
    words_page = WordsPage(tools)
    history_page = HistoryPage(
        history, retention=Retention(KeepFor.FOREVER), learner=tools
    )
    words_page.use_collection_store(
        store,
        transcripts_provider=lambda: tuple(
            TranscriptEntry(f"ts-{i:03d}", "zh", f"Episode {i}", pinned=True)
            for i in range(12)
        ),
    )
    words_page.attach_history_page(history_page)
    words_page.show_collections()
    progress_page = ExposurePage()
    settings_page = SettingsPage(look=LookView(CaptionLook()))
    settings_page.show_section("look")

    window = MainWindow(QAction("Quit"))
    window.add_page("home", "Home", home_page)
    window.add_page("words", "Library", words_page, "top", 720)
    window.add_page("learning", "Progress", progress_page, "top", 720)
    window.add_page("settings", "Settings", settings_page, "foot")
    window.resize(1100, 740)
    window.show()
    qapp.processEvents()
    try:
        for key, budget in (
            ("home", THEME_SWITCH_HOME),
            ("words", THEME_SWITCH_LIBRARY),
            ("learning", THEME_SWITCH_PROGRESS),
            ("settings", THEME_SWITCH_SETTINGS),
        ):
            window.go_to(key)
            qapp.processEvents()

            def take(page_key: str = key) -> Sampled:
                return _measure_switches(window, qapp, dark, light, page_key)

            within(budget, take)
    finally:
        history_page._close_session()
        window.close()
        window.deleteLater()
        qapp.processEvents()
        store.close()
        history.close()
        style.use(prev)
