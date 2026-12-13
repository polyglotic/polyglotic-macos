"""Each language's rules as data (polyglotic-hq 1721 section 2.7; 2403).

Code asks the table, never the code: adding a language is a row, plus at
most one engine of a new kind. Engines stay code and are picked by kind.

The table is in `core.shared` so every context may read it (`contexts-
independent` keeps `core.learning` and `core.listening` from importing
`core.lexicon`). Codes are protocol.md's, lower case (`zh`, `zh-hant`,
`yue`, `en`); a code with a region the table has no row for takes its
first part's row, and a language with no row is written in Latin letters
with spaces between its words, with no reading line.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType


class Split(StrEnum):
    """How a line is cut into words: its word split's kind, which
    `main.open_pack` turns into an engine."""

    SPACES = "spaces"  # between spaces, lemmas by simplemma (`SpacedSplit`)
    HAN = "han"  # Chinese characters, by the dictionary's words (`HanSplit`)
    JAPANESE = "japanese"  # Sudachi's, with its readings and word classes
    KOREAN = "korean"  # spaces; its own forms and compounds, no simplemma (510)
    THAI = "thai"  # the Thai pack's cost split
    VIETNAMESE = "vietnamese"  # syllables joined into the pack's words


class ReadingLine(StrEnum):
    """The reading line a language can have (decision 0155; polyglotic-hq 511)."""

    PINYIN = "pinyin"  # Mandarin's, or zhuyin by the learner's choice
    JYUTPING = "jyutping"  # Cantonese's (decision 0160)
    FURIGANA = "furigana"  # Japanese's: kana, romaji or both
    RESPELLING = "respelling"  # English's, as it sounds (KAY-oss; DECISIONS #200)
    STRESS = "stress"  # Russian's, marked on its letters (молоко́)
    ROMANIZATION = "romanization"  # Korean's Revised Romanization (hangugeo)
    LATIN = "latin"  # Hindi's, in Latin letters (kitāb)


class Han(StrEnum):
    """Whose Chinese characters a language's are."""

    MANDARIN = "mandarin"  # in either script: the Chinese dictionary's
    CANTONESE = "cantonese"  # its own (polyglotic-hq 371)
    KANJI = "kanji"  # Japanese's: a Japanese face, read in kana


class Years(StrEnum):
    """How a year written in digits is read aloud."""

    HAN = "han"  # digit by digit in Chinese numerals, before 年
    ENGLISH = "english"  # in pairs (nineteen ninety-nine)


@dataclass(frozen=True, slots=True)
class CompoundRules:
    """A language's choices for compounds written without separators."""

    links: tuple[str, ...]
    cut_short: tuple[str, ...]
    participle: str


@dataclass(frozen=True, slots=True)
class LanguageRules:
    """What sets one language apart. The defaults are a language written in
    Latin letters with spaces between its words, and nothing more."""

    code: str
    """Its code ("" for a language with no row of its own)."""
    scripts: tuple[str, ...] = ("latin",)
    """The scripts its words are written in (`lexicon.scripts`' names): a
    word in one of them on its row stays its row's language."""
    face: str = "latin"
    """The script its captions' faces are chosen by (`fonts`' keys)."""
    split: Split = Split.SPACES
    reading: ReadingLine | None = None
    """Its reading line, if it can have one."""
    han: Han | None = None
    """Whose Chinese characters it writes, if it writes them."""
    capitalised_nouns: bool = False
    """Its nouns are written with a capital (German's), wherever they are."""
    traditional: str | None = None
    """The code its lines take shown in Traditional characters, when the
    learner shows Mandarin so: its faces' (polyglotic-hq 482)."""
    vowel_marks: bool = False
    """Its captions are written without its vowel marks, which its pack
    keeps in each entry's marked form (Arabic's; polyglotic-hq 380)."""
    years: Years | None = None
    """How a year in digits is read aloud, if it's read as a year."""
    compounds: CompoundRules | None = None
    """How closed compounds are split, if this language writes them."""
    close_to: str | None = None
    """A close language whose dictionary and knowledge its lines borrow
    where it has none of its own here: speech recognition labels some
    Indonesian lines Malay for a caption or two (polyglotic-hq 2878)."""

    @property
    def chinese(self) -> bool:
        """Mandarin in either script, or Cantonese."""
        return self.han is Han.MANDARIN or self.han is Han.CANTONESE


_ROWS = (
    # the reading lines' languages first, in `display.READING_LANGUAGES`' order
    LanguageRules(
        "zh", ("han",), "zh", Split.HAN, ReadingLine.PINYIN, Han.MANDARIN,
        traditional="zh-hant", years=Years.HAN,
    ),
    LanguageRules(
        "zh-hant", ("han",), "zh-hant", Split.HAN, ReadingLine.PINYIN, Han.MANDARIN,
        years=Years.HAN,
    ),
    LanguageRules(
        "yue", ("han",), "yue", Split.HAN, ReadingLine.JYUTPING, Han.CANTONESE,
        years=Years.HAN,
    ),
    LanguageRules(
        "ja", ("han", "kana"), "ja", Split.JAPANESE, ReadingLine.FURIGANA, Han.KANJI
    ),
    LanguageRules("en", reading=ReadingLine.RESPELLING, years=Years.ENGLISH),
    LanguageRules("ru", ("cyrillic",), "cyrl", reading=ReadingLine.STRESS),
    LanguageRules("ko", ("hangul",), "ko", Split.KOREAN, ReadingLine.ROMANIZATION),
    LanguageRules("hi", ("devanagari",), "deva", reading=ReadingLine.LATIN),
    # the other key learning languages
    LanguageRules("es"),
    LanguageRules("fr"),
    LanguageRules("de", capitalised_nouns=True, compounds=CompoundRules(
        ("", "s", "es", "n", "en", "e", "er", "ens"), ("e", "en", "n"),
        r"(?<=en)d(?:e[mnrs]?)?$",
    )),
    LanguageRules("pt"),
    LanguageRules("it"),
    LanguageRules("vi", face="vi", split=Split.VIETNAMESE),
    LanguageRules("ar", ("arabic",), "ar", vowel_marks=True),
    # the rest with a rule of their own
    LanguageRules("th", ("thai",), "th", Split.THAI),
    LanguageRules("ms", close_to="id"),
    LanguageRules("fa", ("arabic",), "ar"),
    LanguageRules("ur", ("arabic",), "ar"),
    LanguageRules("mr", ("devanagari",), "deva"),
    LanguageRules("ne", ("devanagari",), "deva"),
    LanguageRules("uk", ("cyrillic",), "cyrl"),
    LanguageRules("be", ("cyrillic",), "cyrl"),
    # Windows draws these Cyrillic ones in its Latin faces
    LanguageRules("bg", ("cyrillic",)),
    LanguageRules("mk", ("cyrillic",)),
    LanguageRules("sr", ("cyrillic",)),
    LanguageRules("kk", ("cyrillic",)),
    LanguageRules("he", ("hebrew",)),
    LanguageRules("yi", ("hebrew",)),
    LanguageRules("el", ("greek",)),
    # Chinese's other languages: Chinese faces; their words are told apart
    # as a row in Latin letters' are (`lexicon.scripts`), as before 2403
    LanguageRules("wuu", face="zh"),
    LanguageRules("hak", face="zh"),
    LanguageRules("nan", face="zh"),
)  # fmt: skip

LANGUAGES: Mapping[str, LanguageRules] = MappingProxyType({r.code: r for r in _ROWS})
"""Every language with a rule of its own, by code."""

OTHER = LanguageRules("")
"""A language with no row: Latin letters, spaces, no reading line."""


def primary(code: str) -> str:
    """A code's first part, lower case: `zh-hant` -> `zh`, `en-AU` -> `en` -
    one language whatever its script or region."""
    return code.lower().split("-")[0]


def rules(code: str | None) -> LanguageRules:
    """The rules of the language `code` names: its own row, else its first
    part's, else `OTHER`'s."""
    if not code:
        return OTHER
    lowered = code.lower()
    found = LANGUAGES.get(lowered)
    if found is None:
        found = LANGUAGES.get(lowered.split("-")[0], OTHER)
    return found
