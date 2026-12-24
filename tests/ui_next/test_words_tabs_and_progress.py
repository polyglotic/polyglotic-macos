"""Words tabs, navigation and progress."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
from tests.lexicon.sample import chinese_sample, english_sample
from tests.ui.fakes import MemorySettingsStore, tools_for
from tests.ui_next.test_words import open_tab, settle

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.shared import Level, WordStatus
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.views.words import WordShow, WordSort
from polyglotic_desktop.ui_next.word_table import Column
from polyglotic_desktop.ui_next.words_page import WordsPage


def _zh_en() -> tuple[LearningTools, LearningTools]:
    zh = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    zh.vocabulary.set_level(Level("hsk-2025", 0))
    en = tools_for(EnglishDictionary(english_sample()), "en-frequency")
    en.vocabulary.set_level(Level("en-frequency", 0))
    return zh, en


def test_b1_three_tabs_show_filters_sort_and_progress_numbers_only(
    qapp: QApplication,
) -> None:
    zh, _ = _zh_en()
    computer = zh.lookup("电脑")[0]
    football = zh.lookup("足球")[0]
    study = zh.lookup("研究")[0]
    life = zh.lookup("生命")[0]

    # Hear football 5x, computer 2x, study 1x, life 1x
    for i in range(5):
        zh.vocabulary.caption_finished(f"f{i}", zh.words_in("足球"), False)
    for i in range(2):
        zh.vocabulary.caption_finished(f"c{i}", zh.words_in("电脑"), False)
    zh.vocabulary.caption_finished("s0", zh.words_in("研究"), False)
    zh.vocabulary.caption_finished("l0", zh.words_in("生命"), False)

    zh.vocabulary.save(
        computer.entry_id,
        computer.headword,
        computer.traditional,
        computer.reading,
        "computer",
        LookupContext("我的电脑"),
    )
    zh.vocabulary.set_status(study.entry_id, WordStatus.KNOWN)
    zh.vocabulary.set_status(life.entry_id, WordStatus.IGNORED)

    page = WordsPage(zh)
    page.resize(900, 700)
    page.show()
    settle()
    try:
        # Three tabs inside All Saved: Sentences, Words, Transcripts
        open_tab(page, 0)
        assert page.tabs.count() == 3
        assert [page.tabs.tabText(i) for i in range(3)] == [
            "Sentences (0)",
            "Words (1)",
            "Transcripts (0)",
        ]

        # Default Show on Words tab is Saved
        open_tab(page, 1)
        assert page.show_filter.value() is WordShow.SAVED
        assert [i.entry_id for i in page.words.words.items] == [computer.entry_id]

        # Show: Unknown sorted by Most heard replaces Repeated (football 5x before computer 2x)
        page.show_filter.buttons[1].click()  # Unknown
        page.sort_filter.setCurrentIndex(page.sort_filter.findData(WordSort.MOST_HEARD))
        settle()
        unknown_ids = [i.entry_id for i in page.words.words.items]
        assert unknown_ids == [football.entry_id, computer.entry_id]
        assert life.entry_id not in unknown_ids  # Ignored excluded from Unknown

        # Show: Known
        page.show_filter.buttons[2].click()  # Known
        settle()
        assert [i.entry_id for i in page.words.words.items] == [study.entry_id]

        # Show: All includes Ignored
        page.show_filter.buttons[3].click()  # All
        settle()
        all_ids = {i.entry_id for i in page.words.words.items}
        assert all_ids == {
            computer.entry_id,
            football.entry_id,
            study.entry_id,
            life.entry_id,
        }

        # Sort: A–Z
        page.sort_filter.setCurrentIndex(page.sort_filter.findData(WordSort.AZ))
        settle()
        heads = [
            page.rows.text_for("zh", i.entry_id).headword  # type: ignore[union-attr]
            for i in page.words.words.items
        ]
        assert heads == sorted(heads, key=str.casefold)

        # Progress keeps exposure & level only (no WordTable)
        from polyglotic_desktop.ui_next.progress import ProgressPage

        progress = ProgressPage(zh)
        progress.resize(900, 700)
        progress.show()
        settle()
        try:
            assert not progress.findChildren(type(page.words))
            assert progress.level_card.isVisible()
            assert progress.exposure_body is not None
            assert progress.exposure_body.isVisible()
        finally:
            progress.close()
    finally:
        page.close()


def test_b3_unified_across_languages_and_filter_only_when_two_plus(
    qapp: QApplication,
) -> None:
    zh, en = _zh_en()
    computer = zh.lookup("电脑")[0]
    run = en.lookup("run")[0]
    zh.vocabulary.save(
        computer.entry_id, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    en.vocabulary.save(run.entry_id, "run", "", "", "to run", LookupContext(""))
    zh.vocabulary.save_sentence(
        (SentencePart("我的电脑", "My computer", (), "Video"),),
        "我的电脑",
        "My computer",
        "en",
    )
    en.vocabulary.save_sentence(
        (SentencePart("She runs.", "她跑步。", (), "Podcast"),),
        "She runs.",
        "她跑步。",
        "zh",
    )

    # Single language: filter hidden
    single = WordsPage(zh)
    single.resize(900, 700)
    single.show()
    settle()
    try:
        assert not single.language_filter.isVisible()
    finally:
        single.close()

    # Two languages: one list across languages + visible filter
    page = WordsPage([zh, en])
    page.resize(900, 700)
    page.show()
    settle()
    try:
        open_tab(page, 0)
        assert not page.language_filter.isVisible()
        assert set(page.collections_detail.language_chips) == {"__all__", "zh", "en"}
        assert page.tabs.tabText(0) == "Sentences (2)"
        assert page.tabs.tabText(1) == "Words (2)"

        open_tab(page, 1)
        assert {i.language for i in page.words.words.items} == {"zh", "en"}
        # Language tag shown as its own pill when viewing All languages
        assert {i.language_tag for i in page.words.words.items} == {
            "Mandarin",
            "English",
        }

        # Filter to English
        page.language_filter.setCurrentIndex(page.language_filter.findData("en"))
        settle()
        assert page.tabs.tabText(0) == "Sentences (1)"
        assert page.tabs.tabText(1) == "Words (1)"
        assert [i.language for i in page.words.words.items] == ["en"]
        assert all(not i.language_tag for i in page.words.words.items)
    finally:
        page.close()


def test_b4_anki_leaves_words_except_temporary_header_button(
    qapp: QApplication,
) -> None:
    zh, _ = _zh_en()
    computer = zh.lookup("电脑")[0]
    zh.vocabulary.save(
        computer.entry_id, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    page = WordsPage(zh)
    page.resize(900, 700)
    page.show()
    settle()
    try:
        # Quiet header button exists
        assert page.export_anki.isVisible()
        assert page.export_anki.text() == "Export to Anki…"
        assert page.export_anki.property("kind") == "quiet"

        # No Anki card or In deck text anywhere in Words tab or opened word detail
        open_tab(page, 1)
        assert not page.export_anki.isVisible()
        buttons = [
            b.text()
            for b in page.findChildren(QPushButton)
            if b is not page.export_anki
        ]
        assert not any("anki" in t.lower() or "deck" in t.lower() for t in buttons)

        page.open_word(computer.entry_id)
        settle()
        detail_buttons = [b.text() for b in page.word_detail.findChildren(QPushButton)]
        assert not any(
            "anki" in t.lower() or "deck" in t.lower() for t in detail_buttons
        )
    finally:
        page.close()


def test_b5_find_in_history_searches_transcripts_and_stores_nothing(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Find in History from a word row."""
    history_path = tmp_path / "history.sqlite"
    archive = SqliteHistory(history_path, rules=Retention(KeepFor.FOREVER))
    header = SessionHeader(
        "s1",
        "2026-12-01T10:00:00+00:00",
        "2026-12-01T10:05:00+00:00",
        "video",
        "Video",
        "zh",
        "Movie",
        "",
        True,
    )
    try:
        archive.add_session(header)
        archive.add_lines(
            header,
            [
                SessionLine(
                    "s1",
                    1,
                    "2026-12-01T10:00:01+00:00",
                    "我的电脑坏了",
                    "My computer broke",
                )
            ],
        )
    finally:
        archive.close()

    from tests.ui.fakes import FakeAppList, chinese_tools

    from polyglotic_desktop import main
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui_next.history_page import HistoryPage

    store = MemorySettingsStore({"learning": "zh", "history_enabled": True})
    zh_tools = chinese_tools()
    desktop = DesktopApp(store, zh_tools, FakeAppList())
    built = main.new_interface(
        desktop,
        store,
        zh_tools,
        per_app=True,
        archive_path=history_path,
        history_start=KeepFor.FOREVER,
    )
    try:
        hub = built.hub
        history_page = built.history_page
        assert hub.words is not None and isinstance(history_page, HistoryPage)
        computer = zh_tools.lookup("电脑")[0]
        zh_tools.vocabulary.save(
            computer.entry_id,
            computer.headword,
            computer.traditional,
            computer.reading,
            "computer",
            LookupContext(""),
        )
        hub.window.show()
        hub.window.go_to("words")
        hub.words.select_tab(1)
        settle()

        # 1. From word row ⋯ menu
        table = hub.words.words
        more_col = table.words.columns.index(Column.MORE)
        cell = table.visualRect(table.words.index(0, more_col))
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=cell.center())
        settle()
        assert hub.words.menu is not None
        find_action = next(
            a
            for a in hub.words.menu.actions()
            if a.objectName() == "words.action.find_in_history"
        )
        assert find_action.text() == "Find in History"
        find_action.trigger()
        settle()

        assert hub.window.current == "words"
        assert history_page.search.text() == "电脑"
        # Stored nothing new in History's heard_in table
        check = SqliteHistory(history_path, rules=Retention(KeepFor.FOREVER))
        try:
            assert check.heard_in(computer.entry_id) == []
        finally:
            check.close()

        # 2. From opened word detail ⋯ menu
        hub.window.go_to("words")
        hub.words.open_word(computer.entry_id)
        settle()
        hub.words.word_detail.more_button.click()
        settle()
        detail_menu = hub.words.word_detail._menu
        assert detail_menu is not None
        detail_find = next(
            a
            for a in detail_menu.actions()
            if a.objectName() == "words.detail.find_in_history"
        )
        detail_find.trigger()
        settle()

        assert hub.window.current == "words"
        assert history_page.search.text() == "电脑"
        check2 = SqliteHistory(history_path, rules=Retention(KeepFor.FOREVER))
        try:
            assert check2.heard_in(computer.entry_id) == []
        finally:
            check2.close()
    finally:
        built.close()
        desktop.close()


def test_f4_unsave_deletes_heard_in_when_history_off_without_creating_db(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Unsaving deletes heard_in links even when History recording is off (both
    toggled off at runtime and off at launch with an existing archive), and never
    creates a new history database when none exists."""
    from tests.ui.fakes import FakeAppList, chinese_tools

    from polyglotic_desktop import main
    from polyglotic_desktop.core.listening.captions import (
        CaptionKind,
        CaptionUpdate,
        Clause,
        Language,
    )
    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.core.listening.timing import CaptionId
    from polyglotic_desktop.main.qt_listener import QtListener
    from polyglotic_desktop.ui.app import DesktopApp

    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)

    # 1. History on -> heard_in written -> recorder.enabled = False -> unsave deletes it
    history_path = tmp_path / "history_toggle.sqlite"
    tools1 = chinese_tools()
    computer = tools1.lookup("电脑")[0]
    tools1.vocabulary.save(
        computer.entry_id, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    store1 = MemorySettingsStore(
        {
            "apps": ["Video Player"],
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
            "kept_session_notice_shown": True,
        }
    )
    desktop1 = DesktopApp(store1, tools1, FakeAppList())
    iface1 = main.new_interface(
        desktop1,
        store1,
        None,
        per_app=True,
        archive_path=history_path,
        history_start=KeepFor.FOREVER,
    )
    try:
        main.wire_caption_windows(iface1.windows, desktop1, lambda: None)
        main.wire_transcripts(iface1.transcripts, desktop1)
        iface1.windows.set_captioned([("Video Player", SourceId("vid"))])
        listener = QtListener(desktop1, None)
        lang = Language("zh")
        listener.caption_updated(
            CaptionUpdate(
                CaptionId("c1"),
                SourceId("vid"),
                CaptionKind.FINISHED,
                (Clause("我的电脑又卡了。"),),
                lang,
                (lang,),
            )
        )
        settle()
        assert iface1.history is not None
        iface1.history.recorder.flush()

        h_before = SqliteHistory(history_path, rules=Retention(KeepFor.FOREVER))
        try:
            assert len(h_before.heard_in(computer.entry_id)) == 1
        finally:
            h_before.close()

        iface1.history.recorder.enabled = False
        tools1.vocabulary.unsave(computer.entry_id)
        iface1.history.recorder.flush()

        h_after = SqliteHistory(history_path, rules=Retention(KeepFor.FOREVER))
        try:
            assert h_after.heard_in(computer.entry_id) == []
        finally:
            h_after.close()
    finally:
        iface1.close()
        desktop1.close()

    # 2. History OFF at startup, but archive exists with heard_in -> unsave deletes it
    existing_path = tmp_path / "history_existing_off.sqlite"
    seed = SqliteHistory(existing_path, rules=Retention(KeepFor.FOREVER))
    try:
        header = SessionHeader(
            "s1",
            now.isoformat(),
            now.isoformat(),
            "video",
            "Video",
            "zh",
            "Clip",
            "",
            True,
        )
        seed.add_session(header)
        seed.add_lines(
            header,
            [SessionLine("s1", 1, now.isoformat(), "我的电脑又卡了。", "")],
            [(computer.entry_id, 1)],
        )
        assert len(seed.heard_in(computer.entry_id)) == 1
    finally:
        seed.close()

    tools2 = chinese_tools()
    tools2.vocabulary.save(
        computer.entry_id, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    store2 = MemorySettingsStore({"history_enabled": False})
    desktop2 = DesktopApp(store2, tools2, FakeAppList())
    iface2 = main.new_interface(
        desktop2,
        store2,
        tools2,
        per_app=True,
        archive_path=existing_path,
        history_start=None,
    )
    try:
        assert iface2.history is None
        tools2.vocabulary.unsave(computer.entry_id)
        settle()
        check = SqliteHistory(existing_path, rules=Retention(KeepFor.FOREVER))
        try:
            assert check.heard_in(computer.entry_id) == []
        finally:
            check.close()
    finally:
        iface2.close()
        desktop2.close()

    # 3. History OFF at startup, archive does NOT exist -> unsave does NOT create a DB
    absent_path = tmp_path / "history_never_created.sqlite"
    tools3 = chinese_tools()
    tools3.vocabulary.save(
        computer.entry_id, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    store3 = MemorySettingsStore({"history_enabled": False})
    desktop3 = DesktopApp(store3, tools3, FakeAppList())
    iface3 = main.new_interface(
        desktop3,
        store3,
        tools3,
        per_app=True,
        archive_path=absent_path,
        history_start=None,
    )
    try:
        assert iface3.history is None
        tools3.vocabulary.unsave(computer.entry_id)
        settle()
        assert not absent_path.exists()
    finally:
        iface3.close()
        desktop3.close()


def test_f4_server_unsave_and_delete_learning_data_delete_heard_in(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Unsaving from the server or deleting learning data deletes heard_in links
    without re-publishing WordUnsaved back to the server."""
    from datetime import timedelta

    from tests.ui.fakes import FakeAppList, chinese_tools

    from polyglotic_desktop import main
    from polyglotic_desktop.core.learning.vocabulary import VocabularyChanged
    from polyglotic_desktop.core.listening.captions import (
        CaptionKind,
        CaptionUpdate,
        Clause,
        Language,
    )
    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.core.listening.timing import CaptionId
    from polyglotic_desktop.core.shared import WordUnsaved
    from polyglotic_desktop.main.qt_listener import QtListener
    from polyglotic_desktop.ui.app import DesktopApp

    history_path = tmp_path / "history_sync_delete.sqlite"
    tools = chinese_tools()
    computer = tools.lookup("电脑")[0]
    football = tools.lookup("足球")[0]
    tools.vocabulary.save(
        computer.entry_id, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    tools.vocabulary.save(
        football.entry_id, "足球", "足球", "zú qiú", "football", LookupContext("")
    )
    store = MemorySettingsStore(
        {
            "apps": ["Video Player"],
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
            "kept_session_notice_shown": True,
        }
    )
    desktop = DesktopApp(store, tools, FakeAppList())
    iface = main.new_interface(
        desktop,
        store,
        None,
        per_app=True,
        archive_path=history_path,
        history_start=KeepFor.FOREVER,
    )
    published: list[object] = []
    tools.vocabulary.subscribe(
        lambda ev: (
            published.append(ev) if not isinstance(ev, VocabularyChanged) else None
        )
    )
    try:
        main.wire_caption_windows(iface.windows, desktop, lambda: None)
        main.wire_transcripts(iface.transcripts, desktop)
        iface.windows.set_captioned([("Video Player", SourceId("vid"))])
        listener = QtListener(desktop, None)
        lang = Language("zh")
        listener.caption_updated(
            CaptionUpdate(
                CaptionId("c1"),
                SourceId("vid"),
                CaptionKind.FINISHED,
                (Clause("我的电脑和足球。"),),
                lang,
                (lang,),
            )
        )
        settle()
        assert iface.history is not None
        iface.history.recorder.flush()

        # 1. Server WordUnsaved deletes heard_in without re-publishing WordUnsaved
        published.clear()
        future = datetime.now(UTC) + timedelta(minutes=5)
        tools.vocabulary.apply_from_server(
            [WordUnsaved(computer.entry_id, future)], tools.describe
        )
        iface.history.recorder.flush()
        assert published == []

        h1 = SqliteHistory(history_path, rules=Retention(KeepFor.FOREVER))
        try:
            assert h1.heard_in(computer.entry_id) == []
            assert len(h1.heard_in(football.entry_id)) == 1
        finally:
            h1.close()

        # 2. delete_learning_data deletes remaining heard_in links without publishing
        published.clear()
        tools.vocabulary.delete_learning_data()
        iface.history.recorder.flush()
        assert published == []

        h2 = SqliteHistory(history_path, rules=Retention(KeepFor.FOREVER))
        try:
            assert h2.heard_in(football.entry_id) == []
        finally:
            h2.close()
    finally:
        iface.close()
        desktop.close()


def test_f5_opened_word_keeps_tab_and_clicking_any_tab_or_back_closes_word(
    qapp: QApplication,
) -> None:
    """The tab bar stays visible."""
    zh, _ = _zh_en()
    computer = zh.lookup("电脑")[0]
    zh.vocabulary.save(
        computer.entry_id, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    page = WordsPage(zh)
    page.resize(900, 700)
    page.show()
    settle()
    try:
        # 1. Open from Sentences (tab 0) -> tab bar stays with Sentences selected; Back returns to Sentences
        page.select_tab(0)
        settle()
        page.open_word(computer.entry_id)
        settle()
        assert page.tabs.currentIndex() == 0
        assert page._outer.currentIndex() == 2
        page.word_detail.back.click()
        settle()
        assert page._outer.currentIndex() == 1
        assert page.tabs.currentIndex() == 0

        # 2. Open from Words (tab 1) -> clicking Back returns to Words
        page.select_tab(1)
        settle()
        page.open_word(computer.entry_id)
        settle()
        assert page.tabs.currentIndex() == 1
        assert page._outer.currentIndex() == 2
        page.word_detail.back.click()
        settle()
        assert page._outer.currentIndex() == 1
        assert page.tabs.currentIndex() == 1

        # 3. Open from Words (tab 1) -> select_tab(0) closes word to Sentences
        page.open_word(computer.entry_id)
        settle()
        page.select_tab(0)
        settle()
        assert page._outer.currentIndex() == 1
        assert page.tabs.currentIndex() == 0
    finally:
        page.close()


def test_f6_language_tag_is_non_elided_pill_reserving_width_before_heard_elision(
    qapp: QApplication,
) -> None:
    """Under All languages, the language tag is its own pill that is never cut off,
    and its width is reserved before the heard-count text is elided."""
    from PySide6.QtGui import QAction, QFontMetrics

    from polyglotic_desktop.ui_next.kit import style
    from polyglotic_desktop.ui_next.language_tags import (
        TAG_GAP,
        TAG_PAD_X,
        details_with_pills_layout,
        pill_font,
    )
    from polyglotic_desktop.ui_next.main_window import MainWindow
    from polyglotic_desktop.ui_next.word_table import PAD, _font

    zh, en = _zh_en()
    computer = zh.lookup("电脑")[0]
    run_entry = en.lookup("run")[0]
    zh.vocabulary.save(
        computer.entry_id, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    en.vocabulary.save(run_entry.entry_id, "run", "", "", "to run", LookupContext(""))
    for i in range(12):
        zh.vocabulary.caption_finished(f"c{i}", zh.words_in("电脑"), False)
    zh.vocabulary.caption_finished("u1", zh.words_in("电脑"), True)

    style.use_app_text_size("normal")  # 1.3x default app scale
    win = MainWindow(QAction("Quit"))
    page = WordsPage([zh, en])
    win.add_page("words", "Words", page, "top")
    try:
        for width in (760, 900):
            win.resize(width, 700)
            win.show()
            win.go_to("words")
            page.select_tab(1)
            settle()
            table = page.words
            meaning_col = table.words.columns.index(Column.MEANING)
            col_w = table.columnWidth(meaning_col)
            room = max(0, col_w - 2 * PAD)
            assert room > 0
            details_metrics = QFontMetrics(_font(table.font(), 12))
            tag_metrics = QFontMetrics(pill_font(table.font()))
            for item in table.words.items:
                tag = item.language_tag
                assert tag in ("Mandarin", "English")
                assert tag not in item.details and "Chinese" not in item.details
                elided, details_room, placed = details_with_pills_layout(
                    item.details,
                    (tag,),
                    room,
                    details_metrics,
                    tag_metrics,
                    pad_x=style.px(TAG_PAD_X),
                    gap=style.px(TAG_GAP),
                )
                ((pill_x, pill_w),) = placed
                assert pill_w == tag_metrics.horizontalAdvance(tag) + 2 * style.px(
                    TAG_PAD_X
                )
                assert pill_x + pill_w <= room
                if elided:
                    assert details_metrics.horizontalAdvance(elided) <= details_room
            assert not table.grab().isNull()
    finally:
        win.close()
        style.use_app_text_size("smaller")


def test_f7_export_anki_menu_offers_named_export_per_language_under_all_languages(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Under All languages, Export to Anki… offers one named export per language
    instead of silently exporting only the first."""
    zh, en = _zh_en()
    computer = zh.lookup("电脑")[0]
    run_entry = en.lookup("run")[0]
    zh.vocabulary.save(
        computer.entry_id, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    en.vocabulary.save(run_entry.entry_id, "run", "", "", "to run", LookupContext(""))
    page = WordsPage([zh, en])
    page.resize(900, 700)
    page.show()
    settle()
    try:
        assert page._selected_language() is None
        page.export_anki.click()
        settle()
        from PySide6.QtWidgets import QMenu

        menu = page.export_menu
        submenus = {
            a.text(): a.menu() for a in menu.actions() if isinstance(a.menu(), QMenu)
        }
        assert "Chinese" in submenus and "English" in submenus
        en_menu = submenus["English"]
        assert isinstance(en_menu, QMenu)
        en_csv = next(
            (a for a in en_menu.actions() if a.objectName() == "words.export_csv.en"),
            None,
        )
        assert en_csv is not None
        en_deck = next(
            (a for a in en_menu.actions() if a.objectName() == "words.export_deck.en"),
            None,
        )
        assert en_deck is not None
        menu.close()

        # Verify exporting English directly writes the English word, not Chinese
        from polyglotic_desktop.core.learning.vocabulary import AnkiFormat
        from polyglotic_desktop.ui_next.words_page import write_csv

        out = tmp_path / "en.csv"
        page._export_ctrl.export(write_csv, out, AnkiFormat.CSV, en)
        assert page.exporting is not None
        page.exporting.join(timeout=5)
        settle()
        text = out.read_text(encoding="utf-8")
        assert "run" in text and "电脑" not in text
    finally:
        page.close()


def test_unsave_with_history_off_and_no_archive_path_does_not_touch_default_history(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When new_interface is built without an explicit archive_path and with History
    off, unsaving a word must not open or alter the default OS History archive."""
    from tests.ui.fakes import FakeAppList, chinese_tools

    from polyglotic_desktop import main
    from polyglotic_desktop.adapters.sqlite_history import SqliteHistory, history_path
    from polyglotic_desktop.core.history import KeepFor, Retention
    from polyglotic_desktop.ports.history import SessionHeader, SessionLine
    from polyglotic_desktop.ui.app import DesktopApp

    for name in ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    default_db = history_path()
    default_db.parent.mkdir(parents=True, exist_ok=True)
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    tools = chinese_tools()
    computer = tools.lookup("电脑")[0]
    tools.vocabulary.save(
        computer.entry_id, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    archive = SqliteHistory(default_db, rules=Retention(KeepFor.FOREVER))
    try:
        archive.add_lines(
            SessionHeader(
                "default-s1",
                now.isoformat(),
                now.isoformat(),
                "video",
                "Video",
                "zh",
                "Default",
                "",
                False,
            ),
            [SessionLine("default-s1", 1, now.isoformat(), "电脑", "computer", "zh")],
            [(computer.entry_id, 1)],
        )
    finally:
        archive.close()

    store = MemorySettingsStore({"history_enabled": False})
    desktop = DesktopApp(store, tools, FakeAppList())
    iface = main.new_interface(desktop, store, None, per_app=True, history_start=None)
    try:
        tools.vocabulary.unsave(computer.entry_id)
    finally:
        iface.close()
        desktop.close()

    check = SqliteHistory(default_db, rules=Retention(KeepFor.FOREVER), existing=True)
    try:
        assert len(check.heard_in(computer.entry_id)) == 1
    finally:
        check.close()


def test_all_saved_speed_box_compact_and_words_tab_has_no_vertical_gaps(
    qapp: QApplication,
) -> None:
    zh, _ = _zh_en()
    for word, meaning in (
        ("电脑", "computer"),
        ("足球", "football"),
        ("研究", "research"),
    ):
        entry = zh.lookup(word)[0]
        zh.vocabulary.save(
            entry.entry_id,
            entry.headword,
            entry.traditional,
            entry.reading,
            meaning,
            LookupContext(word),
        )
    for idx in range(70):
        text = f"测试句子 {idx}"
        zh.vocabulary.save_sentence(
            (SentencePart(text, f"Test sentence {idx}", (), "Discord"),),
            text,
            f"Test sentence {idx}",
            "zh",
            spoken_language="zh",
        )

    page = WordsPage(zh)
    page.resize(960, 720)
    page.show()
    settle()
    try:
        # Open All Saved -> Sentences (title hidden in embedded Library view).
        from polyglotic_desktop.ui_next.views.collections import ALL_SAVED_ID

        page.collections.open_collection(ALL_SAVED_ID)
        open_tab(page, 0)
        settle()
        assert page.sentences.title is not None and page.sentences.title.isHidden()
        assert page.sentences.speed.width() <= 110
        assert (
            page.sentences.links_button.geometry().left()
            >= page.sentences.speed.geometry().right()
        )

        # Switch to Words (3 rows) after viewing 70 sentences: no blank gaps.
        open_tab(page, 1)
        settle()
        qapp.processEvents()
        assert len(page.words.words.items) == 3
        filter_bottom = page.show_filter.mapTo(
            page.words_card, page.show_filter.rect().bottomLeft()
        ).y()
        count_top = page.words_count_label.mapTo(
            page.words_card, page.words_count_label.rect().topLeft()
        ).y()
        count_bottom = page.words_count_label.mapTo(
            page.words_card, page.words_count_label.rect().bottomLeft()
        ).y()
        table_top = page.words.mapTo(page.words_card, page.words.rect().topLeft()).y()
        assert 0 <= count_top - filter_bottom < 40
        assert 0 <= table_top - count_bottom < 40
    finally:
        page.close()
