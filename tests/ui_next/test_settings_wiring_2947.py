"""Project 2947: wire 2944's side-panel default tab and per-language link limits.

Both tests drive the real production wiring (`DesktopApp` + `new_interface` +
`wire_caption_windows` + `wire_transcripts`) through Settings' UI controls and
verify live effect without a restart, as well as persistence across reopen.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import shiboken6
from PySide6.QtCore import QEvent
from PySide6.QtGui import QTextCharFormat
from PySide6.QtWidgets import QApplication, QSplitter
from tests.lexicon.sample import FakeDictionaryFile, chinese_sample
from tests.ui.fakes import FakeAppList, MemorySettingsStore, tools_for
from tools.recorded_captions import clause, finished

from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.lexicon.entries import ENGLISH_FREQUENCY
from polyglotic_desktop.core.listening.captions import (
    MANDARIN,
    Clause,
    Language,
    WordLink,
)
from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM
from polyglotic_desktop.main import (
    Interface,
    QtListener,
    new_interface,
    second_languages,
    wire_caption_windows,
    wire_transcripts,
)
from polyglotic_desktop.ports.dictionary import EntryRecord
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.caption_layout import LINK_MARK
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.side_panel import SidePanel

APP = "system"
ENGLISH = Language("en")


@contextmanager
def _running(
    store: MemorySettingsStore, tools: LearningTools | None = None
) -> Iterator[Interface]:
    desktop = DesktopApp(store, tools, FakeAppList())
    built = new_interface(desktop, store, tools, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    wire_transcripts(built.transcripts, desktop)
    built.windows.set_look(built.panels.look.value)
    built.windows.set_second_languages(second_languages(desktop.settings.value))
    built.windows.set_captioned([(APP, WHOLE_SYSTEM)])
    desktop.set_connection(ConnectionState.LISTENING)
    built.hub.window.resize(1100, 680)
    built.hub.window.show()
    QApplication.processEvents()
    try:
        yield built
    finally:
        desktop.close()
        built.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _pick_combo_data(combo: object, value: object) -> None:
    index = combo.findData(value)  # type: ignore[attr-defined]
    assert index >= 0, f"choice {value!r} not found in combo"
    combo.setCurrentIndex(index)  # type: ignore[attr-defined]
    combo.activated.emit(index)  # type: ignore[attr-defined]
    QApplication.processEvents()


def _linked_texts(window: CaptionWindow, line_index: int, row: int = 0) -> list[str]:
    line = window.view.lines[line_index]
    text = line.rows[row].text
    return [
        text[start:end]
        for start, end, fmt in window.marks(line, row)
        if isinstance(fmt, QTextCharFormat) and fmt.hasProperty(LINK_MARK)
    ]


def _bilingual_tools() -> LearningTools:
    zh = tools_for(
        ChineseDictionary(
            chinese_sample(frequency_ranks={"人": 200, "电脑": 1500, "研究": 4000})
        ),
        "hsk-2025",
    )
    zh.vocabulary.set_known_words(1000)

    en_records = [
        EntryRecord("ecdict:people", "people", "", "", ("n. people",), 200),
        EntryRecord("ecdict:computer", "computer", "", "", ("n. computer",), 1500),
        EntryRecord("ecdict:research", "research", "", "", ("n. research",), 4000),
    ]
    en_file = FakeDictionaryFile(
        en_records, {r.headword: [r.entry_id] for r in en_records}
    )
    en = tools_for(EnglishDictionary(en_file), ENGLISH_FREQUENCY.id)
    en.vocabulary.set_known_words(1000)
    zh.learn_beside(en)
    return zh


def test_side_panel_default_tab_saved_and_used_by_panel_and_study_while_keeping_session_pick(
    qapp: QApplication,
) -> None:
    """Choosing a default Side panel tab in Settings saves it, opens the Side
    panel and Study on that tab, and still lets the learner's own pick within
    the session win until the default changes or a new session starts."""
    store = MemorySettingsStore({"whole_system": True, "history_enabled": False})

    with _running(store) as built:
        listener = QtListener(built.hub.desktop, None)
        listener.caption_updated(
            finished(
                "tab-1",
                clause("电脑研究。", "Computer research."),
                source=WHOLE_SYSTEM,
            )
        )
        qapp.processEvents()

        settings_page = built.hub.settings
        settings_page.show_section("sessions")
        qapp.processEvents()
        combo = settings_page.sessions_extras.side_panel_tab
        assert combo.currentData() == "saved"

        # Change default tab to Words via the real Settings control.
        _pick_combo_data(combo, "words")
        assert store.values.get("side_panel_tab") == "words"
        assert built.hub.desktop.settings.value.side_panel_tab == "words"

        # Side panel opens on the newly chosen default tab (even after _prepare_panels).
        caption = built.windows.windows[APP]
        caption.controls["transcript"].trigger()
        qapp.processEvents()
        panel = caption.findChild(SidePanel)
        assert panel is not None and panel.isVisible()
        assert panel.tabs["words"].isChecked()

        # Learner picks Transcript within this session: closing/reopening and
        # opening Study keep the learner's own pick.
        panel.tabs["transcript"].click()
        qapp.processEvents()
        assert panel.tabs["transcript"].isChecked()

        caption.controls["transcript"].trigger()
        qapp.processEvents()
        assert panel.isHidden()
        caption.controls["transcript"].trigger()
        qapp.processEvents()
        assert panel.isVisible()
        assert panel.tabs["transcript"].isChecked()

        built.hub.window.live_strips[0].click()
        qapp.processEvents()
        assert built.hub.window.current == "study"
        split = built.hub.window.findChild(QSplitter, "study.divider")
        assert split is not None
        assert split.findChild(SidePanel) is panel
        assert panel.tabs["transcript"].isChecked()

    # Reopen from the same store: Settings shows Words, and Study opens directly on Words.
    with _running(store) as reopened:
        listener = QtListener(reopened.hub.desktop, None)
        listener.caption_updated(
            finished(
                "tab-2",
                clause("电脑研究。", "Computer research."),
                source=WHOLE_SYSTEM,
            )
        )
        qapp.processEvents()

        assert reopened.hub.settings.sessions_extras.side_panel_tab.currentData() == (
            "words"
        )
        reopened.hub.window.live_strips[0].click()
        qapp.processEvents()
        assert reopened.hub.window.current == "study"
        study_panel = reopened.hub.window.findChild(SidePanel)
        assert study_panel is not None and study_panel.isVisible()
        assert study_panel.tabs["words"].isChecked()

        # Changing the setting live in the session applies on the next open.
        reopened.hub.window.go_to("settings")
        reopened.hub.settings.show_section("sessions")
        qapp.processEvents()
        _pick_combo_data(
            reopened.hub.settings.sessions_extras.side_panel_tab, "transcript"
        )
        assert store.values.get("side_panel_tab") == "transcript"
        caption = reopened.windows.windows[APP]
        caption.controls["transcript"].trigger()
        qapp.processEvents()
        live_panel = caption.findChild(SidePanel)
        assert live_panel is not None and live_panel.isVisible()
        assert live_panel.tabs["transcript"].isChecked()


def test_per_language_link_limits_saved_and_applied_live_to_caption_window_links(
    qapp: QApplication,
) -> None:
    """Choosing a per-language link limit in Settings saves it into
    `language_choices` and updates the open caption window's links for that
    language immediately without a restart, leaving other languages untouched."""
    store = MemorySettingsStore(
        {
            "whole_system": True,
            "history_enabled": False,
            "learning": "zh",
            "also_learning": ["en"],
            "second_languages": {"en": "zh"},
            "word_links": WordLinks.ARROWS.value,
            "word_link_coverage": LinkChoice.PAST_KNOWN.value,
        }
    )

    with _running(store, tools=_bilingual_tools()) as built:
        listener = QtListener(built.hub.desktop, None)
        zh_clause = Clause(
            "人电脑研究",
            {ENGLISH: "people computer research"},
            {
                ENGLISH: (
                    WordLink((0, 1), (0, 6), key=True, confidence=0.95),
                    WordLink((1, 3), (7, 15), key=True, confidence=0.95),
                    WordLink((3, 5), (16, 24), key=True, confidence=0.95),
                )
            },
        )
        en_clause = Clause(
            "people computer research",
            {MANDARIN: "人电脑研究"},
            {
                MANDARIN: (
                    WordLink((0, 6), (0, 1), key=True, confidence=0.95),
                    WordLink((7, 15), (1, 3), key=True, confidence=0.95),
                    WordLink((16, 24), (3, 5), key=True, confidence=0.95),
                )
            },
        )
        listener.caption_updated(
            finished("zh-1", zh_clause, language=MANDARIN, source=WHOLE_SYSTEM)
        )
        listener.caption_updated(
            finished("en-1", en_clause, language=ENGLISH, source=WHOLE_SYSTEM)
        )
        qapp.processEvents()

        caption = built.windows.windows[APP]
        # Both languages start at level 1,000 ("Your level"): rank 200 hidden,
        # ranks 1,500 and 4,000 linked.
        assert _linked_texts(caption, 0) == ["电脑", "研究"]
        assert _linked_texts(caption, 1) == ["computer", "research"]

        settings_page = built.hub.settings
        settings_page.show_section("words")
        qapp.processEvents()
        combos = settings_page.word_links.link_limit_combos
        assert set(combos) == {"zh", "en"}
        zh_combo = combos["zh"]
        assert zh_combo.currentData() is None

        # Raise Chinese's limit to 2,000: 电脑 (1,500) drops out immediately,
        # English stays at its level (1,000), and the combo stays alive.
        _pick_combo_data(zh_combo, 2000)
        assert shiboken6.isValid(zh_combo)
        assert zh_combo.currentData() == 2000
        assert store.values.get("language_choices") == {"zh": {"links_from": 2000}}
        assert _linked_texts(caption, 0) == ["研究"]
        assert _linked_texts(caption, 1) == ["computer", "research"]

        # Raise Chinese's limit to 5,000: 研究 (4,000) drops out too.
        _pick_combo_data(zh_combo, 5000)
        assert _linked_texts(caption, 0) == []
        assert _linked_texts(caption, 1) == ["computer", "research"]

        # Return Chinese to Your level (None): level 1,000 governs again.
        _pick_combo_data(zh_combo, None)
        assert store.values.get("language_choices") == {}
        assert _linked_texts(caption, 0) == ["电脑", "研究"]

        # Persist 2,000 for Chinese and verify reload into a fresh interface.
        _pick_combo_data(zh_combo, 2000)

    with _running(store, tools=_bilingual_tools()) as reopened:
        assert (
            reopened.hub.settings.word_links.link_limit_combos["zh"].currentData()
            == 2000
        )
        assert (
            reopened.hub.settings.word_links.link_limit_combos["en"].currentData()
            is None
        )
        listener = QtListener(reopened.hub.desktop, None)
        zh_clause = Clause(
            "人电脑研究",
            {ENGLISH: "people computer research"},
            {
                ENGLISH: (
                    WordLink((0, 1), (0, 6), key=True, confidence=0.95),
                    WordLink((1, 3), (7, 15), key=True, confidence=0.95),
                    WordLink((3, 5), (16, 24), key=True, confidence=0.95),
                )
            },
        )
        listener.caption_updated(
            finished("zh-2", zh_clause, language=MANDARIN, source=WHOLE_SYSTEM)
        )
        qapp.processEvents()
        caption = reopened.windows.windows[APP]
        assert _linked_texts(caption, 0) == ["研究"]
