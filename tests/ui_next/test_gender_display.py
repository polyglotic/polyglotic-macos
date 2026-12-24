"""Language-specific gender articles and labels across dictionary and learning
views."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QStyleOptionViewItem
from tests.learning.fakes import Clock, MemoryLearningStore
from tests.learning.test_anki_export import read_like_anki
from tests.lexicon.test_basic import FakeSplit
from tests.test_anki_package import read_apkg
from tests.ui_next.test_lookup_view import Learner

from polyglotic_desktop.adapters.anki_package import GenankiDeckWriter
from polyglotic_desktop.adapters.sqlite_dictionary import (
    SqliteDictionary,
    write_dictionary,
)
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.vocabulary import (
    AnkiFormat,
    EntryText,
    Vocabulary,
)
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.lexicon.entries import DictionarySense
from polyglotic_desktop.core.shared import EntryId, WordStatus
from polyglotic_desktop.core.shared.genders import (
    definite_article,
    gender_abbr,
    gender_tag,
    language_from_entry_id,
    with_article,
)
from polyglotic_desktop.ports.dictionary import EntryRecord, Gender
from polyglotic_desktop.ports.word_classes import WordClass
from polyglotic_desktop.ports.word_split import SplitWord
from polyglotic_desktop.ui.learning import LearningTools, describe_entry
from polyglotic_desktop.ui_next.heard_lines import WordDetailView
from polyglotic_desktop.ui_next.lookup_card import LookupCard, _Painted
from polyglotic_desktop.ui_next.views.lookup import (
    Card,
    Lookup,
    Reading,
    Shows,
    copy_text,
)
from polyglotic_desktop.ui_next.views.words import (
    MultiWordRows,
    WordRows,
    WordText,
    word_text,
)
from polyglotic_desktop.ui_next.word_table import Item, WordTable, word_subline
from polyglotic_desktop.ui_next.words_page import write_csv, write_deck


def _de_records() -> tuple[EntryRecord, ...]:
    noun = ((WordClass.NOUN,),)
    verb = ((WordClass.VERB,),)
    return (
        EntryRecord(
            EntryId("wiktde:Hund"),
            "Hund",
            "",
            "/hʊnt/",
            ("dog",),
            frequency_rank=500,
            sense_classes=noun,
            sense_dialects=("",),
            genders=(Gender.MASCULINE,),
        ),
        EntryRecord(
            EntryId("wiktde:Katze"),
            "Katze",
            "",
            "/ˈkatsə/",
            ("cat",),
            frequency_rank=600,
            sense_classes=noun,
            sense_dialects=("",),
            genders=(Gender.FEMININE,),
        ),
        EntryRecord(
            EntryId("wiktde:Haus"),
            "Haus",
            "",
            "/haʊ̯s/",
            ("house",),
            frequency_rank=200,
            sense_classes=noun,
            sense_dialects=("",),
            genders=(Gender.NEUTER,),
        ),
        EntryRecord(
            EntryId("wiktde:Ferien"),
            "Ferien",
            "",
            "/ˈfeːʁiən/",
            ("holidays",),
            frequency_rank=1500,
            sense_classes=noun,
            sense_dialects=("",),
            genders=(Gender.PLURAL_ONLY,),
        ),
        EntryRecord(
            EntryId("wiktde:Virus"),
            "Virus",
            "",
            "/ˈviːʁʊs/",
            ("virus",),
            frequency_rank=1800,
            sense_classes=noun,
            sense_dialects=("",),
            genders=(Gender.MASCULINE, Gender.NEUTER),
        ),
        EntryRecord(
            EntryId("wiktde:See-1"),
            "See",
            "",
            "/zeː/",
            ("lake",),
            frequency_rank=900,
            sense_classes=noun,
            sense_dialects=("",),
            genders=(Gender.MASCULINE,),
        ),
        EntryRecord(
            EntryId("wiktde:See-2"),
            "See",
            "",
            "/zeː/",
            ("sea",),
            frequency_rank=950,
            sense_classes=noun,
            sense_dialects=("",),
            genders=(Gender.FEMININE,),
        ),
        EntryRecord(
            EntryId("wiktde:laufen"),
            "laufen",
            "",
            "/ˈlaʊ̯fn̩/",
            ("to run",),
            frequency_rank=300,
            sense_classes=verb,
            sense_dialects=("",),
            genders=(),
        ),
    )


@pytest.fixture(scope="module")
def german_pack(tmp_path_factory: pytest.TempPathFactory) -> Path:
    pack_path = tmp_path_factory.mktemp("german") / "wiktde.sqlite"
    records = _de_records()
    by_word: dict[str, list[str]] = {}
    for rec in records:
        by_word.setdefault(rec.headword, []).append(rec.entry_id)
    write_dictionary(
        pack_path,
        {"dictionary": "wiktde", "language": "de"},
        records,
        by_word,
        lemmas={"Hunde": "Hund"},
    )

    return pack_path


GermanTools = tuple[BasicDictionary, Vocabulary, LearningTools]


@pytest.fixture
def german_tools(german_pack: Path, request: pytest.FixtureRequest) -> GermanTools:
    reader = SqliteDictionary(german_pack)
    request.addfinalizer(reader.close)
    split = FakeSplit({"Hunde": SplitWord(0, 5, ("Hund",))})
    dictionary = BasicDictionary(reader, split, "de")
    vocab = Vocabulary(
        MemoryLearningStore(),
        lambda eid, scheme: (
            e.facts(scheme) if (e := dictionary.entry(eid)) is not None else None
        ),
        "frequency",
        Clock(),
    )
    tools = LearningTools(vocab, dictionary, deck_writer=GenankiDeckWriter())
    return dictionary, vocab, tools


def test_gender_article_and_tag_helpers() -> None:
    assert definite_article("de", (Gender.MASCULINE,)) == "der"
    assert definite_article("de-DE", (Gender.FEMININE,)) == "die"
    assert definite_article("de", (Gender.NEUTER,)) == "das"
    assert definite_article("de", (Gender.PLURAL_ONLY,)) == "die"
    assert definite_article("de", (Gender.NEUTER, Gender.MASCULINE)) == "der/das"
    assert gender_tag("de", (Gender.PLURAL_ONLY,)) == "die (pl.)"

    assert definite_article("es", (Gender.MASCULINE,)) == "el"
    assert definite_article("es-419", (Gender.FEMININE,)) == "la"
    assert definite_article("es", (Gender.FEMININE, Gender.PLURAL_ONLY)) == "las"
    assert gender_tag("es", (Gender.FEMININE, Gender.PLURAL_ONLY)) == "las (f. pl.)"

    assert definite_article("fr", (Gender.MASCULINE,)) == "le"
    assert definite_article("fr", (Gender.FEMININE,)) == "la"
    assert definite_article("fr", (Gender.MASCULINE, Gender.PLURAL_ONLY)) == "les"
    assert gender_tag("fr", (Gender.MASCULINE, Gender.PLURAL_ONLY)) == "les (m. pl.)"

    assert definite_article("pt_BR", (Gender.MASCULINE,)) == "o"
    assert definite_article("pt", (Gender.FEMININE,)) == "a"
    assert definite_article("pt", (Gender.MASCULINE, Gender.PLURAL_ONLY)) == "os"
    assert gender_tag("pt", (Gender.FEMININE, Gender.PLURAL_ONLY)) == "as (f. pl.)"

    assert definite_article("nl", (Gender.COMMON,)) == "de"
    assert definite_article("nl", (Gender.MASCULINE, Gender.FEMININE)) == "de"
    assert definite_article("nl", (Gender.NEUTER,)) == "het"
    assert gender_tag("nl", (Gender.PLURAL_ONLY,)) == "de (pl.)"
    assert definite_article("sv", (Gender.COMMON,)) == "en"
    assert definite_article("sv", (Gender.NEUTER,)) == "ett"

    # Short grammatical labels where articles depend on sound or are absent
    assert definite_article("it", (Gender.MASCULINE,)) == ""
    assert gender_tag("it", (Gender.MASCULINE,)) == "m."
    assert gender_tag("it", (Gender.FEMININE, Gender.PLURAL_ONLY)) == "f. pl."
    assert definite_article("ru", (Gender.NEUTER,)) == ""
    assert gender_abbr((Gender.MASCULINE, Gender.NEUTER)) == "m./n."
    assert gender_tag("ru", (Gender.NEUTER,)) == "n."
    assert gender_tag("pl", (Gender.FEMININE,)) == "f."
    assert gender_tag("", ()) == ""
    assert with_article("de", "Hund", (Gender.MASCULINE,)) == "der Hund"
    assert with_article("it", "libro", (Gender.MASCULINE,)) == "libro"
    assert with_article("de", "laufen", ()) == "laufen"
    assert language_from_entry_id("wiktde:Hund") == "de"
    assert language_from_entry_id("wiktes:casa") == "es"
    assert language_from_entry_id("wiktnl:huis") == "nl"


def test_entry_facts_and_lookup_copy_text_thread_genders(
    german_tools: GermanTools,
) -> None:
    dictionary, vocab, _tools = german_tools
    hund = dictionary.entry(EntryId("wiktde:Hund"))
    assert hund is not None
    assert hund.genders == (Gender.MASCULINE,)
    assert hund.facts("frequency").genders == (Gender.MASCULINE,)
    assert describe_entry(dictionary, hund.entry_id) == EntryText(
        "Hund", "", "/hʊnt/", "dog", (Gender.MASCULINE,)
    )

    learner = Learner(
        vocabulary=vocab,
        dictionary=dictionary,  # type: ignore[arg-type]
        basic={"de": dictionary},
    )

    # Inflected plural "Hunde" resolves to lemma "Hund" with masculine gender
    inflected = Lookup(learner)
    inflected.show(
        "Hunde", LookupContext("Die Hunde laufen"), pinned=False, language="de"
    )
    inflected_card = inflected.card()
    assert inflected_card.shows is Shows.ENTRY
    assert inflected_card.base == "Hund  /hʊnt/"
    assert inflected_card.readings[0].genders == (Gender.MASCULINE,)
    assert copy_text(inflected_card) == "Hunde\nder: dog"

    # Homograph "See" preserves distinct genders on its two readings
    lookup = Lookup(learner)
    lookup.show("See", LookupContext("Am See"), pinned=True, language="de")
    see_card = lookup.card()
    assert [r.genders for r in see_card.readings] == [
        (Gender.MASCULINE,),
        (Gender.FEMININE,),
    ]
    copied = copy_text(see_card)
    assert "der · /zeː/: lake" in copied
    assert "die · /zeː/: sea" in copied

    # Verb "laufen" has no gender
    lookup.show("laufen", LookupContext("Wir laufen"), pinned=True, language="de")
    verb_card = lookup.card()
    assert verb_card.readings[0].genders == ()
    assert copy_text(verb_card) == "laufen\n/ˈlaʊ̯fn̩/: to run"


def test_lookup_card_paints_gender_chip_and_split_readings(
    qapp: QApplication, german_tools: GermanTools
) -> None:
    dictionary, vocab, _tools = german_tools
    learner = Learner(
        vocabulary=vocab,
        dictionary=dictionary,  # type: ignore[arg-type]
        basic={"de": dictionary},
    )
    lookup = Lookup(learner)
    card_view = LookupCard(learner, keys=lambda _k: False)
    try:
        # Single-gender noun: headline gets [der] chip
        lookup.show("Hund", LookupContext("Hund"), pinned=False, language="de")
        hund = lookup.card()
        painted = _Painted(360)
        card_view.card_layout.headline(painted, hund)
        headline_runs = [r.text for r in painted.runs]
        assert "Hund" in headline_runs and "der" in headline_runs

        # Multi-gender noun (Virus -> m/n): headline gets separate [der] + [das] chips
        lookup.show("Virus", LookupContext("Virus"), pinned=False, language="de")
        virus = lookup.card()
        painted_v = _Painted(360)
        card_view.card_layout.headline(painted_v, virus)
        virus_runs = {r.text: r.color.name().lower() for r in painted_v.runs}
        assert "der" in virus_runs and "das" in virus_runs
        assert "der/das" not in virus_runs
        assert virus_runs["der"] != virus_runs["das"]
        assert {tip for _rect, tip in painted_v.tips} == {"Masculine", "Neuter"}

        # Plural-only (Ferien -> die (pl.))
        lookup.show("Ferien", LookupContext("Ferien"), pinned=False, language="de")
        ferien = lookup.card()
        painted_f = _Painted(360)
        card_view.card_layout.headline(painted_f, ferien)
        assert "die (pl.)" in [r.text for r in painted_f.runs]
        assert {tip for _rect, tip in painted_f.tips} == {"Plural only"}

        # Split-gender homograph ("See"): pinned card shows separate [der] + [die] chips
        # in headline and marks each reading with its own pill + reading text
        lookup.show("See", LookupContext("See"), pinned=True, language="de")
        see = lookup.card()
        painted_s = _Painted(360)
        card_view.card_layout.headline(painted_s, see)
        see_runs = {r.text: r.color.name().lower() for r in painted_s.runs}
        assert "der" in see_runs and "die" in see_runs
        assert "der / die" not in see_runs
        assert see_runs["der"] != see_runs["die"]
        assert {tip for _rect, tip in painted_s.tips} == {"Masculine", "Feminine"}
        painted_r = _Painted(360)
        card_view.card_layout.readings(painted_r, see)
        reading_runs = [r.text for r in painted_r.runs]
        assert "der" in reading_runs
        assert "die" in reading_runs
        assert "/zeː/" in reading_runs
        assert {tip for _rect, tip in painted_r.tips} == {"Masculine", "Feminine"}

        # Verb: no gender chip added
        lookup.show("laufen", LookupContext("laufen"), pinned=False, language="de")
        laufen = lookup.card()
        painted_l = _Painted(360)
        card_view.card_layout.headline(painted_l, laufen)
        verb_runs = [r.text for r in painted_l.runs]
        assert not any(g in verb_runs for g in ("der", "die", "das"))
    finally:
        card_view.deleteLater()
        qapp.processEvents()


def test_words_table_and_detail_show_gender_tag(
    qapp: QApplication, german_tools: GermanTools
) -> None:
    _dictionary, _vocab, tools = german_tools
    hund_id = EntryId("wiktde:Hund")
    described = tools.describe(hund_id)
    assert described is not None
    wt = word_text(described, None)
    assert wt == WordText("Hund", "", "/hʊnt/", "dog", (Gender.MASCULINE,))

    # WordDetailView shows "der · /hʊnt/" in reading while keeping headword = "Hund"
    def noop() -> None:
        return None

    detail = WordDetailView(noop, noop, noop, noop, noop, noop, noop)
    try:
        detail.populate(
            entry_id=hund_id,
            text=wt,
            language="de",
            show_language_tag=False,
            saved=None,
            status=WordStatus.LEARNING,
            heard_text="Heard once",
            history=None,
            saved_sentences=(),
            examples=(),
            speech=None,
            opener=None,
            has_history_finder=False,
        )
        assert detail.headword.text() == "Hund"
        assert [(p.text(), p.toolTip()) for p in detail._gender_pills] == [
            ("der", "Masculine")
        ]
        assert detail.reading.text() == "/hʊnt/"
    finally:
        detail.deleteLater()

    # WordTable paints gender tag visually onto the word cell (pixel diff vs ungendered)
    rows = WordRows(lambda eid: word_text(tools.describe(eid), None))
    assert word_subline("de", wt) == "der · /hʊnt/"
    assert (
        word_subline("de", WordText("laufen", "", "/ˈlaʊ̯fn̩/", "to run")) == "/ˈlaʊ̯fn̩/"
    )
    plain_id = EntryId("wiktde:Hund-plain")
    plain_rows = WordRows(lambda _eid: WordText("Hund", "", "/hʊnt/", "dog"))
    table = WordTable(MultiWordRows({"de": rows}))
    plain_table = WordTable(MultiWordRows({"de": plain_rows}))
    table.set_items([Item(hund_id, "Heard once", language="de")])
    plain_table.set_items([Item(plain_id, "Heard once", language="de")])
    try:
        table.resize(500, 120)
        plain_table.resize(500, 120)
        image = QImage(500, 80, QImage.Format.Format_ARGB32)
        plain_image = QImage(500, 80, QImage.Format.Format_ARGB32)
        image.fill(0)
        plain_image.fill(0)
        for tbl, img in ((table, image), (plain_table, plain_image)):
            painter = QPainter(img)
            try:
                option = QStyleOptionViewItem()
                option.rect = img.rect()
                option.font = tbl.font()
                tbl.itemDelegate().paint(painter, option, tbl.model().index(0, 0))
            finally:
                painter.end()
        assert image != plain_image
    finally:
        table.deleteLater()
        plain_table.deleteLater()
        qapp.processEvents()


def test_anki_csv_and_apkg_include_gender_tag_even_for_previously_saved_words(
    tmp_path: Path,
    german_tools: GermanTools,
) -> None:
    _dictionary, vocab, tools = german_tools
    hund_id = EntryId("wiktde:Hund")
    # Simulate a word saved BEFORE gender support (no genders in SavedWord)
    vocab.save(
        hund_id,
        "Hund",
        "",
        "/hʊnt/",
        "dog",
        LookupContext("Mein Hund schläft.", "My dog is sleeping."),
    )
    vocab.learn(
        EntryId("wiktde:Katze"),
        EntryText("Katze", "", "/ˈkatsə/", "cat", (Gender.FEMININE,)),
        LookupContext("Die Katze spielt.", "The cat plays."),
    )

    csv_path = tmp_path / "de.csv"
    apkg_path = tmp_path / "de.apkg"

    class _Learner:
        language = "de"
        deck_writer = tools.deck_writer

        @staticmethod
        def describe(eid: EntryId) -> EntryText | None:
            return tools.describe(eid)

    write_csv(vocab.anki_words(file=AnkiFormat.CSV), _Learner(), csv_path)  # type: ignore[arg-type]
    write_deck(vocab.anki_words(file=AnkiFormat.DECK), _Learner(), apkg_path)  # type: ignore[arg-type]

    csv_file = read_like_anki(csv_path.read_text(encoding="utf-8"))
    by_word = {n.fields[0]: n for n in csv_file.notes}
    assert by_word["Hund"].fields[2] == "der · /hʊnt/"
    assert by_word["Katze"].fields[2] == "die · /ˈkatsə/"

    apkg = read_apkg(apkg_path.read_bytes())
    hund_apkg = next(n for n in apkg.notes.values() if n["Word"] == "Hund")
    katze_apkg = next(n for n in apkg.notes.values() if n["Word"] == "Katze")
    assert hund_apkg["Reading"] == "der · /hʊnt/"
    assert katze_apkg["Reading"] == "die · /ˈkatsə/"
    assert hund_apkg["Sentence"] == "Mein <b>Hund</b> schläft."


def test_lookup_card_mixed_gender_readings_and_nl_sv_dedup(
    qapp: QApplication, german_tools: GermanTools
) -> None:
    dictionary, vocab, _tools = german_tools
    learner = Learner(
        vocabulary=vocab,
        dictionary=dictionary,  # type: ignore[arg-type]
        basic={"de": dictionary},
    )
    card_view = LookupCard(learner, keys=lambda _k: False)
    try:
        # Mixed gendered noun + ungendered entry on one pinned card (e.g. Essen)
        mixed = Card(
            word="Essen",
            shows=Shows.ENTRY,
            pinned=True,
            language="de",
            readings=(
                Reading(
                    "/ˈɛsn̩/",
                    (DictionarySense("city in Germany", (WordClass.NOUN,)),),
                    genders=(),
                ),
                Reading(
                    "/ˈɛsn̩/",
                    (DictionarySense("food; meal", (WordClass.NOUN,)),),
                    genders=(Gender.NEUTER,),
                ),
            ),
        )
        painted_h = _Painted(360)
        card_view.card_layout.headline(painted_h, mixed)
        assert "das" in [r.text for r in painted_h.runs]
        painted_r = _Painted(360)
        card_view.card_layout.readings(painted_r, mixed)
        assert "das" in [r.text for r in painted_r.runs]
        assert "/ˈɛsn̩/" in [r.text for r in painted_r.runs]
        assert "/ˈɛsn̩/" in [b.layout.text() for b in painted_r.blocks]

        # Dutch distinct tuples that map to identical article ("de") deduplicate in headline
        dutch_dup = Card(
            word="mens",
            shows=Shows.ENTRY,
            pinned=True,
            language="nl",
            readings=(
                Reading(
                    "/mɛns/",
                    (DictionarySense("person", (WordClass.NOUN,)),),
                    genders=(Gender.COMMON,),
                ),
                Reading(
                    "/mɛns/",
                    (DictionarySense("human", (WordClass.NOUN,)),),
                    genders=(Gender.MASCULINE,),
                ),
            ),
        )
        painted_nl = _Painted(360)
        card_view.card_layout.headline(painted_nl, dutch_dup)
        nl_runs = [r.text for r in painted_nl.runs]
        assert "de" in nl_runs
        assert "de / de" not in nl_runs
    finally:
        card_view.deleteLater()
        qapp.processEvents()


def test_tier2_gender_labels_across_ui_and_anki(
    qapp: QApplication, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    expected = [
        ("nl", "huis", (Gender.NEUTER,), "het"),
        ("nl", "tafel", (Gender.FEMININE,), "de"),
        ("sv", "bok", (Gender.COMMON,), "en"),
        ("sv", "hus", (Gender.NEUTER,), "ett"),
        ("pl", "kot", (Gender.MASCULINE,), "m."),
        ("pl", "drzwi", (Gender.PLURAL_ONLY,), "pl."),
        ("hi", "किताब", (Gender.FEMININE,), "f."),
        ("ar", "كتاب", (Gender.MASCULINE,), "m."),
        ("uk", "вікно", (Gender.NEUTER,), "n."),
        ("cs", "město", (Gender.NEUTER,), "n."),
        ("ro", "casă", (Gender.FEMININE,), "f."),
        ("el", "βιβλίο", (Gender.NEUTER,), "n."),
        ("ru", "дом", (Gender.MASCULINE,), "m."),
    ]
    for lang, _word, genders, tag in expected:
        assert gender_tag(lang, genders) == tag

    # Verify WordDetailView + Anki CSV for Polish & Dutch
    pack_path = tmp_path / "wiktpl.sqlite"
    kot_id = EntryId("wiktpl:kot")
    kot_rec = EntryRecord(
        kot_id,
        "kot",
        "",
        "/kɔt/",
        ("cat",),
        frequency_rank=200,
        sense_classes=((WordClass.NOUN,),),
        sense_dialects=("",),
        genders=(Gender.MASCULINE,),
    )
    write_dictionary(
        pack_path,
        {"dictionary": "wiktpl", "language": "pl"},
        [kot_rec],
        {"kot": [kot_id]},
    )
    reader = SqliteDictionary(pack_path)
    request.addfinalizer(reader.close)
    dictionary = BasicDictionary(reader, FakeSplit(), "pl")
    vocab = Vocabulary(
        MemoryLearningStore(),
        lambda eid, scheme: (
            e.facts(scheme) if (e := dictionary.entry(eid)) is not None else None
        ),
        "pl-frequency",
        Clock(),
    )
    tools = LearningTools(vocab, dictionary)
    described = tools.describe(kot_id)
    assert described is not None
    vocab.learn(kot_id, described, LookupContext("Kot śpi.", "The cat sleeps."))
    csv_path = tmp_path / "pl.csv"

    class _PlLearner:
        language = "pl"
        deck_writer = None

        @staticmethod
        def describe(eid: EntryId) -> EntryText | None:
            return tools.describe(eid)

    write_csv(vocab.anki_words(file=AnkiFormat.CSV), _PlLearner(), csv_path)  # type: ignore[arg-type]
    csv_file = read_like_anki(csv_path.read_text(encoding="utf-8"))
    assert csv_file.notes[0].fields[2] == "m. · /kɔt/"

    def noop() -> None:
        return None

    detail = WordDetailView(noop, noop, noop, noop, noop, noop, noop)
    try:
        detail.populate(
            entry_id=kot_id,
            text=word_text(described, None),
            language="pl",
            show_language_tag=False,
            saved=None,
            status=WordStatus.LEARNING,
            heard_text="Heard once",
            history=None,
            saved_sentences=(),
            examples=(),
            speech=None,
            opener=None,
            has_history_finder=False,
        )
        assert [(p.text(), p.toolTip()) for p in detail._gender_pills] == [
            ("m.", "Masculine")
        ]
        assert detail.reading.text() == "/kɔt/"
    finally:
        detail.deleteLater()
        qapp.processEvents()


def test_gender_badges_wcag_aa_and_multi_gender_word_detail(
    qapp: QApplication,
) -> None:
    from polyglotic_desktop.ui_next.kit.gender_badges import (
        DARK_GENDER_COLORS,
        LIGHT_GENDER_COLORS,
    )
    from polyglotic_desktop.ui_next.views.contrast import AA_TEXT, _mix, contrast

    for surf in ("#191d24", "#191f2a"):
        for fg in DARK_GENDER_COLORS.values():
            assert contrast(fg, surf) >= AA_TEXT
            assert contrast(fg, _mix(surf, fg, 0.14)) >= AA_TEXT
    for surf in ("#ffffff", "#f5f6f7", "#eef0f3"):
        for fg in LIGHT_GENDER_COLORS.values():
            assert contrast(fg, surf) >= AA_TEXT
            assert contrast(fg, _mix(surf, fg, 0.14)) >= AA_TEXT

    def noop() -> None:
        return None

    detail = WordDetailView(noop, noop, noop, noop, noop, noop, noop)
    try:
        detail.populate(
            entry_id=EntryId("wiktit:test"),
            text=WordText(
                "esempio",
                "",
                "/eˈzɛmpjo/",
                "example",
                (Gender.NEUTER, Gender.MASCULINE, Gender.FEMININE),
            ),
            language="it",
            show_language_tag=False,
            saved=None,
            status=WordStatus.LEARNING,
            heard_text="Heard once",
            history=None,
            saved_sentences=(),
            examples=(),
            speech=None,
            opener=None,
            has_history_finder=False,
        )
        assert [(p.text(), p.toolTip()) for p in detail._gender_pills] == [
            ("m.", "Masculine"),
            ("f.", "Feminine"),
            ("n.", "Neuter"),
        ]
        assert detail.reading.text() == "/eˈzɛmpjo/"
    finally:
        detail.deleteLater()
        qapp.processEvents()
