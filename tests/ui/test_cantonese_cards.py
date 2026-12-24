"""Look up Cantonese words through the pack and learning tools. Cards show Jyutping and
identify any fallback to the Chinese dictionary (decision 0160)."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton
from tests.lexicon.sample import FakeDictionaryFile
from tests.ui.fakes import (
    FakeAppList,
    MemorySettingsStore,
    close_learner_dictionaries,
    tools_beside,
)
from tests.ui.test_pack_delivery import until
from tests.ui_next.made_up import at_one_moment, finished_updates
from tests.ui_next.test_lookup_card import AREA, mouse, window
from tools.recorded_captions import APP, MIC

from polyglotic_desktop import main
from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.adapters.sqlite_learning import VERSION, open_learning_store
from polyglotic_desktop.core.learning.languages import (
    LearningLanguages,
    Tier,
    tier_of,
)
from polyglotic_desktop.core.learning.levels import LanguageChoices
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.listening.captions import Clause, Language
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.main.pack_start import LearningOffer
from polyglotic_desktop.main.qt_exchange import QtExchange
from polyglotic_desktop.ports.dictionary import EntryRecord
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit.toast import current_toast, hide_toast, toast_text
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.lookup import Lookup, Shows

CANTONESE = FakeDictionaryFile(
    [
        EntryRecord("canto:1", "係", "", "hai⁶", ("(Cantonese) to be",), 2),
        EntryRecord("canto:2", "佢哋", "", "keoi⁵ dei⁶", ("(pronoun) they",), 120),
        EntryRecord("canto:3", "而家", "", "ji⁴ gaa¹", ("now",), 88),
        EntryRecord("canto:4", "佢", "", "keoi⁵", ("he; she",), 9),
    ],
    {
        "係": ["canto:1"],
        "佢哋": ["canto:2"],
        "渠哋": ["canto:2"],
        "而家": ["canto:3"],
        "佢": ["canto:4"],
    },
)
"""A Cantonese pack's entries, as `tools.dictionaries.packs` writes them."""


def test_cantonese_is_a_basic_language_with_its_own_split() -> None:
    assert tier_of("yue") is Tier.BASIC
    assert "han" in main.pack_reader("0.1.8").splits
    # a card on a Cantonese row offers Cantonese, not Chinese
    assert LearningLanguages.of("en", ("zh",)).asks_about("yue") == "yue"


def tools_with(
    cantonese_pack: Path, data: Path, learned: tuple[str, ...]
) -> Iterator[LearningTools]:
    folder = cantonese_pack.parent
    yue, yue_file = main.open_pack(cantonese_pack, "yue")
    found, store = main.learner_tools(folder, True, data, {"yue": yue})
    languages = LearningLanguages.of("en", learned)
    beside = tools_beside(found, folder, data, languages)
    found.set_choices(LanguageChoices(), {c: LanguageChoices() for c in languages.all})
    try:
        yield found
    finally:
        for each in (store, *(s for _, s in beside)):
            each.close()
        close_learner_dictionaries(found)
        yue_file.close()


@pytest.fixture
def tools(
    qapp: QApplication, cantonese_pack: Path, memory_learning_data: Path
) -> Iterator[LearningTools]:
    """English main; Chinese learned too; Cantonese's pack here, not learned."""
    yield from tools_with(cantonese_pack, memory_learning_data, ("zh",))


@pytest.fixture
def learner(
    qapp: QApplication, cantonese_pack: Path, memory_learning_data: Path
) -> Iterator[LearningTools]:
    """English main; Chinese and Cantonese learned, Cantonese's pack here."""
    yield from tools_with(cantonese_pack, memory_learning_data, ("zh", "yue"))


def shown(tools: LearningTools, word: str, row: str) -> Lookup:
    lookup = Lookup(tools)
    at = (row.index(word), row.index(word) + len(word))
    lookup.show(word, LookupContext(row), True, at, "yue")
    return lookup


def test_a_cantonese_word_gets_a_cantonese_card(tools: LearningTools) -> None:
    """The Cantonese pack treats 佢哋 as one word."""
    row = "佢哋而家係"
    assert tools.word_at(row, 1, "yue") == (0, 2)
    card = shown(tools, "佢哋", row).card()
    assert card.shows is Shows.ENTRY and card.basic and card.language == "yue"
    assert [(r.reading, r.senses[0]) for r in card.readings] == [
        ("keoi⁵ dei⁶", "(pronoun) they")
    ]
    assert card.answered_by == ""
    card = shown(tools, "係", row).card()
    assert [r.reading for r in card.readings] == ["hai⁶"]


def test_a_word_the_pack_hasnt_got_is_chinese_dictionarys_and_says_so(
    tools: LearningTools,
) -> None:
    card = shown(tools, "北京", "佢哋喺北京").card()
    assert card.shows is Shows.ENTRY and card.answered_by == "zh"


def test_learned_cantonese_keeps_its_own_learning_data(learner: LearningTools) -> None:
    """A pack language learned has tools of its own (decision 0175): the
    card's word is the learner's, with a status, and the row is counted as
    Cantonese - never as Chinese (`learns`)."""
    lookup = shown(learner, "而家", "佢哋而家")
    card = lookup.card()
    assert card.shows is Shows.ENTRY
    entry = lookup.entry()
    assert entry is not None and entry.entry_id == "canto:3"
    own = learner.of("yue")
    assert own is not learner and own.language == "yue"
    assert own.learns("yue") and not own.learns("zh")
    pack = own.dictionary
    assert isinstance(pack, BasicDictionary)
    assert pack.words("佢哋而家") == [(0, 2), (2, 4)]  # its split: han


def test_links_are_judged_by_cantonese_words_and_their_ranks(
    tools: LearningTools,
) -> None:
    """Use Cantonese ranks for links even when the learner studies only Chinese."""
    row = "佢哋而家係"
    words = tools.words_in(row, "yue")
    assert [(w.start, w.end, w.entry.entry_id) for w in words] == [
        (0, 2, "canto:2"),
        (2, 4, "canto:3"),
        (4, 5, "canto:1"),
    ]
    knows = tools.knowledge_of("yue")
    assert knows is not None
    # links from the 100th word: 佢哋 (120th) is past it, 而家 and 係 aren't
    known = [row[w.start : w.end] for w in words if knows.needs_no_link(w.entry, 100)]
    assert known == ["而家", "係"]


@pytest.fixture
def learning_data(tmp_path: Path, _learning_schema: bytes) -> Path:
    """Save routing is checked by reopening each language's own file."""
    for code in ("en", "zh", "yue"):
        main.learning_file(tmp_path, code).write_bytes(_learning_schema)
    return tmp_path


def test_caption_save_keeps_cantonese_and_mandarin_apart_when_only_translation_shows(
    qapp: QApplication, learning_data: Path, cantonese_pack: Path
) -> None:
    """The real caption Save action follows the spoken caption even when it is hidden."""
    translations = {
        "yue": "It is fine in Cantonese.",
        "zh-hant": "It is fine in Mandarin.",
    }
    with contextmanager(tools_with)(
        cantonese_pack, learning_data, ("zh", "yue")
    ) as learner:
        windows = CaptionWindows(None, MIC, lambda: [AREA], learner=learner)
        try:
            windows.set_look(replace(windows.look, show_original=False))
            windows.set_captioned([("app", APP)])
            shown = window(windows)
            at_one_moment(shown)
            shown.set_language("en")
            shown.set_spoken_language(None)
            shown.setGeometry(480, 600, 960, 360)
            shown.show()
            updates = finished_updates(8)
            relevant = {}
            for code, update in zip(translations, updates[5:7], strict=True):
                language = Language(code)
                relevant[update.caption_id] = replace(
                    update,
                    language=language,
                    languages_heard=(language,),
                    clauses=(Clause("今天很好", {Language("en"): translations[code]}),),
                )
            for update in updates:
                windows.apply(relevant.get(update.caption_id, update))
            qapp.processEvents()
            shown.canvas.repaint()

            for key in relevant:
                line, _, bounds = next(
                    item for item in shown.canvas.placed if item[0].caption_id == key
                )
                assert [row.kind for row in line.rows] == [RowKind.TRANSLATION]
                at = QPointF(shown.width() - 45, bounds.center().y() + shown.canvas.y())
                mouse(shown, "move", at, held=False)
                qapp.processEvents()
                assert (
                    shown.hovered_line == line.key
                    and shown.line_save_button.isVisible()
                )
                shown.line_save_button.click()
                qapp.processEvents()
                if shown.save_strip is not None and shown.save_strip.isVisible():
                    shown.save_strip.save_button.click()
                    qapp.processEvents()
        finally:
            hide_toast()
            windows.close()

    for code, translation in (
        ("yue", translations["yue"]),
        ("zh", translations["zh-hant"]),
    ):
        with closing(
            open_learning_store(main.learning_file(learning_data, code))
        ) as store:
            (saved,) = store.saved_sentences()
            assert saved.original == "今天很好"
            assert saved.translation == translation
            assert saved.translation_language == "en"
    with closing(open_learning_store(main.learning_file(learning_data, "en"))) as store:
        assert not store.saved_sentences()


def test_cantonese_and_traditional_mandarin_words_reopen_in_their_own_store(
    qapp: QApplication, learning_data: Path, cantonese_pack: Path
) -> None:
    with contextmanager(tools_with)(
        cantonese_pack, learning_data, ("zh", "yue")
    ) as learner:
        lookup = Lookup(learner)
        for code, word in (("yue", "而家"), ("zh-hant", "電腦")):
            lookup.show(word, LookupContext(word), True, language=code)
            assert lookup.card().shows is Shows.ENTRY
            assert lookup.save() is not None

    for code, word in (("yue", "而家"), ("zh", "电脑")):
        with closing(
            open_learning_store(main.learning_file(learning_data, code))
        ) as store:
            (saved,) = store.load().saved_words
            assert saved.headword == word
    with closing(open_learning_store(main.learning_file(learning_data, "en"))) as store:
        assert not store.load().saved_words


@contextmanager
def without_a_pack(
    folder: Path, data: Path, profiles: MemorySettingsStore
) -> Iterator[tuple[CaptionWindows, LearningTools, main.Hub]]:
    tools, primary = main.learner_tools(folder, True, data)
    desktop = DesktopApp(profiles, tools, FakeAppList())
    windows = CaptionWindows(profiles, MIC, lambda: [AREA], learner=tools)
    panels = main.Panels(desktop.settings, windows)
    assert desktop.apps is not None
    hub = main.Hub(desktop, windows, panels, desktop.apps, True)
    exchange = QtExchange(tools, desktop, data)
    opened: list[BackgroundLearningStore] = []

    def visible_in_words(other: LearningTools, store: BackgroundLearningStore) -> None:
        opened.append(store)
        hub.language_opened(other)

    exchange.start_pack_opening(visible_in_words, main.pack_learner_tools)
    offer = LearningOffer(desktop.settings)
    windows.sentence_vocabulary = partial(exchange.sentence_vocabulary, offer)
    exchange.open_learned_packs(desktop.settings.value.learning_languages, (), set())
    try:
        yield windows, tools, hub
    finally:
        exchange.finish_pending_sentence_saves()
        hide_toast()
        windows.close()
        hub.close()
        exchange.close_learning(primary, opened)
        desktop.close()
        QApplication.processEvents()
        hub.window.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.mark.parametrize("surface", ["caption", "transcript"])
@pytest.mark.parametrize("retry", [False, True])
def test_the_first_cantonese_sentence_reopens_in_words_without_a_dictionary(
    qapp: QApplication,
    tmp_path: Path,
    bundled_dictionaries: Path,
    _learning_schema: bytes,
    surface: str,
    retry: bool,
) -> None:
    # The first Cantonese save must create its file. English is already open
    # when the user saves, and both languages must survive the restart.
    data = tmp_path
    main.learning_file(data, "en").write_bytes(_learning_schema)
    path = main.learning_file(data, "yue")
    if retry:
        with closing(sqlite3.connect(":memory:")) as newer:
            newer.execute(f"PRAGMA user_version = {VERSION + 1}")
            refused = newer.serialize()
        path.write_bytes(refused)

    folder = bundled_dictionaries
    profiles = MemorySettingsStore({"learning": "en"})
    with without_a_pack(folder, data, profiles) as (windows, tools, _):
        assert "yue" not in tools.also and "yue" not in tools.basic
        windows.set_captioned([("app", APP)])
        shown = window(windows)
        at_one_moment(shown)
        shown.set_language("en")
        shown.set_spoken_language(None)
        shown.setGeometry(480, 600, 960, 360)
        shown.show()
        updates = finished_updates(7)
        selected = replace(
            updates[-2],
            language=Language("yue"),
            languages_heard=(Language("yue"),),
            clauses=(Clause("隻船泊咗喺碼頭", {Language("en"): "The boat docked."}),),
        )
        updates[-2] = selected
        for update in updates:
            windows.apply(update)
        transcripts = (
            Transcripts(windows, profiles, learner=tools, areas=lambda: [AREA])
            if surface == "transcript"
            else None
        )
        try:
            if transcripts is not None:
                for update in updates:
                    transcripts.apply(update)
                transcripts.show("app")
                panel = transcripts.side_panels.shown[shown]
                panel.select_tab("transcript")
                panel.resize(480, 600)
                canvas = panel.canvas
                qapp.processEvents()
                canvas.repaint()
                bounds = next(
                    rect
                    for line, rect in canvas.placed
                    if line.caption_id == selected.caption_id
                )
                QTest.mouseMove(canvas, bounds.topLeft().toPoint())
                QTest.mouseMove(canvas, bounds.center().toPoint())
                save = canvas.findChild(
                    QToolButton, "transcript_window.line_actions.save"
                )
                assert save is not None and save.isVisible()
                QTest.mouseClick(save, Qt.MouseButton.LeftButton)
                qapp.processEvents()
                if panel.save_strip is None:
                    panel.canvas.save_line(
                        next(
                            line
                            for line in panel.canvas.lines
                            if line.caption_id == selected.caption_id
                        )
                    )
                    qapp.processEvents()
                if panel.save_strip is not None:
                    panel.save_strip.save_button.click()
                    qapp.processEvents()
                if not retry:
                    until(lambda: "yue" in tools.also, seconds=5)
            else:
                qapp.processEvents()
                shown.canvas.repaint()
                line, _, bounds = next(
                    item
                    for item in shown.canvas.placed
                    if item[0].caption_id == selected.caption_id
                )
                mouse(
                    shown,
                    "move",
                    QPointF(shown.width() - 45, bounds.center().y() + shown.canvas.y()),
                    held=False,
                )
                assert (
                    shown.hovered_line == line.key
                    and shown.line_save_button.isVisible()
                )
                shown.line_save_button.click()
                if shown.save_strip is not None and shown.save_strip.isVisible():
                    shown.save_strip.save_button.click()
                shown.line_save_button.click()  # one in-flight click, one stored sentence

            if retry:
                until(lambda: toast_text() == "Couldn't save it — Retry", seconds=5)
                assert path.read_bytes() == refused
                assert not tools.vocabulary.sentences and "yue" not in tools.also
                path.unlink()
                toast = current_toast()
                assert toast is not None
                QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
                until(lambda: "yue" in tools.also, seconds=5)
        finally:
            if transcripts is not None:
                transcripts.close()
        assert not tools.vocabulary.sentences

    with closing(open_learning_store(path)) as yue:
        (kept,) = yue.saved_sentences()
        assert (
            kept.original == "隻船泊咗喺碼頭" and kept.translation == "The boat docked."
        )
    assert profiles.values["also_learning"] == ["yue"]

    with without_a_pack(folder, data, profiles) as (_, tools, hub):
        until(lambda: "yue" in tools.also, seconds=5)
        hub.window.show()
        hub.window.nav_buttons["words"].click()
        assert hub.words is not None
        assert [l.language for l in hub.words.learners] == ["en", "yue"]
        assert hub.words.open_sentence("yue", kept.id) == 0
        items = [
            hub.words.language_filter.itemText(i)
            for i in range(hub.words.language_filter.count())
        ]
        assert any("Cantonese" in item for item in items)
        assert "yue" not in tools.basic and not tools.vocabulary.sentences
