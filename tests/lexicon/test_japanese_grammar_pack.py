"""Japanese grammar choices through the pack-opening production path."""

from pathlib import Path

from polyglotic_desktop import main
from polyglotic_desktop.adapters.sqlite_dictionary import write_dictionary
from polyglotic_desktop.core.lexicon import japanese_grammar
from polyglotic_desktop.ports.dictionary import EntryRecord
from polyglotic_desktop.ports.word_classes import WordClass


def _write_jmdict(path: Path, *, preferences: str | None) -> None:
    records: list[EntryRecord] = []
    forms: dict[str, list[str]] = {}
    for word, wanted in japanese_grammar.DEFAULT_PREFERENCES:
        lexical_id = f"jmdict:{word}:lexical"
        grammar_id = f"jmdict:{word}:grammar"
        records.extend(
            (
                EntryRecord(
                    lexical_id,
                    word,
                    "",
                    "",
                    ("lexical sense",),
                    sense_classes=((WordClass.NOUN,),),
                ),
                EntryRecord(
                    grammar_id,
                    word,
                    "",
                    "",
                    ("grammatical sense",),
                    sense_classes=((WordClass(wanted),),),
                ),
            )
        )
        forms[word] = [lexical_id, grammar_id]
    info = {"dictionary": "jmdict", "language": "ja"}
    if preferences is not None:
        info[japanese_grammar.INFO_KEY] = preferences
    write_dictionary(path, info, records, forms, with_sense_classes=True)


def test_new_and_existing_jmdict_packs_make_the_same_grammar_choices(
    tmp_path: Path,
) -> None:
    """main.open_pack carries metadata to the learner's ordinary lookup."""
    old_path = tmp_path / "old.sqlite"
    new_path = tmp_path / "new.sqlite"
    _write_jmdict(old_path, preferences=None)
    _write_jmdict(new_path, preferences=japanese_grammar.PACK_VALUE)

    old, old_file = main.open_pack(old_path, "ja")
    new, new_file = main.open_pack(new_path, "ja")
    try:
        for word, _word_class in japanese_grammar.DEFAULT_PREFERENCES:
            expected = f"jmdict:{word}:grammar"
            assert old.lookup(word)[0].entry_id == expected
            assert new.lookup(word)[0].entry_id == expected
    finally:
        old_file.close()
        new_file.close()


def test_invalid_jmdict_preferences_keep_legacy_grammar_choices(tmp_path: Path) -> None:
    path = tmp_path / "invalid.sqlite"
    _write_jmdict(path, preferences="て=not-a-word-class")

    dictionary, file = main.open_pack(path, "ja")
    try:
        assert dictionary.lookup("て")[0].entry_id == "jmdict:て:grammar"
    finally:
        file.close()
