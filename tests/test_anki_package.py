"""The Anki deck file: built, then read back as Anki reads
it - the zip, the collection's SQLite - with no Anki installed. Checks the
note types, decks and GUIDs are fixed across exports, the CSV's words are
the deck's, both Chinese and English work, 行 háng and 行 xíng stay two
notes, and every text is escaped."""

import csv
import hashlib
import html
import io
import json
import re
import sqlite3
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from anki.collection import Collection as AnkiCollection
from anki.collection import ImportAnkiPackageRequest, RustBackend
from anki.media import media_paths_from_col_path
from tests.learning.fakes import Clock, MemoryLearningStore
from tests.learning.test_anki_export import read_like_anki
from tests.sqlite_files import MemoryDatabase

from polyglotic_desktop.adapters.anki_package import (
    FIELDS,
    NOTE_TYPES_CHANGED,
    GenankiDeckWriter,
)
from polyglotic_desktop.adapters.sqlite_learning import VERSION
from polyglotic_desktop.core.learning.anki import AnkiNote, deck_notes, guid
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.learning.vocabulary import (
    AnkiFormat,
    EntryText,
    Vocabulary,
)
from polyglotic_desktop.core.listening.clip_limits import STORE_MIB
from polyglotic_desktop.core.shared import EntryFacts, EntryId
from polyglotic_desktop.ports.anki_deck import DeckSentence

HANG = EntryId("cedict:行-háng")
XING = EntryId("cedict:行-xíng")
DURIAN = EntryId("cedict:榴莲")
RUN = EntryId("ecdict:run")
TEXTS = {
    HANG: EntryText("行", "行", "háng", "row; profession"),
    XING: EntryText("行", "行", "xíng", "to walk; OK"),
    DURIAN: EntryText("榴莲", "榴槤", "liú lián", "durian <fruit> & more"),
    RUN: EntryText("run", "", "/rʌn/", "to move fast"),
}
WHEN = datetime(2026, 11, 6, tzinfo=UTC)


@dataclass
class Collection:
    """What Anki reads from an .apkg."""

    models: dict[str, dict[str, Any]]  # by note type name
    decks: dict[str, str]  # deck ID -> name
    notes: dict[str, dict[str, str]]  # guid -> field name -> value
    note_tags: dict[str, str]
    note_models: dict[str, str]  # guid -> note type name
    cards: dict[str, list[int]]  # guid -> template ordinals
    field_bytes: dict[str, bytes]  # guid -> SQLite's serialized field payload
    media: dict[str, bytes]  # Anki filename -> contents of the numbered zip member


def _read_media(archive: zipfile.ZipFile, count: int) -> dict[str, bytes]:
    names = json.loads(archive.read("media"))
    if not count:
        assert sorted(archive.namelist()) == ["collection.anki2", "media"]
        assert names == {}
        return {}
    assert set(names) == {str(i) for i in range(count)}
    assert sorted(archive.namelist()) == sorted(["collection.anki2", "media", *names])
    assert len({name.casefold() for name in names.values()}) == count
    assert all(re.fullmatch(r"[a-zA-Z0-9_-]+\.flac", name) for name in names.values())
    return {name: archive.read(index) for index, name in names.items()}


@contextmanager
def _collection_db(archive: zipfile.ZipFile) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(archive.read("collection.anki2"))
        yield db


def read_apkg(data: bytes, *, media_count: int = 0) -> Collection:
    with (
        zipfile.ZipFile(io.BytesIO(data)) as archive,
        _collection_db(archive) as db,
    ):
        media = _read_media(archive, media_count)
        models_json, decks_json = db.execute("SELECT models, decks FROM col").fetchone()
        models = json.loads(models_json)
        decks = {k: v["name"] for k, v in json.loads(decks_json).items()}
        names = {k: v["name"] for k, v in models.items()}
        field_names = {k: [f["name"] for f in v["flds"]] for k, v in models.items()}
        notes, tags, note_models, ids, field_bytes = {}, {}, {}, {}, {}
        for nid, guid_, mid, tag, flds in db.execute(
            "SELECT id, guid, mid, tags, flds FROM notes"
        ):
            notes[guid_] = dict(
                zip(field_names[str(mid)], flds.split("\x1f"), strict=True)
            )
            field_bytes[guid_] = flds.encode("utf-8")
            tags[guid_] = tag.strip()
            note_models[guid_] = names[str(mid)]
            ids[nid] = guid_
        cards: dict[str, list[int]] = {g: [] for g in notes}
        for nid, ord_ in db.execute("SELECT nid, ord FROM cards"):
            cards[ids[nid]].append(ord_)
    return Collection(
        {names[k]: models[k] for k in models},
        decks,
        notes,
        tags,
        note_models,
        {g: sorted(c) for g, c in cards.items()},
        field_bytes,
        media,
    )


def note(entry_id: EntryId, sentence: str = "", translation: str = "") -> AnkiNote:
    t = TEXTS[entry_id]
    return AnkiNote(
        entry_id, t.headword, t.traditional, t.reading, t.meaning,
        sentence, translation, WHEN, WHEN,
    )  # fmt: skip


def build(notes: list[AnkiNote], **options: bool) -> Collection:
    listen, recall = options.get("listen", False), options.get("recall", False)
    built = GenankiDeckWriter().build(deck_notes(notes), listen=listen, recall=recall)
    return read_apkg(built)


def test_chinese_and_english_notes_go_in_their_own_note_type_and_sub_deck() -> None:
    c = build(
        [note(DURIAN, "他爱吃榴莲。", "He loves durian."), note(RUN, "I run daily.")]
    )
    zh, en = c.notes[guid(DURIAN)], c.notes[guid(RUN)]
    assert list(zh) == list(FIELDS)
    assert list(FIELDS) == [
        "Word", "Reading", "Meaning", "Sentence", "Translation", "WordAudio",
        "SentenceAudio", "Source", "Traditional", "Notes", "Listen", "Recall", "EntryID",
    ]  # fmt: skip
    assert zh["Word"] == "榴莲" and zh["Traditional"] == "榴槤"
    assert zh["Sentence"] == "他爱吃<b>榴莲</b>。" and zh["EntryID"] == DURIAN
    assert zh["WordAudio"] == zh["SentenceAudio"] == ""
    assert en["Word"] == "run" and en["Traditional"] == ""
    assert en["Sentence"] == "I <b>run</b> daily."
    assert c.note_models[guid(DURIAN)] == "Polyglotic Chinese"
    assert c.note_models[guid(RUN)] == "Polyglotic English"
    assert {"Polyglotic::Chinese", "Polyglotic::English"} <= set(c.decks.values())
    assert c.note_tags[guid(DURIAN)] == "polyglotic"


def test_the_same_word_is_the_same_note_in_every_export() -> None:
    first = build([note(DURIAN, "a"), note(RUN)])
    second = build([note(RUN), note(DURIAN, "a changed 榴莲")])
    assert set(first.notes) == set(second.notes) == {guid(DURIAN), guid(RUN)}
    for name in ("Polyglotic Chinese", "Polyglotic English"):
        assert first.models[name]["id"] == second.models[name]["id"]
    assert sorted(first.decks) == sorted(second.decks)  # deck IDs too
    assert second.notes[guid(DURIAN)]["Sentence"] == "a changed <b>榴莲</b>"


def test_two_readings_of_one_headword_stay_two_notes() -> None:
    c = build([note(HANG, "银行"), note(XING, "不行")])
    assert guid(HANG) != guid(XING) and len(c.notes) == 2
    assert c.notes[guid(HANG)]["Reading"] == "háng"
    assert c.notes[guid(XING)]["Reading"] == "xíng"
    assert c.notes[guid(HANG)]["Word"] == c.notes[guid(XING)]["Word"] == "行"


def test_text_is_escaped() -> None:
    c = build([note(DURIAN, "<script>榴莲</script> & co", "<i>x</i>")])
    fields = c.notes[guid(DURIAN)]
    assert fields["Meaning"] == "durian &lt;fruit&gt; &amp; more"
    assert fields["Sentence"] == "&lt;script&gt;<b>榴莲</b>&lt;/script&gt; &amp; co"
    assert fields["Translation"] == "&lt;i&gt;x&lt;/i&gt;"
    assert "<script" not in "".join(fields.values())


def test_recognise_always_listen_and_recall_when_asked() -> None:
    assert build([note(DURIAN, "榴莲")]).cards[guid(DURIAN)] == [0]
    both = build([note(DURIAN, "榴莲")], listen=True, recall=True)
    assert both.cards[guid(DURIAN)] == [0, 1, 2]
    assert build([note(DURIAN)], listen=True).cards[guid(DURIAN)] == [0, 1]


def test_cards_use_tts_and_no_javascript() -> None:
    c = build([note(DURIAN), note(RUN)], listen=True)
    model = c.models["Polyglotic Chinese"]
    templates = " ".join(t["qfmt"] + t["afmt"] for t in model["tmpls"])
    css = str(model["css"])
    assert "{{tts zh_CN:Word}}" in templates and "{{tts zh_CN:Sentence}}" in templates
    assert "<script" not in templates + css
    assert ".nightMode" in css and "#ffa8cc" in css and "#5c2440" in css
    english = " ".join(t["qfmt"] for t in c.models["Polyglotic English"]["tmpls"])
    assert "{{tts en_US:Word}}" in english


def times(data: bytes) -> tuple[dict[str, int], dict[str, int]]:
    """Each note's time by GUID and each note type's by name, in seconds."""
    with (
        zipfile.ZipFile(io.BytesIO(data)) as archive,
        _collection_db(archive) as db,
    ):
        notes = dict(db.execute("SELECT guid, mod FROM notes").fetchall())
        (models,) = db.execute("SELECT models FROM col").fetchone()
    return notes, {m["name"]: m["mod"] for m in json.loads(models).values()}


def test_each_note_carries_when_its_word_changed_not_when_it_was_written() -> None:
    """Anki updates a note or note type it has only from a newer one."""
    learned = datetime(2026, 11, 5, 8, 30, tzinfo=UTC)
    notes = [note(DURIAN), replace(note(RUN), changed=learned)]
    note_times, note_type_times = times(GenankiDeckWriter().build(deck_notes(notes)))
    assert note_times == {
        guid(DURIAN): int(WHEN.timestamp()),
        guid(RUN): int(learned.timestamp()),
    }
    changed = int(NOTE_TYPES_CHANGED.timestamp())
    assert note_type_times == {
        "Polyglotic Chinese": changed,
        "Polyglotic English": changed,
    }


NOTE_TYPES = (
    datetime(2026, 11, 7, 12, 5, tzinfo=UTC),
    "078e3b5dd4755c36",
)
"""`NOTE_TYPES_CHANGED` and the note types' fingerprint at that time."""


def test_changed_cards_carry_a_new_note_types_changed() -> None:
    """Anki takes our note types' cards and style into a deck already
    imported only from a newer note type: a change to them must come with
    a new `NOTE_TYPES_CHANGED` (the time of the change), or it never
    reaches anyone who has imported a deck. Change both lines above."""
    c = build([note(DURIAN), note(RUN)])
    shape = {
        name: (model["css"], [f["name"] for f in model["flds"]],
               [(t["name"], t["qfmt"], t["afmt"]) for t in model["tmpls"]])
        for name, model in sorted(c.models.items())
    }  # fmt: skip
    digest = hashlib.sha256(json.dumps(shape).encode()).hexdigest()[:16]
    assert (NOTE_TYPES_CHANGED, digest) == NOTE_TYPES


def test_an_empty_export_is_still_a_valid_file() -> None:
    assert build([]).notes == {}


def test_nothing_is_left_in_the_temp_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The collection is built in memory: nothing touches the PC's temp
    folder."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    made: list[str] = []
    real_dir = tempfile.TemporaryDirectory
    real_mkdtemp = tempfile.mkdtemp

    def recorded_dir(*args: Any, **kwargs: Any) -> tempfile.TemporaryDirectory[str]:
        folder = real_dir(*args, **kwargs)
        made.append(folder.name)
        return folder

    def recorded_mkdtemp(*args: Any, **kwargs: Any) -> str:
        folder = real_mkdtemp(*args, **kwargs)
        made.append(folder)
        return folder

    monkeypatch.setattr(tempfile, "TemporaryDirectory", recorded_dir)
    monkeypatch.setattr(tempfile, "mkdtemp", recorded_mkdtemp)
    GenankiDeckWriter().build(deck_notes([note(DURIAN)]))
    assert made == []
    assert list(tmp_path.iterdir()) == []


def _facts(entry_id: EntryId, scheme: str) -> EntryFacts | None:
    return EntryFacts(entry_id, 1, 100, False) if entry_id in TEXTS else None


def _raw_csv_record(text: str, wanted_guid: str) -> str:
    """Return a GUID's record exactly as written, including CSV spelling."""
    lines = text.splitlines(keepends=True)
    data_at = next(i for i, line in enumerate(lines) if not line.startswith("#"))
    data_lines = lines[data_at:]
    reader = csv.reader(data_lines)
    record_at = 0
    for row in reader:
        record_end = reader.line_num
        if row[7] == wanted_guid:
            return "".join(data_lines[record_at:record_end])
        record_at = record_end
    raise AssertionError(f"CSV has no record for {wanted_guid}")


def test_the_csv_and_the_deck_file_carry_the_same_words_and_guids() -> None:
    clock = Clock()
    vocab = Vocabulary(MemoryLearningStore(), _facts, "hsk-2025", clock)
    vocab.learn(
        HANG,
        TEXTS[HANG],
        LookupContext('- 银行, "一"\n二', "@ bank\nline"),
    )
    clock.advance(minutes=1)
    vocab.learn(XING, TEXTS[XING], LookupContext("不行", "no good"))
    export = vocab.export_anki()
    assert (
        export.text.encode()
        == (
            "#separator:Comma\n#html:true\n#guid column:8\n#notetype:Basic\n"
            "#deck:Polyglotic\n#tags column:3\n"
            '行,"<div>háng</div><div>row; profession</div><hr><div>- 银<b>行</b>, '
            '""一""\n二</div><div>@ bank\nline</div>",polyglotic,háng,row; profession,'
            '"&#45; 银<b>行</b>, ""一""\n二","&#64; bank\nline",'
            "polyglotic:cedict:行-háng\n"
            "行,<div>xíng</div><div>to walk; OK</div><hr><div>不<b>行</b></div>"
            "<div>no good</div>,polyglotic,xíng,to walk; OK,不<b>行</b>,no good,"
            "polyglotic:cedict:行-xíng\n"
        ).encode()
    )
    assert [n.guid for n in export.notes] == [guid(HANG), guid(XING)]
    c = read_apkg(GenankiDeckWriter().build(export.notes))
    assert set(c.notes) == {guid(HANG), guid(XING)}
    csv_notes = {note.guid: note.fields for note in read_like_anki(export.text).notes}
    for note in export.notes:
        fields = csv_notes[note.guid]
        packaged = c.notes[note.guid]
        assert [html.unescape(field) for field in fields[2:]] == [
            packaged["Reading"],
            packaged["Meaning"],
            packaged["Sentence"],
            packaged["Translation"],
        ]
        assert c.note_tags[note.guid].split() == list(note.tags)
    vocab.mark_exported(export.entry_ids)
    assert vocab.export_anki(only_new=True).notes == ()


@pytest.mark.row(106)
def test_saved_word_note_reexports_under_meaning_in_csv_and_apkg() -> None:
    clock = Clock()
    vocab = Vocabulary(MemoryLearningStore(), _facts, "hsk-2025", clock)
    for entry_id in (DURIAN, HANG):
        text = TEXTS[entry_id]
        vocab.save(
            entry_id,
            text.headword,
            text.traditional,
            text.reading,
            text.meaning,
            LookupContext(""),
        )

    before = vocab.export_anki()
    before_csv = {note.guid: note.fields for note in read_like_anki(before.text).notes}
    before_package = read_apkg(GenankiDeckWriter().build(before.notes))
    unrelated_csv = before_csv[guid(HANG)]
    unrelated_csv_record = _raw_csv_record(before.text, guid(HANG))
    unrelated_package = before_package.field_bytes[guid(HANG)]

    clock.advance(minutes=1)
    vocab.edit_saved_word_note(DURIAN, "Study <slowly> & remember")
    after = vocab.export_anki()
    after_csv = {note.guid: note.fields for note in read_like_anki(after.text).notes}
    after_package = read_apkg(GenankiDeckWriter().build(after.notes))

    saved = vocab.saved_word(DURIAN)
    assert saved is not None
    assert saved.entry_id == DURIAN and saved.meaning == TEXTS[DURIAN].meaning
    assert set(after_csv) == set(after_package.notes) == {guid(DURIAN), guid(HANG)}
    assert after_csv[guid(DURIAN)] == [
        "榴莲 (榴槤)",
        (
            "<div>liú lián</div><div>durian &lt;fruit&gt; &amp; more"
            "<br>Study &lt;slowly&gt; &amp; remember</div>"
        ),
        "liú lián",
        "durian &lt;fruit&gt; &amp; more<br>Study &lt;slowly&gt; &amp; remember",
        "",
        "",
    ]
    fields = after_package.notes[guid(DURIAN)]
    assert fields["Meaning"] == (
        "durian &lt;fruit&gt; &amp; more<br>Study &lt;slowly&gt; &amp; remember"
    )
    assert fields["Notes"] == ""
    assert after_csv[guid(HANG)] == unrelated_csv
    assert _raw_csv_record(after.text, guid(HANG)) == unrelated_csv_record
    assert after_package.field_bytes[guid(HANG)] == unrelated_package


# -- a pack language's words --------------

HOUSE = EntryId("wiktru:дом")
EAT = EntryId("jmdict:食べる")
TEXTS[HOUSE] = EntryText("дом", "", "дом", "house; home")
TEXTS[EAT] = EntryText("食べる", "", "たべる", "to eat")


def pack_build(language: str, notes: list[AnkiNote]) -> Collection:
    return read_apkg(GenankiDeckWriter().build(deck_notes(notes, language)))


def test_a_pack_languages_words_go_in_its_own_note_type_and_sub_deck() -> None:
    c = pack_build("ru", [note(HOUSE, "Это мой Дом.", "This is my house.")])
    russian = c.notes[guid(HOUSE)]
    assert list(russian) == list(FIELDS)  # the same fields as Chinese's
    assert russian["Word"] == "дом" and russian["Traditional"] == ""
    assert russian["Reading"] == "дом" and russian["Meaning"] == "house; home"
    assert russian["Sentence"] == "Это мой <b>Дом</b>."  # any case
    assert russian["Translation"] == "This is my house."
    assert russian["EntryID"] == HOUSE
    assert c.note_models[guid(HOUSE)] == "Polyglotic Russian"
    assert "Polyglotic::Russian" in set(c.decks.values())
    model = c.models["Polyglotic Russian"]
    templates = " ".join(t["qfmt"] + t["afmt"] for t in model["tmpls"])
    assert "{{tts ru_RU:Word}}" in templates and "{{tts ru_RU:Sentence}}" in templates
    assert "YaHei" not in model["css"]  # the card's own font, not a Chinese one


def test_a_japanese_word_with_kanji_is_japanese_not_chinese() -> None:
    c = pack_build("ja", [note(EAT, "パンを食べる。")])
    assert c.note_models[guid(EAT)] == "Polyglotic Japanese"
    assert c.notes[guid(EAT)]["Sentence"] == "パンを<b>食べる</b>。"
    model = c.models["Polyglotic Japanese"]
    assert "Yu Gothic UI" in model["css"] and "YaHei" not in model["css"]
    assert "{{tts ja_JP:Word}}" in model["tmpls"][0]["qfmt"]


def ids(data: bytes) -> tuple[set[str], set[str]]:
    """The note type IDs and deck IDs in a deck file (Anki's own default
    deck, 1, left out)."""
    with (
        zipfile.ZipFile(io.BytesIO(data)) as archive,
        _collection_db(archive) as db,
    ):
        models, decks = db.execute("SELECT models, decks FROM col").fetchone()
    return set(json.loads(models)), set(json.loads(decks)) - {"1"}


def test_each_languages_note_type_and_deck_keep_their_ids_for_good() -> None:
    """Anki knows a note type and a deck by number: a language's must be
    the same in every export, and no two languages' the same - worked out
    from the code, so a language added later needs no table."""
    writer = GenankiDeckWriter()
    russian = ids(writer.build(deck_notes([note(HOUSE)], "ru")))
    assert russian == ({"1791610507"}, {"1791640507"})  # r=18, u=21: 18*27+21
    assert ids(writer.build(deck_notes([note(HOUSE)], "ru"))) == russian
    seen: set[str] = set()
    codes = ["ja", "es", "ko", "fr", "de", "pt", "it", "ru", "vi", "nl", "id", "ar",
             "hi", "pl", "tr", "ms", "th", "yue", "xx", "aa", "zzz"]  # fmt: skip
    for code in codes:
        models, decks = ids(writer.build(deck_notes([note(HOUSE)], code)))
        assert len(models) == len(decks) == 1
        assert not (models | decks) & seen, code
        seen |= models | decks
    chinese = ids(writer.build(deck_notes([note(DURIAN), note(RUN)])))
    assert chinese == (
        {"1791606001", "1791606002"},
        {"1791606101", "1791606102"},
    )  # as they always were
    assert not (chinese[0] | chinese[1]) & seen


def test_a_language_with_no_name_here_yet_still_exports() -> None:
    c = pack_build("xx", [note(HOUSE)])
    assert c.note_models[guid(HOUSE)] == "Polyglotic xx"
    assert "Polyglotic::xx" in set(c.decks.values())


SENTENCE_TYPE = (datetime(2026, 11, 7, 12, 5, tzinfo=UTC), "c0b34a6b5fd2166c")
"""`NOTE_TYPES_CHANGED` and the sentence note type's fingerprint then: a change to its
cards or style needs a new time too."""


def test_a_changed_sentence_card_carries_a_new_note_types_changed() -> None:
    sentence = DeckSentence(
        "polyglotic:sentence:a", "zh", "我", "我", "I", "", "a", ("polyglotic",), WHEN
    )
    c = read_apkg(GenankiDeckWriter().build([], sentences=[sentence]))
    model = c.models["Polyglotic Chinese sentence"]
    shape = (
        model["css"],
        [f["name"] for f in model["flds"]],
        [(t["name"], t["qfmt"], t["afmt"]) for t in model["tmpls"]],
    )
    digest = hashlib.sha256(json.dumps(shape).encode()).hexdigest()[:16]
    assert (NOTE_TYPES_CHANGED, digest) == SENTENCE_TYPE
    assert c.note_models == {"polyglotic:sentence:a": "Polyglotic Chinese sentence"}
    assert c.decks[str(1_791_606_101)] == "Polyglotic::Chinese"


def _clip(sample: int) -> bytes:
    out = io.BytesIO()
    pcm = np.array([sample, 0, -sample, 0] * 400, dtype=np.int16)
    sf.write(out, pcm, 16_000, format="FLAC", subtype="PCM_16")
    return out.getvalue()


def _sentence(key: str, clip: bytes | None = None) -> DeckSentence:
    # Even the very same words can be said twice, with different audio.
    return DeckSentence(
        f"polyglotic:sentence:{key}", "en", "I run.", "I run.", "", "", key,
        ("polyglotic", "polyglotic::sentence"), WHEN, clip_flac=clip,
    )  # fmt: skip


def test_sentence_package_attaches_only_its_own_clip() -> None:
    writer = GenankiDeckWriter()
    first, last = _clip(421), _clip(853)
    a, b, c = _sentence("a", first), _sentence("b"), _sentence("c", last)
    exports = []
    for order in ((a, b, c), (c, a, b), (a, b, c)):
        package = read_apkg(writer.build([], sentences=order), media_count=2)
        assert set(package.notes) == {a.guid, b.guid, c.guid}
        assert package.notes[b.guid]["SentenceAudio"] == ""
        sounds = {f"[sound:{name}]": data for name, data in package.media.items()}
        for sentence, expected in ((a, first), (c, last)):
            fields = package.notes[sentence.guid]
            assert fields["SentenceID"] == sentence.sentence_id
            assert sounds[fields["SentenceAudio"]] == expected
        exports.append(package.notes)
    assert exports[0] == exports[1] == exports[2]

    # Anki can already have the old file when the same note gets new audio.
    replacement = _clip(997)
    changed = read_apkg(
        writer.build([], sentences=[_sentence("a", replacement)]), media_count=1
    )
    assert set(changed.media).isdisjoint(package.media)
    (filename,) = changed.media
    assert changed.notes[a.guid]["SentenceAudio"] == f"[sound:{filename}]"
    assert changed.media[filename] == replacement


def test_sentence_package_keeps_missing_audio_empty() -> None:
    writer = GenankiDeckWriter()
    words = deck_notes([note(RUN, "I run.")])
    sentences = [_sentence(key) for key in "abcde"]
    plain = read_apkg(writer.build(words, sentences=sentences))
    sentences[1] = _sentence("b", _clip(302))
    sentences[3] = _sentence("d", _clip(731))
    sentences[4] = _sentence("e", b"")
    data = writer.build(words, sentences=sentences)
    mixed = read_apkg(data, media_count=2)

    word = "polyglotic:ecdict:run"
    assert set(mixed.notes) == {word, *(f"polyglotic:sentence:{k}" for k in "abcde")}
    assert mixed.field_bytes[word] == plain.field_bytes[word]
    assert mixed.notes[word]["WordAudio"] == mixed.notes[word]["SentenceAudio"] == ""
    for key in "ace":
        guid_ = f"polyglotic:sentence:{key}"
        assert mixed.notes[guid_]["SentenceAudio"] == ""
        assert mixed.field_bytes[guid_] == plain.field_bytes[guid_]
    for key in "bd":
        assert mixed.notes[f"polyglotic:sentence:{key}"]["SentenceAudio"]
    assert mixed.note_models == plain.note_models
    assert mixed.cards == plain.cards
    assert times(data)[0] == dict.fromkeys(mixed.notes, int(WHEN.timestamp()))
    name = "Polyglotic English sentence"
    model = mixed.models[name]
    assert model["id"] == str(1_791_606_202)
    assert model["flds"] == plain.models[name]["flds"]
    assert model["tmpls"] == plain.models[name]["tmpls"]
    assert (
        "{{SentenceAudio}}{{^SentenceAudio}}{{tts en_US:Sentence}}{{/SentenceAudio}}"
        in model["tmpls"][0]["qfmt"]
    )
    # Reusing the writer after clips disappear must leave no stale media.
    absent = [_sentence("b"), _sentence("d", b"OggS-session")]
    empty = read_apkg(writer.build(words, sentences=absent))
    assert all(fields["SentenceAudio"] == "" for fields in empty.notes.values())


def test_sentence_package_refuses_more_audio_than_the_clip_store_can_hold() -> None:
    # Reuse one synthetic clip to cross the input limit without allocating it.
    out = io.BytesIO()
    samples = np.random.default_rng(3062).uniform(-1, 1, 16_000 * 10)
    sf.write(out, samples, 16_000, format="FLAC", subtype="PCM_16")
    clip = out.getvalue()
    count = STORE_MIB.value * 1024**2 // len(clip) + 1
    sentences = [_sentence(str(index), clip) for index in range(count)]
    with pytest.raises(OSError, match="audio"):
        GenankiDeckWriter().build([], sentences=sentences)


def _closed_image(path: Path) -> bytes:
    # A live WAL could hold pages missing from the image.
    assert not Path(f"{path}-wal").exists()
    return path.read_bytes()


@dataclass(frozen=True)
class ImportedProfile:
    """Closed databases from a real package import with no media files."""

    collection: bytes
    media: bytes

    @classmethod
    def capture(cls, path: Path) -> "ImportedProfile":
        folder, database = media_paths_from_col_path(str(path))
        # Never hide an unexpected attachment by copying only the databases.
        assert not any(Path(folder).iterdir())
        return cls(_closed_image(path), _closed_image(Path(database)))

    def open(self, path: Path) -> AnkiCollection:
        _, database = media_paths_from_col_path(str(path))
        path.write_bytes(self.collection)
        Path(database).write_bytes(self.media)
        return AnkiCollection(str(path), RustBackend(["en"]))


class EmptyAnkiProfiles:
    """Share only pristine database bytes across import tests in this process."""

    def __init__(self) -> None:
        self._collections: dict[str, bytes] = {}
        self._media: bytes | None = None

    def open(self, path: Path, language: str = "en") -> AnkiCollection:
        # Stock note types are localized. Initialize the first file in place,
        # then give each later test a private copy and a fresh backend.
        backend = RustBackend([language])
        if language in self._collections:
            path.write_bytes(self._collections[language])
        else:
            AnkiCollection(str(path), backend).close()
            self._collections[language] = _closed_image(path)
        return AnkiCollection(str(path), backend)

    def prepare_media(self, anki: AnkiCollection) -> None:
        # Package imports open a second SQLite database. CSV imports don't
        # need it. Never overwrite an earlier import's media in the same test.
        _, database = media_paths_from_col_path(anki.path)
        path = Path(database)
        if path.exists():
            return
        if self._media is None:
            # Check Media initializes and closes the index of the empty directory.
            anki.media.check()
            self._media = _closed_image(path)
        else:
            path.write_bytes(self._media)


empty_profiles = EmptyAnkiProfiles()


@pytest.mark.row(33)
def test_edit_and_restore_update_the_same_anki_sentence_within_one_second(
    disposable_store_dir: Path,
    memory_database: MemoryDatabase,
) -> None:
    clock = Clock(WHEN)
    writer = GenankiDeckWriter()
    # Anki imports packages by path. The revision checks need committed rows
    # across fresh learning connections, independent of the file-backed restart test.
    deck_path = disposable_store_dir / "sentences.apkg"

    with closing(empty_profiles.open(disposable_store_dir / "anki.anki2")) as anki:
        empty_profiles.prepare_media(anki)
        options = anki._backend.get_import_anki_package_presets()
        assert options.update_notes == 0  # the default updates notes only when newer

        def export_and_import(
            vocabulary: Vocabulary, *, only_new: bool = False
        ) -> tuple[int, int, int]:
            snapshot = vocabulary.anki_words(only_new, AnkiFormat.DECK)
            result = snapshot.export(language="en")
            deck_path.write_bytes(
                writer.build(result.notes, sentences=result.sentences)
            )
            vocabulary.mark_exported(
                result.entry_ids, AnkiFormat.DECK, snapshot=snapshot
            )
            imported = anki.import_anki_package(
                ImportAnkiPackageRequest(package_path=str(deck_path), options=options)
            ).log
            return len(imported.new), len(imported.updated), len(imported.duplicate)

        def collection_notes() -> dict[str, tuple[int, str, int]]:
            by_guid = {}
            for note_id in anki.find_notes(""):
                note = anki.get_note(note_id)
                by_guid[note.guid] = (int(note.id), note["Sentence"], note.mod)
            return by_guid

        with closing(memory_database.open_learning()) as store:
            vocabulary = Vocabulary(store, _facts, "hsk-2025", clock)
            sentence = vocabulary.save_sentence(
                (SentencePart("As heard.", "Comme entendu."),),
                "As heard.",
                "Comme entendu.",
                session_id="kept",
                line_number=4,
            )
            untouched = vocabulary.save_sentence(
                (SentencePart("Unchanged."),), "Unchanged.", ""
            )
            key, other = [f"polyglotic:sentence:{s.id}" for s in (sentence, untouched)]
            assert export_and_import(vocabulary) == (2, 0, 0)
            first = collection_notes()
            assert first[key][1:] == ("As heard.", int(WHEN.timestamp()))
            assert store._db.execute("PRAGMA user_version").fetchone() == (VERSION,)
            vocabulary.edit_sentence(sentence.id, "Edited.", "Corrigé.")

        with closing(memory_database.open_learning()) as store:
            vocabulary = Vocabulary(store, _facts, "hsk-2025", clock)
            saved = store.saved_sentence_at("kept", 4)
            assert saved is not None and saved.saved_at == WHEN
            assert (
                saved.parts[0].original == "As heard." and saved.original == "Edited."
            )
            assert export_and_import(vocabulary, only_new=True) == (0, 1, 0)
            changed = collection_notes()
            expected_mod = first[key][2] + 1
            assert changed == {
                key: (first[key][0], "Edited.", expected_mod),
                other: first[other],
            }
            vocabulary.edit_sentence(sentence.id, " Edited. ", "Corrigé.")
            assert export_and_import(vocabulary, only_new=True) == (0, 0, 0)
            assert export_and_import(vocabulary) == (0, 0, 2)
            assert collection_notes() == changed
            vocabulary.restore_as_heard(sentence.id)

        with closing(memory_database.open_learning()) as store:
            vocabulary = Vocabulary(store, _facts, "hsk-2025", clock)
            assert export_and_import(vocabulary, only_new=True) == (0, 1, 0)
            assert collection_notes() == {
                key: (first[key][0], "As heard.", expected_mod + 1),
                other: first[other],
            }
            assert export_and_import(vocabulary) == (0, 0, 2)
            assert list(store.saved_sentence_lines("kept")) == [4]
            assert store._db.execute("PRAGMA user_version").fetchone() == (VERSION,)
