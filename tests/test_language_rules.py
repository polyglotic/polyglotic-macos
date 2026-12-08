"""The language table (`core.shared.language_rules`; polyglotic-hq 2403,
1721 section 2.7) answers as the per-language branches and lists it
replaced did: each list below is the literal that stood in the code
before 2403, written out here so a changed row shows."""

from pathlib import Path

import pytest
from tests.lexicon.sample import FakeDictionaryFile
from tests.ui.test_dictionary_fallbacks import pack

from polyglotic_desktop import main
from polyglotic_desktop.adapters.spaced_split import SpacedSplit
from polyglotic_desktop.core.learning.lookups import is_chinese
from polyglotic_desktop.core.lexicon.han import HanSplit
from polyglotic_desktop.core.lexicon.scripts import fits, written_in
from polyglotic_desktop.core.lexicon.thai import ThaiSplit
from polyglotic_desktop.core.lexicon.vietnamese import VietnameseSplit
from polyglotic_desktop.core.lexicon.word_gaps import allowed_lookup_gap
from polyglotic_desktop.core.listening.display import READING_LANGUAGES
from polyglotic_desktop.core.shared.language_rules import primary, rules
from polyglotic_desktop.ports.dictionary import EntryRecord
from polyglotic_desktop.ui_next import fonts

KEY = ("en", "ja", "es", "ru", "ko", "zh", "fr", "de", "pt", "it", "vi", "ar")
"""The 12 key learning languages."""
OTHERS = (
    *("zh-hant", "yue", "th", "hi", "fa", "ur", "mr", "ne", "uk", "be"),
    *("bg", "mk", "sr", "kk", "he", "yi", "el", "wuu", "hak", "nan", "tr", ""),
)

BEFORE_FACES = {
    **dict.fromkeys(("zh", "zh-hans", "wuu", "hak", "nan"), "zh"),
    "zh-hant": "zh-hant",
    **{code: code for code in ("yue", "ja", "ko", "th", "vi", "ar")},
    **dict.fromkeys(("fa", "ur"), "ar"),
    **dict.fromkeys(("hi", "mr", "ne"), "deva"),
    **dict.fromkeys(("ru", "uk", "be"), "cyrl"),
}
"""`fonts.SCRIPTS` before 2403; every other language's faces were Latin."""

BEFORE_WRITTEN = {
    "汉": {"zh", "ja", "yue"},
    "かな": {"ja"},
    "한국": {"ko"},
    "дом": {"ru", "uk", "bg", "mk", "sr", "be", "kk"},
    "ไทย": {"th"},
    "كتاب": {"ar", "fa", "ur"},
    "שלום": {"he", "yi"},
    "λόγος": {"el"},
    "किताब": {"hi", "mr", "ne"},
}
"""`lexicon.scripts.SCRIPTS`' languages written in each script, by a word in
it, before 2403."""


def test_the_reading_lines_languages_are_as_they_were_and_in_order() -> None:
    assert READING_LANGUAGES == ("zh", "yue", "ja", "en", "ru", "ko", "hi")


@pytest.mark.parametrize("code", (*KEY, *OTHERS, "zh-hans", "ZH-Hant"))
def test_each_language_s_faces_are_its_script_s_as_before(code: str) -> None:
    assert fonts.script(code) == BEFORE_FACES.get(code.lower(), "latin")


def test_every_script_with_faces_is_listed_in_the_order_before() -> None:
    before = ("zh", "zh-hant", "yue", "ja", "ko", "th", "vi", "ar", "deva", "cyrl")
    assert (*before, "latin") == fonts.ALL_SCRIPTS
    assert {rules(code).face for code in (*KEY, *OTHERS)} <= set(fonts.ALL_SCRIPTS)


@pytest.mark.parametrize("code", (*KEY, *OTHERS))
def test_a_word_fits_the_languages_written_in_its_script_as_before(code: str) -> None:
    base = code.split("-")[0]  # a row keeps its language whatever its script
    non_latin = set().union(*BEFORE_WRITTEN.values())
    for word, written in BEFORE_WRITTEN.items():
        assert fits(word, code) is (base in written), word
    assert fits("hello", code) is (base not in non_latin)
    taken = written_in("hello", code)  # "": a row in no known language
    assert taken == ("en" if base in non_latin or not code else None)


def test_chinese_and_its_readings_and_spacing() -> None:
    assert [is_chinese(c) for c in ("zh", "zh-hant", "yue", "ja", "en", "")] == [
        *(True, True, True),
        *(False, False, False),
    ]
    assert primary("zh-Hant") == "zh" and primary("en-AU") == "en"
    assert [rules(c).han is not None for c in ("zh", "yue", "ja", "th", "ko")] == [
        *(True, True, True),
        *(False, False),
    ]


def test_only_german_keeps_its_nouns_capitals_in_a_word_gap() -> None:
    assert [allowed_lookup_gap("Haus", c) for c in KEY] == [c == "de" for c in KEY]


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("vi", VietnameseSplit),
        ("th", ThaiSplit),
        ("yue", HanSplit),
        ("ja", SpacedSplit),  # its Sudachi dictionary not here yet
        ("ko", SpacedSplit),
        ("es", SpacedSplit),
        ("de", SpacedSplit),
    ],
)
def test_a_pack_opens_with_its_language_s_word_split(
    tmp_path: Path, code: str, kind: type
) -> None:
    file = FakeDictionaryFile(
        [EntryRecord(f"made:{code}", "word", "", "", ("a word",), 1)],
        {"word": [f"made:{code}"]},
    )
    dictionary, opened = main.open_pack(
        pack(tmp_path, f"made-{code}", code, file), code
    )
    try:
        split = dictionary.word_split
        assert type(split) is kind
        if isinstance(split, SpacedSplit):  # simplemma has no data for Korean
            assert code not in ("ja", "ko") or not split.simplemma
    finally:
        opened.close()
