"""Each key learning language's journey through the app's own parts, once
its rules are the language table's (polyglotic-hq 2403, 1721 section 2.7):
its dictionary opened as `main` opens it (`main.open_pack`'s word split
by the table's kind, `main.learner_tools`, `main.tools_beside`), a real
caption window offscreen with its reading line on, a made-up caption fed
in, the words found where a click finds them, one word looked up on the
real lookup, and the window grabbed. What it saw: the reading line (or
none), the faces the caption is drawn in, the word boundaries and the
card. Made-up captions and made-up packs; no learner's data."""

import shutil
import time
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QWidget
from tests.lexicon.sample import FakeDictionaryFile, english_sample
from tests.lexicon.test_stress import RUSSIAN
from tests.test_sqlite_dictionary import write_sample
from tests.ui.fakes import tools_beside
from tests.ui.test_dictionary_fallbacks import pack
from tests.ui_next.test_caption_window import areas

from polyglotic_desktop import main
from polyglotic_desktop.adapters.sqlite_dictionary import (
    SqliteDictionary,
    write_dictionary,
)
from polyglotic_desktop.core.learning.languages import LearningLanguages
from polyglotic_desktop.core.learning.levels import LanguageChoices
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.lexicon.stress import MARK
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ports.dictionary import EntryRecord
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.recorded_captions import APP, MIC, clause, finished
from polyglotic_desktop.ui_next import fonts
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, WindowChoices
from polyglotic_desktop.ui_next.views.lookup import Lookup, Shows

READINGS_WAIT_SEC = 10.0
"""How long a reading line may take to come: a dictionary's words are read
off the interface's thread (`reading_lines.source_of`)."""


def made_up(name: str, *words: tuple[str, str, str, str]) -> FakeDictionaryFile:
    """A pack of `words` (headword, marked form, reading, meaning)."""
    records = [
        EntryRecord(f"{name}:{n}", word, marked, reading, (meaning,), 100 + n)
        for n, (word, marked, reading, meaning) in enumerate(words)
    ]
    return FakeDictionaryFile(records, {r.headword: [r.entry_id] for r in records})


JAPANESE = made_up(
    "jmdict",
    ("友達", "", "ともだち", "friend"),
    ("東京", "", "とうきょう", "Tokyo"),
    ("飲む", "", "のむ", "to drink"),
)


@dataclass(frozen=True)
class Journey:
    """One language's journey, and what it should see."""

    code: str
    said: str
    """The made-up caption, said in the language."""
    words: dict[int, tuple[int, int]]
    """A place in `said` -> the word a click there finds (start, end)."""
    looked_up: tuple[int, int]
    """The word looked up, by its place in `said`."""
    above: tuple[str, ...]
    """The reading line's first readings over what was said (() for none);
    for Russian's marks, the letters each mark is over."""
    face: str
    """The script its captions' faces are chosen by (`fonts`' keys)."""
    reading: str = ""
    """How the card's first reading starts ("" for not checked)."""
    pack: FakeDictionaryFile | None = None
    """Its pack (None: a full dictionary of the app's own)."""
    translation: str = "made up"
    into: str = "en"


JOURNEYS = (
    Journey(
        "en", "They keep running", {0: (0, 4), 6: (5, 9), 12: (10, 17)}, (5, 9),
        ("DHAY", "KEEP", "RUN-ing"), "latin", translation="他们一直跑", into="zh",
    ),
    Journey(
        "ja", "友達と東京で飲みました", {1: (0, 2), 4: (3, 5)}, (3, 5),
        ("ともだち", "とうきょう", "の"), "ja", "とうきょう", JAPANESE,
    ),
    Journey(
        "es", "Una casa grande", {5: (4, 8), 10: (9, 15)}, (4, 8), (), "latin",
        pack=made_up("wiktes", ("una", "", "", "a"), ("casa", "", "", "house"),
                     ("grande", "", "", "big")),
    ),
    Journey(
        "ru", "Молоко и руку", {2: (0, 6), 10: (9, 13)}, (9, 13), ("о", "у"),
        "cyrl", "ру́ку", RUSSIAN,  # the form's own stress
    ),
    Journey(
        "ko", "한국어 국물", {1: (0, 3), 4: (4, 6)}, (4, 6),
        ("hangugeo", "gungmul"), "ko",
        pack=made_up("wiktko", ("한국어", "", "", "Korean"), ("국물", "", "", "soup")),
    ),
    Journey(
        "zh", "电脑足球", {1: (0, 2), 2: (2, 4)}, (0, 2),
        ("diàn", "nǎo", "zú", "qiú"), "zh", "diàn",
    ),
    Journey(
        "fr", "L'homme mange", {0: (0, 2), 3: (2, 7), 9: (8, 13)}, (2, 7), (),
        "latin",
        pack=made_up("wiktfr", ("homme", "", "", "man"), ("mange", "", "", "eats")),
    ),
    Journey(
        "de", "Das Haus ist groß", {5: (4, 8), 14: (13, 17)}, (4, 8), (), "latin",
        pack=made_up("wiktde", ("das", "", "", "the"), ("Haus", "", "", "house"),
                     ("ist", "", "", "is"), ("groß", "", "", "big")),
    ),
    Journey(
        "pt", "A casa azul", {3: (2, 6), 8: (7, 11)}, (2, 6), (), "latin",
        pack=made_up("wiktpt", ("casa", "", "", "house"), ("azul", "", "", "blue")),
    ),
    Journey(
        "it", "L'uomo canta", {0: (0, 2), 3: (2, 6), 8: (7, 12)}, (2, 6), (),
        "latin",
        pack=made_up("wiktit", ("uomo", "", "", "man"), ("canta", "", "", "sings")),
    ),
    Journey(
        "vi", "Tôi học tiếng Việt", {1: (0, 3), 10: (8, 18), 15: (8, 18)}, (8, 18),
        (), "vi",
        pack=made_up("wiktvi", ("tôi", "", "", "I"), ("học", "", "", "to study"),
                     ("tiếng", "", "", "sound"), ("Việt", "", "", "Viet"),
                     ("tiếng Việt", "", "", "Vietnamese")),
    ),
    Journey(
        "ar", "هذا كتاب", {1: (0, 3), 5: (4, 8)}, (4, 8), (), "ar",
        "كِتَاب  kitāb",
        made_up("wiktar", ("هذا", "", "hādhā", "this"), ("كتاب", "كِتَاب", "kitāb", "book")),
    ),
)  # fmt: skip
"""The 12 key learning languages (polyglotic-hq: en, ja, es, ru, ko, zh, fr,
de, pt, it, vi, ar). What each should see is written out here, not asked
of the language table."""

SOUNDS = {"they": "DHAY", "keep": "KEEP", "running": "RUN-ing"}
"""English's respellings, as the English dictionary's file keeps them."""
MADE: list[QWidget] = []


def close_made() -> None:
    """Windows go before the learning stores they hold (`test_stress_shown`)."""
    while MADE:
        made = MADE.pop()
        if shiboken6.isValid(made):
            made.close()
            made.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def dictionaries(folder: Path) -> Path:
    """The app's own two dictionaries: CC-CEDICT's sample and ECDICT's, its
    English words respelled."""
    folder.mkdir()
    write_sample(folder / "cedict.sqlite")
    english = english_sample()
    write_dictionary(
        folder / "ecdict.sqlite",
        {"dictionary": "ecdict"},
        list(english.by_id.values()),
        english.forms,
        lemmas=english.lemmas,
        form_readings=SOUNDS,
    )
    return folder


@contextmanager
def opened(journey: Journey, tmp_path: Path) -> Iterator[LearningTools]:
    """The learner's tools as `main` opens them, with `journey`'s language
    learned: Chinese's or English's own dictionary as the main one, or a
    pack beside English's, opened by `main.open_pack`."""
    folder = dictionaries(tmp_path / "dictionaries")
    packs: dict[str, BasicDictionary] = {}
    files: list[SqliteDictionary] = []
    if journey.pack is not None:
        if journey.code == "ja":
            import sudachidict_small

            system = (
                Path(sudachidict_small.__file__).parent / "resources" / "system.dic"
            )
            shutil.copyfile(system, folder / main.JAPANESE_DICTIONARY)
        path = pack(folder, f"made-{journey.code}", journey.code, journey.pack)
        packs[journey.code], file = main.open_pack(path, journey.code)
        files.append(file)
    data = tmp_path / "data"
    found, store = main.learner_tools(folder, journey.code != "zh", data, packs)
    if journey.pack is None:
        languages = LearningLanguages.of(journey.code)
    else:
        languages = LearningLanguages.of("en", (journey.code,))
    beside = tools_beside(found, folder, data, languages)
    found.set_choices(LanguageChoices(), {c: LanguageChoices() for c in languages.all})
    found.prepare()  # reads ahead, as `main` has it once the window is up
    try:
        yield found
    finally:
        close_made()
        for each in (store, *(s for _, s in beside)):
            each.close()
        for opened_file in files:
            opened_file.close()


def window(tools: LearningTools, journey: Journey) -> CaptionWindow:
    """A caption window, `journey`'s reading line on if it has one, over
    every word (not only those past what's known)."""
    lines = (journey.code,) if journey.above else ()
    look = CaptionLook(reading_lines=lines, reading_past=False, respelling_past=False)
    shown = CaptionWindow(
        "Discord.exe", APP, WindowChoices(), SourceLabel("Discord", "#4dd0e1"),
        mic=MIC, areas=areas, learner=tools,
    )  # fmt: skip
    MADE.append(shown)
    shown.set_look(look)
    shown.show()
    shown.resize(900, 460)
    return shown


def above(shown: CaptionWindow) -> list[str]:
    """What the reading line shows over what was said: each reading, or for
    marks on their letters, the letter each is over."""
    QApplication.processEvents()
    shown.canvas.repaint()
    return [
        row.row.text[placed.start] if placed.text == MARK else placed.text
        for _, laid, _ in shown.canvas.placed
        for row in laid.rows
        if row.row.kind is RowKind.ORIGINAL
        for placed in row.above
    ]


def families(shown: CaptionWindow) -> list[str]:
    """The faces what was said is drawn in, first to last."""
    return [
        family
        for _, laid, _ in shown.canvas.placed
        for row in laid.rows
        if row.row.kind is RowKind.ORIGINAL
        for family in row.layout.font().families()
    ]


@pytest.mark.parametrize("journey", JOURNEYS, ids=[j.code for j in JOURNEYS])
def test_a_caption_in_each_key_language_is_read_split_and_looked_up(
    qapp: QApplication, tmp_path: Path, journey: Journey
) -> None:
    said = unicodedata.normalize("NFC", journey.said)
    with opened(journey, tmp_path) as tools:
        shown = window(tools, journey)
        for n in range(3):
            shown.view.apply(
                finished(
                    f"{journey.code}{n}",
                    clause(said, journey.translation, into=Language(journey.into)),
                    language=Language(journey.code),
                )
            )
        shown.apply_changed(new_caption=True)

        # the reading line, or none
        seen = above(shown)
        deadline = time.monotonic() + READINGS_WAIT_SEC
        while journey.above and not seen and time.monotonic() < deadline:
            time.sleep(0.05)
            seen = above(shown)
        assert seen[: len(journey.above)] == list(journey.above), seen
        if not journey.above:
            assert seen == []

        # drawn in its script's faces
        assert fonts.script(journey.code) == journey.face
        drawn = families(shown)
        assert drawn, "nothing of what was said was laid out"
        assert set(fonts.own(journey.face)) <= set(drawn), drawn

        # the words a click finds
        found = {at: tools.word_at(said, at, journey.code) for at in journey.words}
        assert found == journey.words

        # one word looked up
        start, end = journey.looked_up
        word = said[start:end]
        lookup = Lookup(tools)
        lookup.show(word, LookupContext(said), True, journey.looked_up, journey.code)
        card = lookup.card()
        assert card.shows is Shows.ENTRY, card
        assert card.word == word
        if journey.pack is not None:
            assert card.basic and card.language == journey.code
        if journey.reading:
            assert card.readings and card.readings[0].reading.startswith(
                journey.reading
            ), card.readings

        # and the window grabbed, as the learner would see it
        assert not shown.grab().isNull()
