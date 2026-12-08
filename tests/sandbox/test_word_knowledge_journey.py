"""One word-knowledge model, as a learner meets it (2402, polyglotic-hq 1721
section 2.6, with 1663's U5): the real app, offscreen, over a made-up
profile on disk - a learner of 1,000 words with a saved word, a word they
said they know, and the keys and rows an older version kept for the cut
learning load, window and quiet view. A caption comes in; a word it dots
as new is clicked in the caption window and marked known on its lookup
card; Words, Learning and the caption window then all say what the one
model says. Then the binding migration rule (1663 section 1): another
setting saved and the app closed, every retired key is on disk as it was,
and the saved words, statuses and the old load's rows load again.

Synthetic data only (RULES #26, #30): the sample dictionary with made-up
ranks, made-up settings and learning files in the test's own folder."""

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from tests.learning.fakes import Clock
from tests.lexicon.sample import chinese_sample
from tests.ui.test_main_wiring import ChangingAppList
from tests.ui_next.test_lookup_card import click, find

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.learning.knowing import Ink
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.shared import EntryFacts, EntryId, WordStatus
from polyglotic_desktop.main import new_interface
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.captions import CaptionFeed
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.recorded_captions import APP, MIC, clause, finished
from polyglotic_desktop.ui_next.caption_layout import Mark

RANKS = {"人": 5, "这个": 20, "电脑": 1200, "游戏": 1300, "研究": 1400, "足球": 1500}
"""A learner of 1,000 words: 人 and 这个 known by the line; 电脑, 游戏 and
研究 just past it, in the window; 足球 too, saved."""
LINE = "这个人研究电脑游戏足球"
ZH = Language("zh")

RETIRED: dict[str, object] = {
    "learning_load": {"zh": {"counting": "day", "size": 480, "step": 6}},
    "language_choices": {"zh": {"links": "off", "window": 2000}},
    "quiet_words": ["curriculum", "load"],
    "quiet_view": True,
    "colour_links_by_word_class": True,
}
"""What an older version kept for the cut load, window and quiet view's
load (at valid, non-default values)."""
SETTINGS: dict[str, object] = {
    "learning": "zh",
    "word_links": "colours",
    **RETIRED,
}


def dictionary() -> ChineseDictionary:
    found = ChineseDictionary(chinese_sample(frequency_ranks=RANKS))
    found.prepare()
    return found


def opened(
    path: Path, words: ChineseDictionary
) -> tuple[Vocabulary, SqliteLearningStore]:
    """The learner's vocabulary over the learning file on disk, as the app
    opens it, and the file's store (to close)."""

    def facts(entry_id: EntryId, scheme: str) -> EntryFacts | None:
        entry = words.entry(entry_id)
        return entry.facts(scheme) if entry else None

    store = SqliteLearningStore(path)
    return Vocabulary(store, facts, "hsk-2025", Clock(), placed=words.words_past), store


def entry_of(words: ChineseDictionary, word: str) -> EntryId:
    return words.lookup(word)[0].entry_id


def load_rows(path: Path) -> list[tuple[str, int]]:
    db = sqlite3.connect(path)
    try:
        return list(db.execute("SELECT entry_id, stage FROM load_words"))
    finally:
        db.close()


@pytest.fixture
def profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The made-up profile: settings and learning files, as an older
    version left them; History's database in the test's folder too."""
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    (tmp_path / "settings.json").write_text(
        json.dumps(SETTINGS, indent=2), encoding="utf-8"
    )
    words = dictionary()
    before, learning = opened(tmp_path / "learning.sqlite", words)
    before.set_known_words(1000)
    football = words.lookup("足球")[0]
    before.save(
        football.entry_id,
        football.headword,
        football.traditional,
        football.reading,
        "football",
        "saved",
        LookupContext(LINE),
    )
    before.set_status(entry_of(words, "研究"), WordStatus.KNOWN)
    learning.close()
    db = sqlite3.connect(tmp_path / "learning.sqlite")
    db.execute(
        "INSERT INTO load_words (entry_id, standing, stage, meetings, by_hand,"
        " place, entered_at) VALUES (?, 'in', 2, 3, 0, 1300, '2026-11-20T09:00:00+00:00')",
        (str(entry_of(words, "游戏")),),
    )
    db.commit()
    db.close()
    yield tmp_path


@pytest.mark.parametrize(
    ("marks_off", "common_words_only"),
    [(True, True), (False, True), (False, False)],
    ids=("old-off", "old-a-few", "old-every"),
)
def test_a_word_marked_known_from_a_caption_reads_the_same_everywhere(
    qapp: QApplication,
    profile: Path,
    marks_off: bool,
    common_words_only: bool,
) -> None:
    retired = {
        **RETIRED,
        "marks_off": marks_off,
        "common_words_only": common_words_only,
    }
    (profile / "settings.json").write_text(
        json.dumps({**SETTINGS, **retired}, indent=2), encoding="utf-8"
    )
    words = dictionary()
    vocab, learning = opened(profile / "learning.sqlite", words)
    tools = LearningTools(vocab, words)
    store = JsonSettingsStore(profile / "settings.json")
    desktop = DesktopApp(store, tools, ChangingAppList())
    built = new_interface(desktop, store, tools, per_app=True)
    windows = built.windows
    try:
        # what the profile holds is what the app reads
        assert vocab.line is not None and vocab.knowledge.known_words == 1000
        assert [w.entry_id for w in vocab.saved_words] == [entry_of(words, "足球")]
        research = vocab.knowledge.known(words.lookup("研究")[0].facts("hsk-2025"))
        assert research.status is WordStatus.KNOWN and research.ink is Ink.MASTERED

        # a caption: counted as the feed counts it, and shown in a window
        update = finished("c1", clause(LINE, "This person studies computer games."))
        CaptionFeed(CaptionHistory(your_sources=[MIC]), tools).apply(update)
        windows.set_captioned([("app", APP)])
        windows.apply(update)
        shown = windows.windows["app"]
        shown.setGeometry(480, 600, 960, 360)
        qapp.processEvents()
        shown.canvas.repaint()
        line = shown.canvas.placed[-1][0]

        def marks() -> list[Mark]:
            return list(shown.marks(line, 0))

        assert all(mark[2].underlineStyle().name != "DotLine" for mark in marks())
        word = "电脑"
        entry = entry_of(words, word)
        facts = words.lookup(word)[0].facts(vocab.scheme)
        assert vocab.knowledge.known(facts).status is WordStatus.NEW

        # clicked in the caption window, marked known on its card
        card = windows.card
        assert card is not None
        _, point = find(shown, word)
        click(shown, point)
        assert card.request is not None and card.request.word == word
        card.do("known")
        qapp.processEvents()

        # the one model says known, and so does every surface
        known = vocab.knowledge.known(facts)
        assert (known.status, known.ink) == (WordStatus.KNOWN, Ink.MASTERED)
        assert card.model.card().status is WordStatus.KNOWN  # the lookup card
        assert entry in vocab.met_entries(WordStatus.KNOWN)  # Words' known tab
        assert entry not in vocab.met_entries(WordStatus.NEW)
        heard = {f.entry_id: status for f, status in vocab.met_words()}
        assert heard[entry] is WordStatus.KNOWN  # Learning's heard words
        shown.canvas.repaint()
        assert all(mark[2].underlineStyle().name != "DotLine" for mark in marks())

        # A later caption reads the changed learner state through the real
        # window path. The retired file values cannot restore Quiet or
        # class colours; ordinary paired links remain the visible style.
        later = finished("c2", clause(LINE, "This person studies computer games."))
        CaptionFeed(CaptionHistory(your_sources=[MIC]), tools).apply(later)
        windows.apply(later)
        qapp.processEvents()
        shown.canvas.repaint()
        line = shown.canvas.placed[-1][0]
        assert all(mark[2].underlineStyle().name != "DotLine" for mark in marks())
        assert "quiet" not in shown.controls
        assert not hasattr(shown.look, "colour_links_by_word_class")
        assert shown.controls["links"].text() == "Word links"
        for met, status in vocab.met_words():  # each surface reads the model
            assert status is vocab.knowledge.status(met), met.entry_id
        assert vocab.needs_no_link(facts)

        # another setting saved: a save of the whole file
        desktop.settings.update(interface_text_size=120)
        store.flush()
    finally:
        built.close()
        desktop.close()
        store.close()
        learning.close()

    saved = json.loads((profile / "settings.json").read_text(encoding="utf-8"))
    assert saved["interface_text_size"] == 120  # the file was written
    for key, value in retired.items():
        assert json.dumps(saved[key], sort_keys=True) == json.dumps(
            value, sort_keys=True
        ), key

    # the learning data loads again, the old load's rows with it
    again, learning = opened(profile / "learning.sqlite", dictionary())
    try:
        assert again.line is not None and again.knowledge.known_words == 1000
        assert [w.entry_id for w in again.saved_words] == [entry_of(words, "足球")]
        for each in (word, "研究"):
            record = again.status_of_entry(entry_of(words, each))
            assert record.status is WordStatus.KNOWN and record.is_learners_own, each
    finally:
        learning.close()
    assert load_rows(profile / "learning.sqlite") == [(str(entry_of(words, "游戏")), 2)]
