"""Saved sentences for Anki: a note like a word's -
the front what was said with its saved words marked, the back its word
links underlined on both sides - in the CSV and the deck file, each
exported once when only new ones are wanted."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from functools import cache
from pathlib import Path

import pytest
from tests import legacy_clips
from tests.learning.fakes import Clock, MemoryLearningStore
from tests.learning.test_vocabulary import lookup
from tests.sqlite_files import MemoryDatabase

from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.learning.anki import (
    LINK_COLOURS,
    sentence_csv_rows,
    sentence_guid,
    sentence_note,
)
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.learning.sentences import (
    SavedSentence,
    SentenceLink,
    SentencePart,
)
from polyglotic_desktop.core.learning.vocabulary import (
    AnkiFormat,
    Vocabulary,
    sentence_key,
    words_and_sentences,
)
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.platform.clip_store import flac

AT = datetime(2026, 11, 17, 4, 0, tzinfo=UTC)
PINK, TEAL = (f'<span style="border-bottom: 2px solid {c}">' for c in LINK_COLOURS[:2])

TWO_CAPTIONS = SavedSentence(
    "abc",
    "我今天去超市。买水果",
    "I went to the supermarket today. To buy <fruit>",
    (
        SentencePart(
            "我今天去超市。",
            "I went to the supermarket today.",
            (SentenceLink((4, 6), (14, 25)), SentenceLink((0, 1), (0, 1), key=False)),
            "Discord",
        ),
        SentencePart(
            "买水果", "To buy <fruit>", (SentenceLink((1, 3), (7, 14)),), "You"
        ),
    ),
    AT,
    "en",
)


def word(headword: str, traditional: str = "") -> SavedWord:
    return SavedWord(
        EntryId(f"x:{headword}"), headword, traditional, "", "", "", "", AT
    )


def test_the_front_marks_the_saved_words_and_the_back_underlines_links() -> None:
    note = sentence_note(TWO_CAPTIONS, [word("超市"), word("水果")])
    assert note.front == "我今天去<b>超市</b>。买<b>水果</b>"
    # each key link its own colour, the same on both sides; minor ones not
    assert note.original == f"我今天去{PINK}超市</span>。买{TEAL}水果</span>"
    assert note.translation == (
        f"I went to the {PINK}supermarket</span> today. "
        f"To buy {TEAL}&lt;fruit&gt;</span>"
    )
    assert note.speakers == "Discord · You"


def test_an_english_saved_word_is_marked_as_a_whole_word_in_any_case() -> None:
    sentence = SavedSentence(
        "e", "Run, he runs to the run-down shop", "", (SentencePart("x"),), AT
    )
    note = sentence_note(sentence, [word("run")])
    assert note.front == "<b>Run</b>, he runs to the <b>run</b>-down shop"


def test_a_csv_row_is_a_basic_card_with_its_own_guid_and_tags() -> None:
    (row,) = sentence_csv_rows([sentence_note(TWO_CAPTIONS, [])])
    front, back, tags, reading, meaning, original, translation, guid = row
    assert front == "我今天去超市。买水果"
    assert back.startswith(f"<div>我今天去{PINK}超市</span>")
    assert "Discord · You" in back
    assert tags == "polyglotic polyglotic::sentence"
    assert (reading, meaning) == ("", "")
    assert guid == sentence_guid("abc") == "polyglotic:sentence:abc"
    assert original.startswith("我今天去") and translation.startswith("I went")


def test_a_cell_that_would_be_a_formula_is_written_as_text() -> None:
    sentence = SavedSentence("f", "- Who's there?", "", (SentencePart("x"),), AT)
    (row,) = sentence_csv_rows([sentence_note(sentence, [])])
    assert row[0].startswith("&#45;")


def test_sentences_are_exported_with_the_words_and_once_when_only_new() -> None:
    clock = Clock()
    vocab = Vocabulary(MemoryLearningStore(), lookup, "hsk-2025", clock=clock)
    vocab.save(
        EntryId("x:超市"), "超市", "超市", "chāo shì", "supermarket", LookupContext("我今天去超市。"),
    )  # fmt: skip
    first = vocab.save_sentence(TWO_CAPTIONS.parts, "我今天去超市。", "")
    export = vocab.anki_words().export(language="zh")
    assert export.counts == (1, 1)
    assert export.entry_ids[-1] == sentence_key(first.id)
    (deck,) = export.sentences
    assert (deck.language, deck.front) == ("zh", "我今天去<b>超市</b>。")
    assert "polyglotic:sentence:" in export.text

    vocab.edit_sentence(first.id, "我去了市场。", "I went to the market.")
    edited = vocab.anki_words().export(language="zh").sentences[0]
    assert edited.front == "我去了市场。"
    assert edited.translation == "I went to the market."

    vocab.mark_exported(export.entry_ids, AnkiFormat.DECK)
    clock.advance(minutes=1)
    second = vocab.save_sentence(TWO_CAPTIONS.parts, "买水果", "")
    again = vocab.anki_words(only_new=True).export(language="zh")
    assert [s.sentence_id for s in again.sentences] == [second.id]
    assert again.counts == (0, 1)
    # the CSV has its own: both are new to it
    assert len(vocab.anki_words(True, AnkiFormat.CSV).export().sentences) == 2


@pytest.mark.row(33)
@pytest.mark.parametrize("background", [False, True])
def test_edited_sentence_is_exportable_again_after_restart_without_other_notes(
    learning_file: Path, background: bool
) -> None:
    # Exercise a full file close and restart after both direct and queued writes.
    clock = Clock()
    word = EntryId("x:market")
    with closing(
        BackgroundLearningStore(lambda: SqliteLearningStore(learning_file))
        if background
        else SqliteLearningStore(learning_file)
    ) as store:
        vocab = Vocabulary(store, lookup, "hsk-2025", clock=clock)
        vocab.save(word, "market", "", "", "shop", LookupContext(""))
        sentence = vocab.save_sentence(
            (SentencePart("They went out.", "Ils sont sortis."),),
            "They went out.",
            "Ils sont sortis.",
        )
        other = vocab.save_sentence(
            (SentencePart("They stayed in."),), "They stayed in.", ""
        )
        guid = f"polyglotic:sentence:{sentence.id}"
        for file in AnkiFormat:
            snapshot = vocab.anki_words(file=file)
            exported = snapshot.export(language="en")
            assert {note.guid for note in exported.sentences} == {
                guid,
                f"polyglotic:sentence:{other.id}",
            }
            vocab.mark_exported(exported.entry_ids, file, snapshot=snapshot)

        clock.advance(minutes=1)
        vocab.edit_sentence(sentence.id, " They went out. ", "Ils sont sortis.")
        for file in AnkiFormat:
            assert vocab.anki_words(True, file).export().entry_ids == ()

        vocab.edit_sentence(sentence.id, "They went home.", "Ils sont rentrés.")
        assert vocab.anki_words(True, AnkiFormat.CSV).export().entry_ids == (
            sentence_key(sentence.id),
        )

    with closing(SqliteLearningStore(learning_file)) as store:
        again = Vocabulary(store, lookup, "hsk-2025", clock=clock)
        saved = again.sentence(sentence.id)
        assert saved is not None and saved.heard_original == "They went out."
        assert (
            saved.heard_translation == "Ils sont sortis."
            and saved.saved_at == sentence.saved_at
        )
        assert again.is_exported(word) and again.is_exported(sentence_key(other.id))
        for file in AnkiFormat:
            snapshot = again.anki_words(True, file)
            result = snapshot.export(language="en")
            assert result.counts == (0, 1) and result.entry_ids == (
                sentence_key(sentence.id),
            )
            (note,) = result.sentences
            assert (note.guid, note.front, note.translation) == (
                guid,
                "They went home.",
                "Ils sont rentrés.",
            )
            assert "They went home." in result.text and guid in result.text
            again.mark_exported(result.entry_ids, file, snapshot=snapshot)
        again.restore_as_heard(sentence.id)

    with closing(SqliteLearningStore(learning_file)) as store:
        restored = Vocabulary(store, lookup, "hsk-2025", clock=clock)
        for file in AnkiFormat:
            result = restored.anki_words(True, file).export(language="en")
            assert result.counts == (0, 1)
            (note,) = result.sentences
            assert (note.guid, note.front, note.translation) == (
                guid,
                "They went out.",
                "Ils sont sortis.",
            )


def test_a_failed_export_marker_change_rolls_back_the_sentence_edit(
    memory_database: MemoryDatabase,
) -> None:
    # Read the committed state from a new connection after the trigger aborts.
    with closing(memory_database.open_learning()) as store:
        vocab = Vocabulary(store, lookup, "hsk-2025")
        original = vocab.save_sentence((SentencePart("As heard."),), "As heard.", "")
        for file in AnkiFormat:
            vocab.mark_exported((sentence_key(original.id),), file)
        store._db.execute(
            "CREATE TEMP TRIGGER block_sentence_export BEFORE DELETE ON anki_csv_exports "
            "BEGIN SELECT RAISE(ABORT, 'export row held'); END"
        )
        with pytest.raises(sqlite3.IntegrityError, match="export row held"):
            vocab.edit_sentence(original.id, "An edit must be atomic.", "")
        assert vocab.sentence(original.id) == original
        assert "export_revised_at" not in {
            row[1] for row in store._db.execute("PRAGMA table_info(saved_sentences)")
        }
        for file in AnkiFormat:
            assert vocab.anki_words(True, file).export().entry_ids == ()

    with closing(memory_database.open_learning()) as store:
        reread = Vocabulary(store, lookup, "hsk-2025")
        assert reread.sentence(original.id) == original
        for file in AnkiFormat:
            assert reread.anki_words(True, file).export().entry_ids == ()


def test_words_and_sentences_are_counted_from_any_iterable() -> None:
    keys = (EntryId("cedict:a"), sentence_key("s1"), EntryId("ecdict:b"))
    assert words_and_sentences(iter(keys)) == (2, 1)


def test_export_respects_owned_audio(
    disposable_store_dir: Path, memory_database: MemoryDatabase
) -> None:
    """Words -> Export to Anki attaches only each saved sentence's bounded owned clip.

    Never leaks session recordings, recent clips or unrelated sentences; keeps
    no-clip sentences TTS-compatible; keeps CSV text-only; enforces bounds before
    loading clip BLOBs.
    """
    import hashlib
    import io
    import zipfile
    from types import SimpleNamespace

    import numpy as np
    import soundfile as sf
    from PySide6.QtCore import QEventLoop
    from PySide6.QtWidgets import QApplication, QFileDialog
    from tests.test_anki_package import read_apkg
    from tests.test_audio_clips import memory_clip_store

    from polyglotic_desktop.adapters.anki_package import GenankiDeckWriter
    from polyglotic_desktop.core.listening.clip_limits import RECENT_SECONDS, STORE_MIB
    from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
    from polyglotic_desktop.main.sentence_audio import attach_owned_clips
    from polyglotic_desktop.platform.clip_recorder import ClipRecorder
    from polyglotic_desktop.platform.session_audio import SessionAudio
    from polyglotic_desktop.ports.clips import ClipMode, Recording
    from polyglotic_desktop.ui_next.words_page import WordsPage

    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)

    def _tone_i16(hz: float, seconds: float = 0.5) -> np.ndarray:
        t = (
            np.arange(round(VAD_SAMPLE_RATE * seconds), dtype=np.float32)
            / VAD_SAMPLE_RATE
        )
        return np.rint(0.35 * np.sin(2 * np.pi * hz * t) * 32768).astype(np.int16)

    # Keep a real Opus recording beside the two files saved through the UI
    # so a leak from the session into the exported package is observable.
    audio = SessionAudio(disposable_store_dir / "session-recordings")
    vocab = Vocabulary(MemoryLearningStore(), lookup, "en-frequency", clock=Clock(AT))

    with (
        memory_clip_store(memory_database) as store,
        closing(ClipRecorder(store, session_audio=audio)) as clips,
    ):
        # Owned sentence with its own bounded FLAC clip.
        owned = vocab.save_sentence(
            (SentencePart("Owned clip sentence.", "Phrase possédée."),),
            "Owned clip sentence.",
            "Phrase possédée.",
            session_id="sess-1",
            line_number=1,
            spoken_language="en",
        )
        # Sentence referencing a session recording, with NO owned ClipMode.SENTENCE clip.
        unowned = vocab.save_sentence(
            (SentencePart("Session-only sentence.", "Phrase sans clip."),),
            "Session-only sentence.",
            "Phrase sans clip.",
            session_id="sess-1",
            line_number=2,
            spoken_language="en",
        )

        owned_flac = flac(_tone_i16(440.0, seconds=20))
        session_flac = flac(_tone_i16(910.0))
        recent_flac = flac(_tone_i16(1100.0))
        unrelated_flac = flac(_tone_i16(1320.0))

        store.append(
            Recording(owned.id, "sess-1", 1.0, ClipMode.SENTENCE, "src", 0),
            [(0, owned_flac)],
        )
        # Session FLAC, recent clip, unrelated sentence clip and session Opus must never leak.
        legacy_clips.seed_legacy_session(
            store,
            Recording("sess-1-flac", "sess-1", 1.0, ClipMode.SESSION, "src", 0),
            [(0, session_flac)],
        )
        store.append(
            Recording("recent-1", "sess-1", 1.0, ClipMode.RECENT, "src", 0),
            [(0, recent_flac)],
        )
        store.append(
            Recording("unrelated-sentence", "sess-2", 1.0, ClipMode.SENTENCE, "src", 0),
            [(0, unrelated_flac)],
        )
        writer = audio.open("sess-1", "src", "Source", 0)
        writer.write(_tone_i16(910.0).astype(np.float32) / 32768.0)
        writer.close()

        # Over-duration sentence clip (> RECENT_SECONDS) must be refused without embedding.
        overlong = vocab.save_sentence(
            (SentencePart("Too long clip.", ""),),
            "Too long clip.",
            "",
            spoken_language="en",
        )
        overlong_pos = (RECENT_SECONDS + 5) * VAD_SAMPLE_RATE
        store.append(
            Recording(overlong.id, "sess-3", 1.0, ClipMode.SENTENCE, "src", 0),
            [(0, owned_flac), (overlong_pos, owned_flac)],
        )

        learner = SimpleNamespace(
            language="en",
            vocabulary=vocab,
            deck_writer=GenankiDeckWriter(),
            describe=lambda _entry: None,
            search_lines={},
            reading_ahead=False,
        )
        page = WordsPage([learner])
        page.use_sentence_clips(lambda sentences: attach_owned_clips(clips, sentences))
        try:
            apkg_path = disposable_store_dir / "exported.apkg"
            csv_path = disposable_store_dir / "exported.csv"

            def _trigger_export(action_name: str, target_path: Path) -> None:
                loop = QEventLoop()
                page.export_done.connect(loop.quit)
                with pytest.MonkeyPatch.context() as patch:
                    patch.setattr(
                        QFileDialog,
                        "getSaveFileName",
                        staticmethod(lambda *_a, **_k: (str(target_path), "")),
                    )
                    page.export_anki.click()
                    app.processEvents()
                    menu = page.export_menu
                    assert menu is not None
                    action = next(
                        a for a in menu.actions() if a.objectName() == action_name
                    )
                    action.trigger()
                    menu.close()
                    loop.exec()
                page.export_done.disconnect(loop.quit)

            _trigger_export("words.export_deck", apkg_path)
            assert apkg_path.is_file()
            apkg_bytes = apkg_path.read_bytes()
            package = read_apkg(apkg_bytes, media_count=1)

            owned_guid = sentence_guid(owned.id)
            unowned_guid = sentence_guid(unowned.id)
            overlong_guid = sentence_guid(overlong.id)
            assert {owned_guid, unowned_guid, overlong_guid} == set(package.notes)

            expected_name = hashlib.sha256(owned_flac).hexdigest() + ".flac"
            assert package.media == {expected_name: owned_flac}
            assert (
                package.notes[owned_guid]["SentenceAudio"] == f"[sound:{expected_name}]"
            )
            # No-clip compatibility: unowned and over-duration sentences stay empty for TTS.
            assert package.notes[unowned_guid]["SentenceAudio"] == ""
            assert package.notes[overlong_guid]["SentenceAudio"] == ""
            model = package.models["Polyglotic English sentence"]
            assert (
                "{{SentenceAudio}}{{^SentenceAudio}}{{tts en_US:Sentence}}{{/SentenceAudio}}"
                in model["tmpls"][0]["qfmt"]
            )
            # No session, recent, or unrelated bytes anywhere in the archive.
            with zipfile.ZipFile(io.BytesIO(apkg_bytes)) as archive:
                members = {name: archive.read(name) for name in archive.namelist()}
            for forbidden in (session_flac, recent_flac, unrelated_flac):
                assert all(forbidden not in blob for blob in members.values())
            assert all(b"OggS" not in blob for blob in members.values())

            # CSV export stays text-only (no audio bytes or [sound:] tags).
            _trigger_export("words.export_csv", csv_path)
            csv_text = csv_path.read_text(encoding="utf-8")
            assert "Owned clip sentence." in csv_text
            assert "[sound:" not in csv_text and ".flac" not in csv_text

            # Clip-store memory bound enforced BEFORE loading BLOB bytes.
            export_snapshot = vocab.anki_words().export(language="en")
            owned_deck = next(
                s for s in export_snapshot.sentences if s.sentence_id == owned.id
            )
            repeat = STORE_MIB.value * 1024**2 // len(owned_flac) + 1
            read_called = False
            real_read = sf.read

            def fail_if_decoded(*args, **kwargs):
                nonlocal read_called
                read_called = True
                return real_read(*args, **kwargs)

            with pytest.MonkeyPatch.context() as patch:
                # Every entry in this allowance check references the same saved
                # clip. Read its actual size from SQLite once, then count it in full
                # for every copy, leaving the export and decode paths untouched.
                size = cache(store.sentence_flac_size)
                patch.setattr(store, "sentence_flac_size", size)
                patch.setattr(sf, "read", fail_if_decoded)
                with pytest.raises(OSError, match="allowance"):
                    attach_owned_clips(clips, [owned_deck] * repeat)
            assert size(owned.id) == len(owned_flac)
            assert not read_called, "loaded BLOB bytes before checking STORE_MIB bound"
        finally:
            page.close()
            page.deleteLater()
            app.processEvents()


def test_single_block_sentence_flac_rejects_spoofed_overlong_duration(
    memory_database: MemoryDatabase,
) -> None:
    """L1: single-block sentence_flac must verify decoded frame count <= max_frames."""
    import numpy as np
    from tests.test_audio_clips import memory_clip_store

    from polyglotic_desktop.core.listening.clip_limits import RECENT_SECONDS
    from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
    from polyglotic_desktop.main.sentence_audio import attach_owned_clips
    from polyglotic_desktop.platform.clip_recorder import ClipRecorder
    from polyglotic_desktop.ports.anki_deck import DeckSentence
    from polyglotic_desktop.ports.clips import ClipMode, Recording

    with (
        memory_clip_store(memory_database) as store,
        closing(ClipRecorder(store)) as clips,
    ):
        long_silence = np.zeros((RECENT_SECONDS + 5) * VAD_SAMPLE_RATE, dtype=np.int16)
        spoofed = bytearray(flac(long_silence))
        orig_si = int.from_bytes(spoofed[18:26], "big")
        spoofed[18:26] = ((orig_si & ~((1 << 36) - 1)) | 1).to_bytes(8, "big")
        store.append(
            Recording("s-spoof-long", "sess", 1.0, ClipMode.SENTENCE, "src", 0),
            [(0, bytes(spoofed))],
        )
        assert store.has("s-spoof-long")
        assert store.sentence_flac("s-spoof-long") is None
        deck = DeckSentence(
            guid="g-spoof",
            language="en",
            front="Long",
            original="Long",
            translation="",
            speakers="",
            sentence_id="s-spoof-long",
            tags=(),
            changed=AT,
        )
        (attached,) = attach_owned_clips(clips, [deck])
        assert attached.clip_flac is None
