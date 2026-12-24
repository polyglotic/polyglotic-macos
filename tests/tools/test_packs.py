"""The basic dictionary packs, end to end on
small fixtures in the sources' real formats: Wiktionary as kaikki.org
extracts it, JMdict as jmdict-simplified's JSON, the JLPT CSV, wordfreq."""

import gzip
import json
import shutil
import sqlite3
import zipfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, replace
from functools import cache
from io import BytesIO
from pathlib import Path
from types import MappingProxyType
from typing import Any
from unittest.mock import patch

import pytest
from pytest import MonkeyPatch
from tests.tools.wordfreq_data import msgpack
from tools.dictionaries import coverage, kaikki, packs, rank_check, wordfreq_ranks
from tools.dictionaries import sources as sources_module

from polyglotic_desktop.adapters import spaced_split
from polyglotic_desktop.adapters.spaced_split import SpacedSplit
from polyglotic_desktop.adapters.sqlite_dictionary import RANKS, SqliteDictionary
from polyglotic_desktop.core.lexicon import japanese_grammar
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.lexicon.thai import ThaiSplit
from polyglotic_desktop.core.lexicon.vietnamese import VietnameseSplit
from polyglotic_desktop.ports.dictionary import EntryRecord


def sense(gloss: str, form_of: str = "", **extra: object) -> dict[str, object]:
    out: dict[str, object] = {"glosses": [gloss], **extra}
    if form_of:
        out["form_of"] = [{"word": form_of}]
        out["tags"] = ["form-of"]
    return out


def line(word: str, pos: str, *senses: dict[str, object], **extra: object) -> str:
    obj = {"word": word, "pos": pos, "lang_code": "es", "senses": list(senses), **extra}
    return json.dumps(obj, ensure_ascii=False)


SPANISH = [
    line("casa", "noun", sense("house"), etymology_number=1),
    line("casa", "verb", sense("inflection of casar:", "casar"), etymology_number=2),
    line("casas", "noun", sense("plural of casa", "casa")),
    line("casas", "verb", sense("second-person singular of casar", "casar")),
    line("casar", "verb", sense("to marry")),
    line(
        "saber",
        "verb",
        sense("to know"),
        forms=[
            {"form": "es-conj", "tags": ["table-tags"]},
            {"form": "saber", "tags": ["infinitive"]},
            {"form": "sé", "tags": ["first-person", "present"]},
            {"form": "me sé", "tags": ["reflexive"]},
        ],
        sounds=[{"ipa": "/saˈbeɾ/"}],
    ),
    line("saber", "noun", sense("knowledge")),
    line("supe", "verb", sense("first-person singular preterite of saber", "saber")),
    # a short form counts from a table only with a page of its own
    line("sé", "verb", sense("first-person singular present of saber", "saber")),
    line("decir", "verb", sense("to say")),
    line(
        "dímelo",
        "verb",
        sense(
            "imperative of decir",
            "decir combined with indirect object me and direct object lo",
        ),
    ),
    line("hacer", "verb", sense("to do"), sense("to make")),
    line("rarísimo", "adj", sense("very rare")),  # no frequency: cut
    line("a la vez", "phrase", sense("at once")),  # a phrase: not a word
    # an abbreviation in capitals written like a common word: "NO" is
    # noroeste's, "no" is no
    line("no", "adv", sense("no, not")),
    # a letter, on a page split by language
    line("i/languages A to L", "character", sense("The ninth letter")),
    line("noroeste", "noun", sense("northwest")),
    line("NO", "noun", sense("abbreviation of noroeste", "noroeste")),
    "not json {",
]


def fr(word: str, pos: str, *senses: dict[str, object], **extra: object) -> str:
    obj = {"word": word, "pos": pos, "lang_code": "fr", "senses": list(senses), **extra}
    return json.dumps(obj, ensure_ascii=False)


FRENCH = [
    fr("homme", "noun", sense("man"), sounds=[{"ipa": "/ɔm/"}]),
    fr("hommes", "noun", sense("plural of homme", "homme")),
    fr("l'", "article", sense("the (before a vowel)")),
    fr("aujourd'hui", "adv", sense("today")),
    fr(
        "avoir",
        "verb",
        sense("to have"),
        forms=[{"form": "ai", "tags": ["first-person", "present"]}],
    ),
]


def ru(word: str, pos: str, *senses: dict[str, object], **extra: object) -> str:
    obj = {"word": word, "pos": pos, "lang_code": "ru", "senses": list(senses), **extra}
    return json.dumps(obj, ensure_ascii=False)


def forms(*pairs: tuple[str, str]) -> list[dict[str, object]]:
    """A headword's `forms`: (form, its tags space-separated)."""
    return [{"form": f, "tags": t.split()} for f, t in pairs]


RUSSIAN = [
    ru(
        "рука",
        "noun",
        sense("hand"),
        sense("arm"),
        forms=forms(
            ("рука́", "canonical feminine inanimate"),
            ("ruká", "romanization"),
            ("ручно́й", "adjective relational"),  # another word
            ("ру́чка", "diminutive"),  # another word
            ("ru-noun-table", "inflection-template"),
            ("ру́ку", "accusative singular"),
            ("ру́ки", "nominative plural"),
            ("руки́", "genitive singular"),
        ),
        sounds=[{"ipa": "[rʊˈka]"}],
    ),
    ru(
        "руку",
        "noun",
        sense("accusative singular of рука́ (ruká)", "рука́"),
        forms=forms(("ру́ку", "canonical")),
    ),
    ru(
        "говорить",
        "verb",
        sense("to speak, to talk"),
        forms=forms(
            ("говори́ть", "canonical imperfective"),
            ("сказа́ть", "perfective"),  # its aspect partner: another word
            ("говорю́", "first-person present singular"),
            ("говоря́щий", "active participle present"),
            ("говоря́", "adverbial participle present"),
            ("govorjú", "first-person present singular"),  # a romanisation
        ),
    ),
    ru(
        "сказать",
        "verb",
        sense("to say, to tell"),
        forms=forms(
            ("сказа́ть", "canonical perfective"),
            ("ска́занный", "participle passive past"),
            ("сказа́л", "masculine singular past"),
        ),
    ),
    ru("ещё", "adv", sense("still, yet")),  # ё: always stressed, no mark
    ru(
        "стоимость",
        "noun",
        {
            "glosses": ["cost, value, worth"],
            "form_of": [{"word": "стоить"}],
            "tags": ["form-of", "noun-from-verb"],
        },
        forms=forms(("сто́имость", "canonical")),
    ),
    ru(
        "США",
        "name",
        {
            "glosses": ["initialism of Соединённые Шта́ты Аме́рики: USA"],
            "alt_of": [{"word": "Соединённые Шта́ты Аме́рики"}],
            "tags": ["abbreviation", "alt-of", "initialism", "plural"],
        },
    ),
    ru(
        "я",
        "pron",
        sense("I"),
        # the table of every personal pronoun, on each one's page
        forms=forms(("её", "feminine genitive personal pronoun third-person")),
    ),
    ru("я", "character", sense("The thirty-third letter of the Russian alphabet")),
    ru("она", "pron", sense("she"), forms=forms(("она́", "canonical"))),
    ru("её", "pron", sense("genitive of она́", "она́")),
    # an affix and a name written like a common word: neither is "в" or
    # "или"
    ru("в", "prep", sense("in")),
    ru("в-", "prefix", sense("in-, into")),
    ru("-ить", "suffix", sense("forms verbs")),
    ru("или", "conj", sense("or")),
    ru("Или", "name", sense("Ili (a river in Kazakhstan)")),
    ru("земля", "noun", sense("earth, soil"), forms=forms(("земли", "genitive"))),
    ru("Земля", "name", sense("Earth"), forms=forms(("Земли", "genitive"))),
]


def vi(word: str, pos: str, *senses: dict[str, object], **extra: object) -> str:
    obj = {"word": word, "pos": pos, "lang_code": "vi", "senses": list(senses), **extra}
    return json.dumps(obj, ensure_ascii=False)


VIETNAMESE = [
    vi("học sinh", "noun", sense("pupil, student"), sounds=[{"ipa": "[hawk͡p̚ sïŋ]"}]),
    vi("học", "verb", sense("to study")),
    vi("sinh", "verb", sense("to give birth")),  # never alone in the subtitles
    vi("sinh viên", "noun", sense("university student")),
    vi("bất kì", "det", sense("any; whatever")),
    vi(
        "bất kỳ",
        "det",
        {
            "glosses": ["alternative spelling of bất kì"],
            "alt_of": [{"word": "bất kì"}],
            "tags": ["alt-of"],
        },
    ),
    vi("學生", "character", sense("Hán Nôm form of học sinh")),  # not a caption's
    vi("Việt Nam", "name", sense("Vietnam")),
    vi("lâu lắm", "adv", sense("for a very long time")),  # never said: cut
]
SUBTITLES_VI = "".join(
    f"{line}\n"
    for line in (
        "Các học sinh học bài.",
        "Học sinh và sinh viên ở Việt Nam.",
        "Bất kỳ ai?",
        "bất kì",
    )
)
"""Vietnamese subtitles, as OPUS's monolingual OpenSubtitles file has them."""


def th(word: str, pos: str, *senses: dict[str, object], **extra: object) -> str:
    obj = {"word": word, "pos": pos, "lang_code": "th", "senses": list(senses), **extra}
    return json.dumps(obj, ensure_ascii=False)


def roman(said: str, *others: tuple[str, str]) -> list[dict[str, object]]:
    """A Thai entry's `forms`: its romanization, then (form, tag) pairs."""
    forms: list[dict[str, object]] = [{"form": said, "tags": ["romanization"]}]
    return forms + [{"form": f, "tags": [tag]} for f, tag in others]


THAI = [
    th("ไทย", "noun", sense("Thai"), forms=roman("tai", ("ไท", "alternative"))),
    # its classifier and an abstract noun are other words, not its forms
    th("หมา", "noun", sense("dog"), forms=roman("mǎa", ("ตัว", "classifier"))),
    th("ดี", "adj", sense("good"), forms=roman("dii", ("ความดี", "abstract-noun"))),
    th("ตัว", "noun", sense("body"), forms=roman("dtuua")),
    th("กิน", "verb", sense("to eat"), forms=roman("gin")),
    th("จะ", "verb", sense("will"), forms=roman("jà")),
    th("ณ", "prep", sense("at"), forms=roman("ná")),
    # never said in the sentences: kept all the same, so the split finds it
    # whole rather than as กา (crow) + the rest
    th("กาแล็กซี", "noun", sense("galaxy"), forms=roman("gaa-lɛ́k-sii")),
    th("กา", "noun", sense("crow"), forms=roman("gaa")),
    # a letter's own entry, an affix, a texting spelling of one letter
    th("ก", "character", sense("the first letter of the Thai alphabet")),
    th("อ", "prefix", sense("un-")),
    th(
        "จ",
        "verb",
        {"glosses": ["alternative form of จะ"], "alt_of": [{"word": "จะ"}]},
        tags=["alt-of"],
    ),
]
COMMON_VOICE_TH = "".join(
    f"{line}\n"
    for line in (
        "หมากินดี",
        "หมาจะกิน",
        "หมาตัวนี้ดี",
        "ไทจะกิน ณ ไทย",
        "จกิน",  # a lone จ: no word, and no count for จะ
        "กาดี",
    )
)
"""Common Voice's Thai sentences, one a line."""
ZH = [
    json.dumps({"word": w, "pos": p, "lang_code": lc, "senses": s}, ensure_ascii=False)
    for w, p, lc, s in [
        ("рука", "noun", "ru", [{"glosses": ["手"]}]),
        ("casa", "noun", "es", [{"glosses": ["房子 [接 de]"]}]),
        ("decir", "verb", "es", [{"glosses": ["说"]}]),
        ("hacer", "unknown", "es", [{"glosses": ["做"]}]),  # no part of speech
        ("食べる", "verb", "ja", [{"glosses": ["吃饭"]}]),
        ("たべる", "soft-redirect", "ja", [{}]),
        ("する", "verb", "ja", [{"glosses": ["做"]}]),  # whose する?
    ]
]
JMDICT = {
    "version": "3.6.2",
    "dictDate": "2026-11-02",
    "words": [
        {
            "id": "1358280",
            "kanji": [{"common": True, "text": "食べる"}],
            "kana": [{"common": True, "text": "たべる"}],
            "sense": [{"misc": [], "gloss": [{"text": "to eat"}, {"text": "to have"}]}],
        },
        {
            "id": "1157170",
            "kanji": [{"common": False, "text": "為る"}],
            "kana": [{"common": True, "text": "する"}],
            "sense": [{"misc": ["uk"], "gloss": [{"text": "to do"}]}],
        },
        {
            "id": "1567440",  # usually written する too, but rare: cut
            "kanji": [{"common": False, "text": "掏る"}],
            "kana": [{"common": False, "text": "する"}],
            "sense": [{"misc": ["uk"], "gloss": [{"text": "to pickpocket"}]}],
        },
        {
            "id": "1581900",
            "kanji": [{"common": True, "text": "剃る"}],
            "kana": [
                {"common": True, "text": "そる"},
                {"common": False, "text": "する"},
            ],
            "sense": [{"misc": [], "gloss": [{"text": "to shave"}]}],
        },
        {
            "id": "9999999",
            "kanji": [],
            "kana": [{"common": False, "text": "ぬるぽ"}],
            "sense": [{"misc": [], "gloss": [{"text": "unranked"}]}],
        },
        {
            "id": "1508860",
            "kanji": [{"common": True, "text": "米軍"}],
            "kana": [{"common": True, "text": "べいぐん"}],
            "sense": [{"misc": [], "gloss": [{"text": "US armed forces"}]}],
        },
    ],
}


def in_(language: str) -> Callable[..., str]:
    """A kaikki line maker for `language` (the batch paired with English)."""

    def make(word: str, pos: str, *senses: dict[str, object], **extra: object) -> str:
        obj = {"word": word, "pos": pos, "lang_code": language, "senses": list(senses)}
        return json.dumps({**obj, **extra}, ensure_ascii=False)

    return make


de, it, ar, hi, tr = in_("de"), in_("it"), in_("ar"), in_("hi"), in_("tr")
ms, id_ = in_("ms"), in_("id")


def derived(gloss: str, base: str, tag: str) -> dict[str, object]:
    """A Turkish derived word's sense: "causative of araşmak: ..." """
    return {"glosses": [gloss], "form_of": [{"word": base}], "tags": ["form-of", tag]}


BATCH = {
    "de": [
        de("Mensch", "noun", sense("human"), forms=forms(("Menschen", "plural"))),
        # a rare lower-case word spelled the same: "one" (a pronoun)
        de("mensch", "pron", sense("one, they", tags=["informal", "rare", "slang"])),
        # a common one: "ich" is I; the noun "Ich" (the ego) takes no rank
        de("ich", "pron", sense("I")),
        de("Ich", "noun", sense("ego")),
        de("gehen", "verb", sense("to go")),
    ],
    "it": [
        it("della", "contraction", sense("contraction of di la; of the", "di la")),
        it("l'", "article", sense("the (before a vowel)")),
        it("uomo", "noun", sense("man")),
    ],
    "ar": [
        # A form-only object is rejected by the reader and must not donate its
        # canonical spelling to a later same-key entry.
        ar(
            "كتاب",
            "noun",
            {"glosses": ["plural of كاتب"], "form_of": [{"word": "كاتب"}]},
            forms=forms(("كَاتِب", "canonical")),
        ),
        ar(
            "كتاب",
            "noun",
            sense("book"),
            forms=forms(
                ("كِتَاب", "canonical"),
                ("kitāb", "romanization"),
                ("كُتُب", "plural"),
                ("الْكِتَابُ", "definite nominative"),
            ),
        ),
        ar(
            "كتاب",
            "noun",
            sense("school for learning the Quran"),
            forms=forms(("كُتَّاب", "canonical")),
        ),
        ar("كتاب", "noun", sense("written document")),
        ar("أرض", "noun", sense("earth"), forms=forms(("الْأَرْض", "definite"))),
        # the planet's name, spelled as "the earth"
        ar("الأرض", "name", sense("Earth (the planet)")),
        ar("وزير", "noun", sense("minister")),
        ar("مش", "verb", sense("to suck the marrow from (a bone)")),
    ],
    "hi": [
        hi(
            "जाना",
            "verb",
            sense("to go"),
            # as Wiktionary's table tags it: an aspect alone is a partner verb
            forms=forms(("jānā", "romanization"), ("गया", "masculine perfective")),
        ),
        hi("गया", "name", sense("Gaya (a city)")),
        hi("हिंदी", "name", sense("Hindi (language)")),
    ],
    "tr": [
        tr("araşmak", "verb", sense("to call each other")),
        tr(
            "araştırmak",
            "verb",
            derived("causative of araşmak: to research", "araşmak", "causative"),
            forms=forms(("araştırdı", "past")),
        ),
        # a derived word whose gloss says nothing of its own stays a form
        tr("aratmak", "verb", derived("causative of araşmak", "araşmak", "causative")),
        tr("İngiltere", "name", sense("England")),
        tr("ev", "noun", sense("house"), forms=forms(("evler", "plural"))),
    ],
    "ms": [
        ms("kereta", "noun", sense("car")),
        ms("rumah", "noun", sense("house")),
    ],
    "id": [
        id_("kereta", "noun", sense("carriage")),  # Malay's own is kept
        id_("penting", "adj", sense("important")),
        id_("TV", "noun", sense("initialism of tanda vital")),
        id_("jakarta", "name", sense("Jakarta")),
    ],
}
"""The first batch paired with English: lines for the rules each needs;
Portuguese, Indonesian and Polish read as French does."""
uk, fa, tl, ro = in_("uk"), in_("fa"), in_("tl"), in_("ro")
ZWNJ = "\u200c"
SECOND = {
    "uk": [
        uk(
            "який",
            "pron",
            sense("which, what"),
            forms=forms(("яки́й", "canonical"), ("яка́", "feminine nominative")),
        ),
        # ти's own card shows той ("that") after "you"; тобі's mustn't
        uk("ти", "pron", sense("you"), forms=forms(("тобі", "dative"))),
        uk("той", "det", sense("that"), forms=forms(("ти", "plural"))),
    ],
    "fa": [
        fa(
            "کتاب",
            "noun",
            sense("book"),
            forms=forms(
                ("kitāb", "romanization"),
                ("ketâb", "romanization"),
                ("کُتُب", "plural"),
            ),
        ),
        fa(
            "کردن",
            "verb",
            sense("to do"),
            forms=forms(("kardan", "romanization"), ("کُنَم", "aorist first-person")),
        ),
        fa("داستان", "noun", sense("story")),
        fa("و", "character", sense("The thirtieth letter of the Persian alphabet")),
        fa("و", "conj", sense("and")),
    ],
    "ro": [
        ro("îi", "pron", sense("to him", tags=["dative", "form-of"])),
        ro("îi", "verb", sense("is", "fi")),
        ro("fi", "verb", sense("to be")),
        # Romanian's "i" is on a page split by language
        ro("i/languages M to Z", "conj", sense("and", tags=["obsolete"])),
        ro("vedea", "verb", sense("to see"), forms=forms(("vezi", "imperative"))),
        ro("voi", "verb", sense("to want")),
        ro("voi", "pron", sense("you (plural)"), forms=forms(("vă", "accusative"))),
        ro("el", "pron", sense("he")),
        ro("ea", "pron", sense("she")),
        ro(
            "își",
            "pron",
            {
                "glosses": ["unstressed reflexive dative of el, ea: (to) himself"],
                "tags": ["dative", "form-of", "reflexive", "unstressed"],
                "form_of": [
                    {"word": "el", "extra": "(to) himself"},
                    {"word": "ea", "extra": "(to) himself"},
                ],
            },
        ),
        ro(
            "și-a",
            "contraction",
            {
                "glosses": ["contraction of își + a"],
                "tags": ["abbreviation", "alt-of", "contraction"],
                "alt_of": [{"word": "își", "extra": "+ a"}],
            },
        ),
    ],
    "tl": [
        tl("isa", "num", sense("one")),
        tl("Isang", "name", sense("a diminutive of the female given name Isabel")),
        tl("noon", "adv", sense("then")),
        tl("kung", "conj", sense("if")),
    ],
}
"""The second batch paired with English: lines for the
rules each needs; Dutch, Swedish, Czech, Romanian, Greek and Macedonian
read as French does."""
COMMONVOICE_FA = f"داستان{ZWNJ}های من\nداستان و کتاب\nمی{ZWNJ}کنم\n"
"""Persian sentences as Common Voice's: "داستان" is in no wordfreq list
here, only in them."""
JLPT = "Kanji,Reading,Level\n食べる,たべる,5\nする,する,5\n"
FREQ: dict[str, dict[int, list[str]]] = {
    "es": {
        150: ["no"],
        200: ["casa", "saber", "decir"],
        300: ["casar", "supe", "casas", "hacer", "i"],
        420: ["noroeste"],
    },
    "fr": {200: ["homme", "l'", "avoir"], 300: ["hommes", "ai", "aujourd'hui"]},
    "de": {150: ["ich"], 200: ["mensch", "gehen"], 300: ["menschen"]},
    "it": {150: ["della"], 200: ["l'", "uomo"]},
    "ar": {
        150: ["الأرض"],
        200: ["كتاب", "وزير", "مش", "عشان", "ده", "دا", "بدي", "هلا"],
        250: ["الكتاب", "كتب"],
    },
    "hi": {150: ["गया"], 200: ["जाना", "हिंदी"]},
    "tr": {200: ["araştırmak", "ev", "ingiltere"], 300: ["araşmak", "aratmak"]},
    "ms": {200: ["kereta", "rumah", "penting", "tv", "jakarta"]},
    **{language: {300: []} for language in ("pt", "id", "pl")},
    **{language: {300: []} for language in ("nl", "sv", "cs", "el", "mk", "ko")},
    "ro": {
        150: ["i", "îi", "voi", "el"],
        200: ["fi", "vedea", "vă", "ea", "își"],
        250: ["vezi"],
    },
    "uk": {150: ["яка", "ти"], 200: ["який", "тобі"], 300: ["той"]},
    "fa": {150: ["و"], 200: ["کتاب", "کردن"]},
    "fil": {150: ["isang"], 200: ["isa", "noon", "noong", "kung"]},
    "ja": {200: ["する"], 300: ["食べる"], 400: ["剃る"]},
    "zh": {300: ["银行"]},
    "ru": {
        110: ["в", "или"],
        250: ["земля", "земли"],
        150: ["я", "её"],
        200: ["рука", "руку", "руки", "говорить", "еще", "сказано"],
        300: ["сказать", "стоимость", "сша", "говорю", "ещё", "она", "the"],
        450: ["ить"],
    },
}

SUBTITLES_RU = "".join(f"{word} {n}\n" for word, n in (("сказать", 500), ("я", 400)))
"""Russian as said in films: OpenSubtitles' counts, as FrequencyWords
publishes them."""


CC_CANTO = """# CC-Canto
係 係 [xi4] {hai6} /(Cantonese) to be/to connect/
佢哋 渠哋 [qu2 di4] {keoi5 dei6} /(pronoun) they/
嘅 嘅 [kai3] {ge3} /possessive marker/
嘅 慨 [kai3] {koi3} /(final particle) surprise/
"""
CANTO_READINGS = """銀行 银行 [yin2 hang2] {ngan4 hong4}
行 行 [xing2] {hang4}
行 行 [xing2] {haang4}
"""
CEDICT_FOR_CANTO = """# CC-CEDICT
係 系 [xi4] /to connect/
銀行 银行 [yin2 hang2] /bank/
行 行 [xing2] /to walk/to go/
"""
RIME = "# Rime dictionary\n---\nname: x\n...\n\n"
HKCANCOR = "<sent_tag>\n\t佢哋/r/keoi5dei6/\n\t係/v/hai6/\n\t係/v/hai6/\n\t嘅/u/ge3/\n"
"""Cantonese as said: three words of HKCanCor's tagged sentences."""


def alt(gloss: str, target: str) -> dict[str, object]:
    return {"glosses": [gloss], "alt_of": [{"word": target}], "tags": ["alt-of"]}


ARABIC_DIALECTS_FIXTURE: dict[str, list[str]] = {
    "arz": [
        in_("arz")("كتاب", "noun", sense("book")),  # duplicates MSA: dropped
        in_("arz")(
            "عايز",
            "adj",
            sense("wanting"),
            forms=forms(("عَايِز", "canonical")),
        ),
        in_("arz")("مش", "particle", sense("not")),
        in_("arz")("عشان", "prep", sense("for, because of")),
        in_("arz")("ده", "det", sense("this, that")),
        in_("arz")("دا", "det", alt("alternative spelling of ده", "ده")),
    ],
    "ajp": [
        in_("ajp")("بدي", "verb", sense("I want")),
        in_("ajp")("هلا", "adv", sense("now, just")),
    ],
    "apc": [
        in_("apc")("بدي", "verb", sense("I want")),  # duplicates ajp Levantine
        in_("apc")("شو", "pron", sense("what?")),
    ],
    "afb": [
        in_("afb")("مب", "particle", sense("not")),
    ],
    "acw": [
        in_("acw")("هلا", "intj", sense("hi, hey")),
    ],
    "ary": [
        in_("ary")("مش", "noun", sense("cat")),
        in_("ary")(
            "ديال",
            "prep",
            alt("alternative form of د (d, di, “of”)", "د"),
        ),
    ],
    "aeb": [
        in_("aeb")("موش", "particle", sense("not")),
        in_("aeb")("مش", "particle", alt("alternative of مُوش", "مُوش")),
    ],
}


def wordfreq_wheel(
    frequencies: dict[str, dict[int, list[str]]], language: str | None = None
) -> bytes:
    if language is not None:
        # Cantonese blends speech with written Chinese. Other packs use
        # wordfreq's code for the caption language.
        code = (
            "zh"
            if sources_module.WORDFREQ_ZH in packs.PACKS[language].sources
            else wordfreq_ranks.CODES.get(language, language)
        )
        frequencies = {code: frequencies[code]}
    data = BytesIO()
    with zipfile.ZipFile(data, "w") as wheel:
        for code, buckets in frequencies.items():
            packed = msgpack(
                [
                    {"format": "cB", "version": 1},
                    *(buckets.get(i, []) for i in range(500)),
                ]
            )
            wheel.writestr(
                wordfreq_ranks.DATA.format(size="large", language=code),
                gzip.compress(packed),
            )
    return data.getvalue()


def sources(folder: Path, language: str | None = None) -> dict[str, Path]:
    """Write only the upstream files the requested pack can read."""
    folder.mkdir()
    needed = {s.name for s in packs.PACKS[language].sources} if language else None
    paths: dict[str, Path] = {}

    def put(name: str, filename: str, data: bytes) -> None:
        if needed is None or name in needed:
            paths[name] = folder / filename
            paths[name].write_bytes(data)

    # Even packs without sample entries need a valid empty gzip source.
    entries: dict[str, list[str]] = {
        **{code: [] for code in ("pt", "pl", "nl", "sv", "cs", "el", "mk", "ko")},
        "es": SPANISH,
        "fr": FRENCH,
        "ru": RUSSIAN,
        "vi": VIETNAMESE,
        "th": THAI,
        **BATCH,
        **SECOND,
        **ARABIC_DIALECTS_FIXTURE,
    }
    empty: Path | None = None
    for code, lines in entries.items():
        name = f"kaikki-{code}"
        if needed is not None and name not in needed:
            continue
        if lines:
            put(name, f"{code}.jsonl.gz", gzip.compress("\n".join(lines).encode()))
        else:
            if empty is None:
                empty = folder / "empty.jsonl.gz"
                empty.write_bytes(gzip.compress(b""))
            paths[name] = empty
    put("commonvoice-fa", "commonvoice-fa.txt", COMMONVOICE_FA.encode())
    put("kaikki-zh", "zh.jsonl", "\n".join(ZH).encode())
    put("jlpt", "jlpt.csv", JLPT.encode())
    put("frequencywords-ru", "ru_50k.txt", SUBTITLES_RU.encode())
    put("opensubtitles-vi", "vi.txt.gz", gzip.compress(SUBTITLES_VI.encode()))
    put("commonvoice-th", "th.txt", COMMON_VOICE_TH.encode())
    put("cedict", "cedict.txt", CEDICT_FOR_CANTO.encode())
    put("rime-words", "words.dict.yaml", (RIME + "行路\thaang4 lou6\n").encode())
    put(
        "rime-chars",
        "chars.dict.yaml",
        (RIME + "行\thaang4\n行\thang4\t5%\n嘅\tge3\n嘅\tkoi3\t3%\n").encode(),
    )
    for name, filename, member, content in (
        (
            "jmdict",
            "jmdict.json.zip",
            "jmdict-eng-3.6.2.json",
            json.dumps(JMDICT, ensure_ascii=False),
        ),
        ("cc-canto", "cccanto.zip", "cc-canto.txt", CC_CANTO),
        ("canto-readings", "readings.zip", "canto-readings.txt", CANTO_READINGS),
        ("hkcancor", "hkcancor.zip", "utf8/FC-001_v", HKCANCOR),
    ):
        if needed is None or name in needed:
            paths[name] = folder / filename
            with zipfile.ZipFile(paths[name], "w") as archive:
                archive.writestr(member, content)
    if needed is None or "wordfreq" in needed:
        put("wordfreq", "wordfreq.whl", wordfreq_wheel(FREQ, language))
    return paths


@pytest.mark.parametrize(
    ("language", "code", "word"), [("tl", "fil", "isang"), ("yue", "zh", "银行")]
)
def test_single_pack_uses_its_wordfreq_list(
    language: str, code: str, word: str
) -> None:
    with zipfile.ZipFile(BytesIO(wordfreq_wheel(FREQ, language))) as wheel:
        [member] = wheel.namelist()
        assert member == wordfreq_ranks.DATA.format(size="large", language=code)
        buckets = wordfreq_ranks._Reader(gzip.decompress(wheel.read(member))).value()
    assert isinstance(buckets, list)
    assert any(word in bucket for bucket in buckets[1:])


def declared_sources(pack: packs.Pack, upstream: Mapping[str, Path]) -> dict[str, Path]:
    # The small fixtures omit optional treebanks. Never expose a different
    # language's inputs just because the same run builds both dictionaries.
    return {s.name: upstream[s.name] for s in pack.sources if s.name in upstream}


@dataclass(frozen=True)
class PackBuilds:
    output: Path
    upstream: Mapping[str, Path]
    rank_checks: tuple[tuple[str, bool], ...]
    digest: str


@contextmanager
def pack_outputs(folder: Path) -> Iterator[Path]:
    """Keep each edition in SQLite through the coverage probes and metadata commit."""
    from tests.sqlite_files import MemoryDatabase

    from polyglotic_desktop.adapters import sqlite_dictionary
    from polyglotic_desktop.adapters.read_connections import ReadConnections

    pending: dict[str, tuple[MemoryDatabase, sqlite3.Connection]] = {}
    write_dictionary = packs.write_dictionary
    add_info = packs.add_info

    class Output(Path):
        # SqliteDictionary checks existence before opening a read-only URI.
        def is_file(self) -> bool:
            return self.as_uri() in pending or super().is_file()

    def write(path: Path, *args: Any, **kwargs: Any) -> None:
        database = MemoryDatabase()
        keeper = stack.enter_context(closing(database.connect()))
        pending[path.as_uri()] = database, keeper
        with patch.object(sqlite_dictionary, "sqlite3", database.sqlite_for(path)):
            write_dictionary(path, *args, **kwargs)

    def reader(uri: str, *, mmap_bytes: int) -> ReadConnections:
        # Preserve the reader's mode=ro and immutable options. Later probes
        # open the actual file once add_info has finished the edition.
        name, _, options = uri.partition("?")
        if name in pending:
            database, _keeper = pending[name]
            uri = f"{database._uri}&{options}"
        return ReadConnections(uri, mmap_bytes=mmap_bytes)

    def finish(path: Path, values: Mapping[str, str]) -> None:
        database, keeper = pending.pop(path.as_uri())
        with patch.object(sqlite_dictionary, "sqlite3", database.sqlite_for(path)):
            add_info(path, values)
        # A separate connection must see the committed probe results in both editions.
        assert values.items() <= set(keeper.execute("SELECT key, value FROM info"))
        path.write_bytes(keeper.serialize())

    with (
        ExitStack() as stack,
        patch.object(packs, "write_dictionary", write),
        patch.object(packs, "add_info", finish),
        patch.object(sqlite_dictionary, "ReadConnections", reader),
    ):
        yield Output(folder.resolve())
        assert not pending, "missing coverage metadata"


@pytest.fixture(scope="session")
@cache
def builds(test_profile: Path) -> PackBuilds:
    # The packs workflow imports our source helpers without needing publication code.
    from tests.packs_storage import tree_hash

    # Pytest registers re-exported fixtures separately. Cache only the closed
    # files and immutable results so UI discovery and tool checks share one build.
    root = test_profile / "basic-packs"
    root.mkdir()  # a second setup in this run must fail
    paths = sources(root / "upstream")
    out = root / "out"
    out.mkdir()
    checks = []
    build = packs.build

    # Count actual builds independently of the loop, including accidental repeats.
    def counted(
        pack: packs.Pack, inputs: Mapping[str, Path], output: Path
    ) -> dict[str, object]:
        # The independent byte-for-byte rebuild keeps ordinary disk connections.
        with pack_outputs(output) as destination:
            stats = build(pack, inputs, destination)
        checks.append((pack.name, bool(stats["ranks pass the junk check"])))
        return stats

    with MonkeyPatch.context() as patch:
        patch.setattr(packs, "REGISTRY", root)
        patch.setattr(packs, "build", counted)
        for pack in packs.PACKS.values():
            packs.build(pack, declared_sources(pack, paths), out)
    return PackBuilds(out, MappingProxyType(paths), tuple(checks), tree_hash(root))


@pytest.fixture(scope="module")
def built(builds: PackBuilds) -> Path:
    return builds.output


@pytest.fixture
def rebuild_sources(
    builds: PackBuilds, tmp_path: Path, monkeypatch: MonkeyPatch
) -> Callable[[packs.Pack], dict[str, Path]]:
    """Each rebuild can change its own registry and replace individual sources."""
    monkeypatch.setattr(packs, "REGISTRY", tmp_path)

    def inputs(pack: packs.Pack) -> dict[str, Path]:
        original = builds.output.parent / f"{pack.name}.tsv"
        if original.exists():
            shutil.copyfile(original, tmp_path / original.name)
        return declared_sources(pack, builds.upstream)

    return inputs


def test_kaikki_lines_become_entries_and_form_relations() -> None:
    found = kaikki.read_language(kaikki.lines_of(SPANISH, "es"))
    assert [e.key for e in found.entries] == [
        "casa|noun|1",
        "casar|verb|",
        "saber|verb|",
        "saber|noun|",
        "decir|verb|",
        "hacer|verb|",
        "rarísimo|adj|",
        "no|adv|",
        "noroeste|noun|",
    ]
    assert found.forms["casas"] == {"casa", "casar"}
    assert found.forms["dímelo"] == {"decir"}  # "combined with ..." dropped
    assert found.forms["sé"] == {"saber"}  # its page, and saber's table
    assert "me sé" not in found.forms and "es-conj" not in found.forms
    assert found.entries[2].reading == "/saˈbeɾ/"


def test_the_spanish_pack_finds_lemmas_and_its_own_entries(built: Path) -> None:
    file = SqliteDictionary(built / "wiktes.sqlite")
    spanish = EnglishDictionary(file)  # the same lookup: lemma, then own
    assert file.info["tier"] == "basic" and file.info["language"] == "es"

    def first(word: str) -> str:
        return spanish.lookup(word)[0].meanings[0]

    assert first("casa") == "(noun) house"  # its own entry, not casar's
    assert first("casas") == "(noun) house"  # casa is commoner than casar
    assert first("supe") == "(verb) to know"  # the verb, as the source orders it
    assert first("dímelo") == "(verb) to say"
    assert first("sé") == "(verb) to know"
    assert spanish.lookup("rarísimo") == []  # no frequency rank: cut
    assert spanish.lookup("a la vez") == []
    assert spanish.lookup("i") == []  # a letter is no word of a caption
    assert all(e.entry_id.startswith("wiktes:") for e in spanish.lookup("hacer"))
    assert spanish.lookup("hacer")[0].meanings == ("(verb) to do", "(verb) to make")


def test_the_chinese_file_has_chinese_where_the_chinese_edition_has_it(
    built: Path,
) -> None:
    english = EnglishDictionary(SqliteDictionary(built / "wiktes.sqlite"))
    chinese = EnglishDictionary(SqliteDictionary(built / "wiktes-zh.sqlite"))
    assert chinese.lookup("casa")[0].meanings == ("房子",)  # its note trimmed
    # no part of speech in the Chinese edition: its meanings go on the
    # word's first entry
    assert chinese.lookup("hacer")[0].meanings == ("做",)
    assert chinese.lookup("supe")[0].meanings == ("(verb) to know",)  # English
    assert [e.entry_id for e in chinese.lookup("casa")] == [
        e.entry_id for e in english.lookup("casa")
    ]


def test_the_japanese_pack_has_readings_levels_and_kana_forms(built: Path) -> None:
    file = SqliteDictionary(built / "jmdict.sqlite")
    assert file.metadata(japanese_grammar.INFO_KEY) == japanese_grammar.PACK_VALUE
    eat = file.records("食べる")
    assert [(r.headword, r.reading, r.meanings) for r in eat] == [
        ("食べる", "たべる", ("to eat; to have",))
    ]
    assert eat[0].levels == (("jlpt", 1),)  # N5
    assert file.records("たべる") == eat
    do = file.records("する")
    assert [r.headword for r in do] == ["する", "剃る"]  # usually kana, commonest
    assert do[0].levels == (("jlpt", 1),) and do[1].levels == ()
    assert file.records("ぬるぽ") == []  # no rank, no level: cut
    # wordfreq can't rank 米軍 (its tokenizer splits it), but JMdict marks
    # it common
    assert [r.meanings for r in file.records("米軍")] == [("US armed forces",)]
    zh = SqliteDictionary(built / "jmdict-zh.sqlite")
    assert zh.records("食べる")[0].meanings == ("吃饭",)
    tw = SqliteDictionary(built / "jmdict-zh.sqlite", traditional_glosses=True)
    try:
        assert tw.records("食べる")[0].meanings == ("吃飯",)
        assert tw.records("する")[1].meanings == ("to shave",)
    finally:
        tw.close()
    # the Chinese edition's する is 為る's - the only common entry usually
    # written so - not 掏る's (rare) or 剃る's, whose kana it is too
    assert [r.meanings for r in zh.records("する")] == [("做",), ("to shave",)]


def test_the_russian_pack_finds_forms_without_stress_marks(built: Path) -> None:
    file = SqliteDictionary(built / "wiktru.sqlite")
    russian = EnglishDictionary(file)  # the same lookup: lemma, then own
    assert file.info["tier"] == "basic" and file.info["language"] == "ru"

    def first(word: str) -> tuple[str, str, str]:
        entry = russian.lookup(word)[0]
        return entry.headword, entry.reading, entry.meanings[0]

    # the reading is the headword with its stress marked
    assert first("рука") == ("рука", "рука́", "(noun) hand")
    # inflections, from the table and from a "form of" page, unmarked
    assert first("руку") == first("руки") == first("рука")
    assert first("говорю")[0] == "говорить"
    # ё spelled е, as most text writes it; nothing to mark on ё
    assert first("еще") == first("ещё") == ("ещё", "", "(adv) still, yet")
    # a participle declined as an adjective counts for its verb
    assert first("говорящая")[0] == "говорить"
    assert first("сказано")[0] == "сказать"
    # derived words and aspect partners are words of their own, not forms
    assert file.lemma("ручной") is None and file.lemma("ручка") is None
    assert file.lemma("сказать") is None
    assert file.lemma("govorju") is None
    assert first("стоимость") == ("стоимость", "сто́имость", "(noun) cost, value, worth")
    assert first("США")[2].startswith("(name) initialism of")
    # я's table of every pronoun doesn't make её я's; её's own page does
    assert [e.headword for e in russian.lookup("её")] == ["она"]
    # a letter of the alphabet is no entry: я is "I"
    assert [e.meanings for e in russian.lookup("я")] == [("(pron) I",)]
    assert all(e.entry_id.startswith("wiktru:") for e in russian.lookup("рука"))
    assert float(file.info["running_words"]) > 0.9  # "the": another script
    # each inflected form keeps its own stress: it moves, and two forms
    # can be written alike
    assert file.form_reading("руку") == "ру́ку"
    assert file.form_reading("руки") == "ру́ки, руки́"
    assert file.form_reading("говорю") == "говорю́"
    assert file.form_reading("рука") == ""  # its entry says it
    assert file.form_reading("ручки") == ""  # wordfreq never met it
    zh = EnglishDictionary(SqliteDictionary(built / "wiktru-zh.sqlite"))
    assert zh.lookup("руку")[0].meanings == ("手",)


def test_affixes_and_names_written_like_words_take_no_words_rank(
    built: Path,
) -> None:
    """wordfreq has no hyphens and no capitals: "в-" had been given "в"'s
    frequency and "Или" (a river) "или"'s, so Russian's commonest entry was
    a prefix and its top 1,000 held 79 affixes. They
    have no rank now, so the cut leaves them out, and "Или" at the start of
    a sentence finds "or"."""
    file = SqliteDictionary(built / "wiktru.sqlite")
    assert file.records("в-") == [] and file.records("-ить") == []
    assert file.records("Или") == []
    assert file.records("Земля") == []  # nor from its forms ("Земли": земли)
    # an abbreviation in capitals doesn't make its word as common as "no"
    spanish = SqliteDictionary(built / "wiktes.sqlite")
    ranks_es = {r.headword: r.frequency_rank or 0 for r in every_record(spanish)}
    assert ranks_es["no"] == 1 and ranks_es["noroeste"] == max(ranks_es.values())
    assert [r.meanings for r in file.records("или")] == [("(conj) or",)]
    ranks = {r.headword: r.frequency_rank or 0 for r in every_record(file)}
    assert ranks["в"] < ranks["или"]


def test_a_word_with_a_digit_takes_no_rank() -> None:
    """wordfreq writes digits as 0s and a hyphenated number took its parts'
    frequencies: "311", "9-3" and "4x4" were in French's top 1,000."""
    freq = {"311": 1e-4, "9": 1e-3, "3": 1e-3, "4x4": 1e-5, "homme": 1e-3}
    assert [packs.frequency_of(w, freq) for w in ("311", "9-3", "4x4")] == [0, 0, 0]
    assert packs.frequency_of("homme", freq) == 1e-3


def test_a_word_with_a_digit_takes_no_rank_from_its_forms() -> None:
    """French's "4x4" has "quatre-quatre" as a form: it had taken that
    form's frequency and stayed in the top 1,000."""
    draft = packs.Draft(
        [packs.DraftEntry("4x4|noun|", "4x4", "", ("4WD",), ("4x4",))],
        {"4x4": ["4x4|noun|"]},
        {"quatre-quatre": {"4x4"}},
    )
    total = packs.frequencies(draft, {"quatre": 1e-3})
    assert total == {"4x4|noun|": 0.0}


def test_a_pack_whose_ranks_carry_junk_fails_its_build(
    builds: PackBuilds,
    rebuild_sources: Callable[[packs.Pack], dict[str, Path]],
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    russian = packs.PACKS["ru"]
    assert dict(builds.rank_checks)[russian.name]

    def with_english(found: Mapping[str, Path]) -> packs.Draft:
        draft = packs.read_russian(found)
        the = packs.DraftEntry("the|art", "the", "", ("(article) the",), ("the",))
        draft.entries.append(the)
        draft.forms["the"] = ["the|art"]
        return draft

    monkeypatch.setattr(rank_check, "LATIN_WORDS", 0)  # one is past the line
    stats = packs.build(
        replace(russian, read=with_english), rebuild_sources(russian), tmp_path
    )
    assert stats["ranks pass the junk check"] is False
    assert "Latin-alphabet words" in str(stats["rank problems"])


def test_a_rank_is_a_word_whose_entries_share_it(built: Path) -> None:
    file = SqliteDictionary(built / "wiktes.sqlite")
    verb, noun = file.records("saber")
    assert verb.frequency_rank == noun.frequency_rank
    ranks = sorted({r.frequency_rank or 0 for r in every_record(file)})
    assert ranks == list(range(1, len(ranks) + 1))  # one rank a word, no gaps
    assert list(file.words_ranked(len(ranks))) == ranks


def test_a_pack_says_what_its_ranks_are(built: Path) -> None:
    for name, lists in (
        ("wiktes", "wordfreq"),
        ("wiktru", "wordfreq+frequencywords-ru"),
        ("jmdict", "wordfreq"),
    ):
        file = SqliteDictionary(built / f"{name}.sqlite")
        ranked = sum(1 for r in every_record(file) if r.frequency_rank)
        assert file.info["ranks"] == RANKS
        assert file.info["frequency_source"] == lists
        assert int(file.info["ranked_entries"]) == ranked > 0


def test_russian_ranks_average_speech_and_wordfreqs_blend(built: Path) -> None:
    """Captions are speech: Russian's ranks average OpenSubtitles' counts
    with wordfreq's mostly written blend. In wordfreq
    alone говорить (with говорю) is commoner than сказать; in films
    сказать is said far more."""
    file = SqliteDictionary(built / "wiktru.sqlite")
    ranks = {r.headword: r.frequency_rank or 0 for r in every_record(file)}
    assert ranks["сказать"] < ranks["говорить"]
    credits = (built / "wiktru.CREDITS.md").read_text(encoding="utf-8")
    assert "FrequencyWords" in credits and "opensubtitles.org" in credits


def every_record(file: SqliteDictionary) -> list[EntryRecord]:
    """Each entry of `file` once."""
    found = {r.entry_id: r for w in file.headwords() for r in file.records(w)}
    return list(found.values())


def test_the_vietnamese_pack_has_words_of_several_syllables_ranked_by_use(
    built: Path,
) -> None:
    """Vietnamese writes each syllable apart: a word ("học sinh") is an
    entry, ranked by how often the subtitles say it, counted by the app's
    own word split."""
    file = SqliteDictionary(built / "wiktvi.sqlite")
    assert file.info["language"] == "vi"
    assert file.info["frequency_source"] == "opensubtitles-vi"
    assert [(r.meanings, r.reading) for r in file.records("học sinh")] == [
        (("(noun) pupil, student",), "[hawk͡p̚ sïŋ]")
    ]
    # another spelling is a written form of its word, so the split finds it
    assert [r.headword for r in file.records("bất kỳ")] == ["bất kì"]
    assert file.records("學生") == []  # Hán Nôm: not how captions write
    assert file.records("lâu lắm") == [] and file.records("sinh") == []  # never said
    ranks = {r.headword: r.frequency_rank for r in every_record(file)}
    # học sinh twice; bất kì once and once as bất kỳ; the rest once each
    assert ranks == {
        "học sinh": 1,
        "bất kì": 2,
        "học": 3,
        "sinh viên": 4,
        "Việt Nam": 5,
    }
    split = VietnameseSplit(file)
    dictionary = BasicDictionary(file, split, "vi")
    line = "Học sinh hỏi bất kỳ ai."
    assert [line[a:b] for a, b in dictionary.words(line)] == [
        "Học sinh",
        "hỏi",
        "bất kỳ",
        "ai",
    ]
    assert [w.entry.frequency_rank for w in dictionary.words_in(line, "vi")] == [1, 2]
    # English meanings only: other languages' are to come as files of their
    # own
    assert not (built / "wiktvi-zh.sqlite").exists()
    credits = (built / "wiktvi.CREDITS.md").read_text(encoding="utf-8")
    assert "Only word counts" in credits and "opensubtitles.org" in credits


def test_the_cantonese_pack_reads_its_words_in_jyutping(built: Path) -> None:
    """Cantonese: CC-Canto's words, then
    CC-CEDICT's with their Cantonese readings, in Traditional characters with
    Jyutping's tones raised, each word's everyday reading first; ranked by
    HKCanCor's words and wordfreq's written Chinese, averaged."""
    file = SqliteDictionary(built / "canto.sqlite")
    assert file.info["language"] == "yue"
    assert file.info["meanings_language"] == "en"
    assert file.info["frequency_source"] == "hkcancor+wordfreq-zh"
    assert [(r.reading, r.meanings[0]) for r in file.records("係")] == [
        ("hai⁶", "(Cantonese) to be")
    ]
    assert [r.reading for r in file.records("嘅")] == ["ge³", "koi³"]
    # the readings file reads 行 two ways: rime's everyday one, haang4
    assert [r.reading for r in file.records("行")] == ["haang⁴"]
    assert [r.headword for r in file.records("银行")] == ["銀行"]
    ranks = {
        r.headword: r.frequency_rank for r in every_record(file) if r.frequency_rank
    }
    # 係 twice, 佢哋 and 嘅 once in speech (a tie: the source's order); 銀行
    # only written (银行)
    assert ranks == {"係": 1, "佢哋": 2, "嘅": 3, "銀行": 4}
    assert "行" not in ranks  # met in neither: kept, unranked
    assert not (built / "canto-zh.sqlite").exists()


def test_the_thai_pack_has_its_words_ranked_by_common_voice(built: Path) -> None:
    """Thai: Wiktionary's words, found in a line without spaces by the
    app's own split and ranked by Common Voice's sentences, counted by it."""
    file = SqliteDictionary(built / "wiktth.sqlite")
    assert file.info["language"] == "th"
    assert file.info["frequency_source"] == "commonvoice-th"
    assert [(r.meanings, r.reading) for r in file.records("หมา")] == [
        (("(noun) dog",), "mǎa")
    ]
    # a classifier and an abstract noun are no forms of the word
    assert [r.meanings for r in file.records("ตัว")] == [("(noun) body",)]
    assert file.records("ความดี") == []
    # another spelling is a written form of its word
    assert [r.headword for r in file.records("ไท")] == ["ไทย"]
    # no letter's own entry, affix or one-letter spelling; ณ ("at") stays
    assert file.records("ก") == file.records("อ") == file.records("จ") == []
    assert [r.headword for r in file.records("ณ")] == ["ณ"]
    ranks = {
        r.headword: r.frequency_rank for r in every_record(file) if r.frequency_rank
    }
    # กิน 4 times, หมา and ดี 3; ไทย (once as ไท) and จะ twice - the lone จ
    # gave จะ nothing - in the source's order; ตัว, ณ and กา once
    assert ranks == {
        "กิน": 1,
        "หมา": 2,
        "ดี": 3,
        "ไทย": 4,
        "จะ": 5,
        "ตัว": 6,
        "ณ": 7,
        "กา": 8,
    }
    # a word never said is kept, unranked, and found whole
    assert [r.frequency_rank for r in file.records("กาแล็กซี")] == [None]
    dictionary = BasicDictionary(file, ThaiSplit(file), "th")
    line = "หมาจะกินดี"
    assert [line[a:b] for a, b in dictionary.words(line)] == ["หมา", "จะ", "กิน", "ดี"]
    assert [w.entry.frequency_rank for w in dictionary.words_in(line, "th")] == [
        2,
        5,
        1,
        3,
    ]
    assert dictionary.words("กาแล็กซีดี") == [(0, 8), (8, 10)]
    assert not (built / "wiktth-zh.sqlite").exists()
    credits = (built / "wiktth.CREDITS.md").read_text(encoding="utf-8")
    assert "Common Voice" in credits and "publicdomain/zero" in credits


def test_the_french_pack_finds_a_word_written_onto_an_elided_one(built: Path) -> None:
    """French writes "l'homme" as one run of letters: the split cuts it after
    the elided word, so each is found - and "aujourd'hui", one word, stays
    whole."""
    file = SqliteDictionary(built / "wiktfr.sqlite")
    assert file.info["language"] == "fr"
    dictionary = BasicDictionary(file, SpacedSplit("fr"), "fr")
    line = "L'homme, aujourd'hui j'ai vu les hommes."
    found = {
        line[w.start : w.end]: [
            e.headword for e in dictionary.lookup_split(line[w.start : w.end], w)
        ]
        for w in SpacedSplit("fr").words(line)
    }
    assert found["L'"] == ["l'"] and found["homme"] == ["homme"]
    assert found["aujourd'hui"] == ["aujourd'hui"]
    assert found["ai"] == ["avoir"] and found["hommes"] == ["homme"]
    assert [r.reading for r in file.records("homme")] == ["/ɔm/"]
    assert not (built / "wiktfr-zh.sqlite").exists()  # other meanings: riders


def test_credits_name_each_pack_source_and_its_licence(built: Path) -> None:
    text = (built / "jmdict.CREDITS.md").read_text(encoding="utf-8")
    assert "CC BY-SA 4.0" in text and "EDRDG" in text and "Jonathan Waller" in text
    assert "Chinese meanings riders contain machine-drafted glosses" in text
    assert "Tomoshi (Y1Z)" in text
    assert (
        "https://github.com/tomoshi-app/tomoshi-dict-data/releases/tag/v2026-11-16"
        in text
    )
    assert "They translate\n[JMdict]" in text
    assert text.count("creativecommons.org/licenses/by-sa/4.0/") >= 2
    spanish = (built / "wiktes.CREDITS.md").read_text(encoding="utf-8")
    assert "Wiktionary" in spanish and "wordfreq" in spanish


def test_a_pack_builds_byte_for_byte_the_same(
    built: Path,
    tmp_path: Path,
    rebuild_sources: Callable[[packs.Pack], dict[str, Path]],
) -> None:
    spanish = packs.PACKS["es"]
    packs.build(spanish, rebuild_sources(spanish), tmp_path)
    assert (tmp_path / "wiktes.sqlite").read_bytes() == (
        built / "wiktes.sqlite"
    ).read_bytes()


def test_an_entry_keeps_its_id_whatever_else_its_pack_keeps(
    built: Path,
    tmp_path: Path,
    rebuild_sources: Callable[[packs.Pack], dict[str, Path]],
) -> None:
    """The same entry keeps its ID when the full pack adds a rarer word."""
    wheel = tmp_path / "wordfreq.whl"
    wheel.write_bytes(wordfreq_wheel({"es": {**FREQ["es"], 400: ["rarísimo"]}}))
    spanish = packs.PACKS["es"]
    paths = rebuild_sources(spanish)
    paths["wordfreq"] = wheel
    packs.build(spanish, paths, tmp_path)
    basic = SqliteDictionary(built / "wiktes.sqlite")
    full = SqliteDictionary(tmp_path / "wiktes.sqlite")
    try:
        ids = {r.entry_id for w in basic.headwords() for r in basic.records(w)}
        assert full.records("rarísimo") and not basic.records("rarísimo")
        for word in basic.headwords():
            assert [r.entry_id for r in basic.records(word)] == [
                r.entry_id for r in full.records(word) if r.entry_id in ids
            ]
    finally:
        basic.close()
        full.close()


def test_pack_names_fit_the_servers_entry_id_pattern() -> None:
    for pack in packs.PACKS.values():
        assert pack.name.isascii() and pack.name.isalnum() and pack.name.islower()


def test_a_new_spaced_language_is_a_config_of_the_wiktionary_reader(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A language with no pack yet needs no module of its own:
    `wiktionary_pack` reads its Wiktionary as French's is read - English
    meanings, IPA, inflections from form-of senses and inflection tables,
    ranked by wordfreq."""
    monkeypatch.setattr(packs, "REGISTRY", tmp_path)
    upstream = {"wordfreq": tmp_path / "wordfreq.whl"}
    monkeypatch.setattr(coverage, "PROBE", tmp_path)
    (tmp_path / "lt.txt").write_text("De huizen, het huis.", encoding="utf-8")

    def lt(word: str, pos: str, *senses: dict[str, object], **extra: object) -> str:
        obj = {"word": word, "pos": pos, "lang_code": "lt", "senses": list(senses)}
        return json.dumps({**obj, **extra}, ensure_ascii=False)

    words = [
        lt(
            "huis",
            "noun",
            sense("house"),
            sounds=[{"ipa": "/ɦœys/"}],
            forms=forms(("huizen", "plural")),
        ),
        lt("huisje", "noun", sense("diminutive of huis", "huis")),
        lt("gaan", "verb", sense("to go"), forms=forms(("ging", "past"))),
    ]
    upstream["kaikki-lt"] = tmp_path / "lt.jsonl.gz"
    upstream["kaikki-lt"].write_bytes(gzip.compress("\n".join(words).encode()))
    with zipfile.ZipFile(upstream["wordfreq"], "w") as wheel:
        data = msgpack(
            [
                {"format": "cB", "version": 1},
                *([[]] * 200),
                ["huis", "gaan"],
                *([[]] * 99),
                ["huizen", "ging"],
            ]
        )
        wheel.writestr("wordfreq/data/large_lt.msgpack.gz", gzip.compress(data))
    stand_in = replace(sources_module.KAIKKI_FR, name="kaikki-lt")
    pack = packs.wiktionary_pack("lt", "Lithuanian", stand_in)
    packs.build(pack, upstream, tmp_path)
    file = SqliteDictionary(tmp_path / "wiktlt.sqlite")
    dictionary = BasicDictionary(file, SpacedSplit("lt"), "lt")
    assert [e.headword for e in dictionary.lookup("huizen")] == ["huis"]
    assert [e.headword for e in dictionary.lookup("huisje")] == ["huis"]
    assert [e.headword for e in dictionary.lookup("ging")] == ["gaan"]
    assert [r.reading for r in file.records("huis")] == ["/ɦœys/"]
    assert file.info["language"] == "lt" and file.info["meanings_language"] == "en"
    assert pack.about.startswith("Wiktionary's Lithuanian words with their English")
    assert not (tmp_path / "wiktlt-zh.sqlite").exists()  # English first
    file.close()


def test_a_spelling_rule_writes_inflected_forms_as_captions_write_them() -> None:
    """A language whose inflection tables mark what captions leave out
    (Arabic's vowels) rewrites each form; a form that becomes its lemma
    once rewritten is no inflection of it."""
    words = kaikki.read_language(
        kaikki.lines_of(
            [
                json.dumps(
                    {
                        "word": "kat",
                        "pos": "noun",
                        "lang_code": "xx",
                        "senses": [sense("cat")],
                        "forms": forms(
                            ("kát", "canonical"),
                            ("kàt", "singular"),
                            ("kàts", "plural"),
                        ),
                    },
                ),
            ],
            "xx",
        )
    )
    plain = packs.rewritten(
        words, lambda form: form.replace("\u0300", "").replace("à", "a")
    )
    assert dict(plain.forms) == {"kats": {"kat"}}


def headwords(dictionary: BasicDictionary, line: str) -> dict[str, list[str]]:
    """Each word of `line` as the split cuts it -> what a lookup finds."""
    split = dictionary._split
    return {
        line[w.start : w.end]: [
            e.headword for e in dictionary.lookup_split(line[w.start : w.end], w)
        ]
        for w in split.words(line)
    }


def test_german_nouns_keep_their_rank_beside_a_lower_case_twin(built: Path) -> None:
    """German writes nouns with a capital: "Mensch" isn't a name spelled
    like the pronoun "mensch", so it and its forms take the word's
    frequency (it had none: Menschen was the probe's commonest miss)."""
    file = SqliteDictionary(built / "wiktde.sqlite")
    german = BasicDictionary(file, SpacedSplit("de"), "de")
    assert [e.headword for e in german.lookup("Menschen")] == ["Mensch"]
    rank = {
        r.headword: r.frequency_rank
        for w in ("Mensch", "gehen")
        for r in file.records(w)
    }
    mensch, gehen = rank["Mensch"], rank["gehen"]
    assert mensch is not None and gehen is not None and mensch < gehen
    assert [r.headword for r in file.records("Ich")] == []  # not kept: no rank
    assert [e.meanings for e in german.lookup("Ich")] == [("(pron) I",)]


def test_italian_cuts_elided_words_and_keeps_its_contractions(built: Path) -> None:
    """ "l'uomo" is two words, as French's "l'homme"; "della" (di + la) is
    a contraction with a meaning of its own, not a form of the phrase
    "di la", which no caption looks up whole."""
    italian = BasicDictionary(
        SqliteDictionary(built / "wiktit.sqlite"), SpacedSplit("it"), "it"
    )
    found = headwords(italian, "L'uomo della casa")
    assert found["L'"] == ["l'"] and found["uomo"] == ["uomo"]
    assert found["della"] == ["della"]
    assert italian.lookup("della")[0].meanings == (
        "(contraction) contraction of di la; of the",
    )


def test_arabic_is_found_without_vowel_marks_or_the_small_words_on_it(
    built: Path,
) -> None:
    """Captions write no vowel marks and put "and", "the", "with" onto the
    next word: the table's forms lose their marks, the split guesses the
    word without its small words - only where the pack hasn't got it whole
    (وزير is minister, not و + زير). The planet's name, spelled as "the
    earth", gives its frequency to earth."""
    file = SqliteDictionary(built / "wiktar.sqlite")
    arabic = BasicDictionary(file, SpacedSplit("ar"), "ar")
    found = headwords(arabic, "الكتاب والكتب بكتابه وزير الأرض")
    books = ["كتاب", "كتاب", "كتاب"]
    assert found == {
        "الكتاب": books,
        "والكتب": books,
        "بكتابه": books,
        "وزير": ["وزير"],
        "الأرض": ["أرض"],
    }
    book_records = file.records("كتاب")
    assert [r.traditional for r in book_records] == ["كِتَاب", "كُتَّاب", ""]
    assert [r.reading for r in book_records] == ["kitāb", "", ""]
    assert not file.records("الأرض")  # the name: no rank, so not kept


def test_arabic_dialects_merge_with_msa_first_and_attribution(built: Path) -> None:
    """Seven Kaikki Arabic dialect sections merge into wiktar with dialect tags:
    dialect-only words are found, MSA senses stay first, duplicate Levantine or
    MSA senses are omitted, and CC BY-SA 4.0 attribution is present."""
    from tools.dictionaries import arabic_dialects

    file = SqliteDictionary(built / "wiktar.sqlite")
    try:
        arabic = BasicDictionary(file, SpacedSplit("ar", simplemma=False), "ar")
        # MSA comes first when both MSA and dialects define the word
        mish = arabic.lookup("مش")
        assert len(mish) >= 3
        assert mish[0].senses[0].dialect == ""
        assert "marrow" in mish[0].senses[0].gloss
        assert [(s.dialect, s.gloss) for e in mish[1:] for s in e.senses] == [
            ("arz", "not"),
            ("ary", "cat"),
        ]
        # Exact MSA duplicate ("كتاب" = book in arz) is not duplicated
        assert len(arabic.lookup("كتاب")) == 3
        assert arabic.lookup("كتاب")[0].senses[0].dialect == ""
        # Dialect-only words are found and labelled (including unranked Gulf/Maghrebi)
        assert arabic.lookup("عشان")[0].senses[0].dialect == "arz"
        wanting = arabic.lookup("عايز")[0]
        assert wanting.traditional == "عَايِز"
        assert wanting.senses[0].dialect == "arz"
        assert arabic.lookup("دا")[0].headword == "ده"
        assert arabic.lookup("دا")[0].senses[0].dialect == "arz"
        # ajp + apc deduplicate identical Levantine gloss
        biddi = arabic.lookup("بدي")
        assert len(biddi) == 1
        assert biddi[0].senses[0].dialect == "ajp"
        assert biddi[0].senses[0].gloss == "I want"
        # Multiple dialects on one dialect-only word keep their own tags
        hala = arabic.lookup("هلا")
        assert [s.dialect for e in hala for s in e.senses] == ["ajp", "acw"]
        assert arabic.lookup("مب")[0].senses[0].dialect == "afb"
        assert arabic.lookup("ديال")[0].senses[0].dialect == "ary"
        assert arabic.lookup("شو")[0].senses[0].dialect == "apc"
        # Attribution in pack metadata, CREDITS.md and THIRD_PARTY_NOTICES.md
        assert file.info["licence"] == "CC BY-SA 4.0"
        for code in packs.ARABIC_DIALECTS:
            assert f"kaikki-{code}" in file.info["sources"]
        credits = (built / "wiktar.CREDITS.md").read_text(encoding="utf-8")
        assert "CC BY-SA 4.0" in credits and "Egyptian Arabic" in credits
        notices = (packs.REPO / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        assert "CC BY-SA 4.0" in notices and "kaikki.org" in notices
        assert "Egyptian" in notices and "Tunisian" in notices
        # Coverage helper runs cleanly on the built pack
        measured, samples = arabic_dialects.measure_pack(
            built / "wiktar.sqlite", {"egy": ["مش عشان دا"], "lev": ["بدي هلا"]}
        )
        assert measured["egy"].pct == 100.0 and measured["lev"].pct == 100.0
        assert all(samples[w] for w in arabic_dialects.SAMPLE_WORDS)
    finally:
        file.close()


def test_hindi_words_keep_their_vowel_signs_and_a_name_gives_way(
    built: Path,
) -> None:
    """ "गया" is "went" (जाना's form) far more than the city Gaya: the form's
    frequency is the verb's. A whole Hindi word is one word to the split."""
    file = SqliteDictionary(built / "wikthi.sqlite")
    hindi = BasicDictionary(file, SpacedSplit("hi"), "hi")
    assert headwords(hindi, "वह गया।")["गया"] == ["जाना"]
    assert [r.reading for r in file.records("जाना")] == ["jānā"]
    assert hindi.words("हिंदी बोलता") == [(0, 5), (6, 11)]


def test_turkish_words_are_found_under_their_suffixes(
    built: Path, monkeypatch: MonkeyPatch
) -> None:
    """A causative Wiktionary glosses is a word of its own: araştırmalar
    had been shown as araşmak, "to call each other".
    Its suffixes are guessed off, without simplemma as installed; İngiltere
    has its frequency (Python's lower case of İ had none) and is kept."""
    monkeypatch.setattr(spaced_split, "_lemmatizer", lambda: None)
    file = SqliteDictionary(built / "wikttr.sqlite")
    turkish = BasicDictionary(file, SpacedSplit("tr"), "tr")
    found = headwords(turkish, "Araştırmalar evlerimizde İngiltere'de araştırıldı")
    assert found == {
        "Araştırmalar": ["araştırmak"],
        "evlerimizde": ["ev"],
        "İngiltere'de": ["İngiltere"],
        "araştırıldı": ["araştırmak"],
    }
    assert turkish.lookup("araştırmak")[0].meanings == (
        "(verb) causative of araşmak: to research",
    )
    assert turkish.lookup("aratmak")[0].headword == "araşmak"


def test_a_derived_word_whose_gloss_says_what_it_means_is_a_word_of_its_own() -> None:
    lines = BATCH["tr"][:3]
    plain = kaikki.read_language(kaikki.lines_of(lines, "tr"))
    assert plain.forms["araştırmak"] == {"araşmak"}
    assert "araştırmak" not in {e.word for e in plain.entries}
    found = kaikki.read_language(
        kaikki.lines_of(lines, "tr"), derived=kaikki.DERIVATIONS
    )
    assert "araştırmak" not in found.forms
    assert "araştırmak" in {e.word for e in found.entries}
    assert found.forms["aratmak"] == {"araşmak"}  # says nothing of its own


def test_malay_takes_the_words_it_shares_with_indonesian_marked_so(
    built: Path,
) -> None:
    """Malay's Wiktionary hasn't got "penting" (important): Indonesian's
    entry is taken, its meanings marked as Indonesian's. Malay's own
    entry wins ("kereta" is a car, not Indonesian's carriage); no name or
    capitalised initialism is taken."""
    malay = BasicDictionary(
        SqliteDictionary(built / "wiktms.sqlite"), SpacedSplit("ms"), "ms"
    )
    assert malay.lookup("penting")[0].meanings == ("(adj) important" + packs.SHARED,)
    assert [e.meanings for e in malay.lookup("kereta")] == [("(noun) car",)]
    assert malay.lookup("TV") == [] and malay.lookup("jakarta") == []


def test_a_word_with_a_dotted_capital_i_has_its_frequency() -> None:
    """Python's lower case of İ is i with a combining dot, which no list
    writes: İngiltere had no frequency and was cut."""
    assert packs.frequency_of("İngiltere", {"ingiltere": 3e-5}) == 3e-5


def test_ukrainian_forms_are_found_without_their_stress_marks(built: Path) -> None:
    """Ukrainian's tables mark the stress (яка́), captions don't: 54.8 % of
    the probe's words were found in the installed app without this. Its reading is the
    headword with the stress."""
    file = SqliteDictionary(built / "wiktuk.sqlite")
    ukrainian = BasicDictionary(file, SpacedSplit("uk"), "uk")
    assert [e.headword for e in ukrainian.lookup("яка")] == ["який"]
    assert [r.reading for r in file.records("який")] == ["яки́й"]


def test_persian_words_are_whole_at_their_joiner_and_ranked_with_common_voice(
    built: Path,
) -> None:
    """Persian writes plurals and the present's prefix on with a zero-width
    non-joiner: the word is whole, its parts guessed off (داستان‌های:
    داستان; می‌کنم: کنم, کردن's). Forms lose their vowel marks; the reading
    is Iran's (ketâb, not kitāb). Ranks are wordfreq's and Common Voice's
    words counted: داستان, only in the sentences, is ranked."""
    file = SqliteDictionary(built / "wiktfa.sqlite")
    persian = BasicDictionary(file, SpacedSplit("fa"), "fa")
    found = headwords(persian, f"داستان{ZWNJ}های کتابهای میکنم كتاب و")
    assert found == {
        f"داستان{ZWNJ}های": ["داستان"],
        "کتابهای": ["کتاب"],
        "میکنم": ["کردن"],
        "كتاب": ["کتاب"],  # Arabic's kaf, as some text writes it
        "و": ["و"],
    }
    assert persian.lookup("و")[0].meanings == ("(conj) and",)
    assert [r.reading for r in file.records("کتاب")] == ["ketâb"]
    assert [r.frequency_rank is not None for r in file.records("داستان")] == [True]
    assert file.info["frequency_source"] == "wordfreq+commonvoice-fa"


def test_filipinos_linker_makes_a_form_of_its_word(built: Path) -> None:
    """ "isang" is isa with the linker -ng, "noong" noon with -g: forms of
    their word, so isa takes isang's frequency and the name Isang, spelled
    the same, gives way (it had been the pack's 8th word). A word that is its own
    ("kung") is left alone."""
    file = SqliteDictionary(built / "wikttl.sqlite")
    filipino = BasicDictionary(file, SpacedSplit("tl"), "tl")
    assert [e.headword for e in filipino.lookup("Isang")] == ["isa"]
    assert [e.headword for e in filipino.lookup("noong")] == ["noon"]
    assert [e.headword for e in filipino.lookup("kung")] == ["kung"]
    assert not file.records("Isang")  # no rank of its own: not kept
    isa, noon = file.records("isa")[0], file.records("noon")[0]
    assert isa.frequency_rank is not None and noon.frequency_rank is not None
    assert isa.frequency_rank < noon.frequency_rank


def test_a_letter_of_the_alphabet_is_no_entry_of_its_word(tmp_path: Path) -> None:
    """Wiktionary lists a language's letters under the words they spell:
    Polish's "w" (in) had "the twenty-sixth letter" as its first meaning,
    at the word's rank. A one-letter word keeps its own entries."""
    pl = in_("pl")
    source = tmp_path / "pl.jsonl.gz"
    lines = [
        pl("w", "character", sense("The twenty-sixth letter of the Polish alphabet")),
        pl("w", "noun", sense("The name of the Latin-script letter W/w.")),
        pl("w", "prep", sense("in")),
        pl("o", "prep", sense("about")),
    ]
    source.write_bytes(gzip.compress("\n".join(lines).encode("utf-8")))
    draft = packs.read_wiktionary("pl", {"kaikki-pl": source})
    assert [(e.headword, e.meanings) for e in draft.entries] == [
        ("w", ("(prep) in",)),
        ("o", ("(prep) about",)),
    ]


def test_a_form_of_several_words_is_shared_by_how_common_each_is() -> None:
    """Italian's "sono" is essere's and also suonare's (via sonare): it had
    made suonare a top-25 word. Where the reader splits shared forms, each
    lemma takes the share its own frequency gives it."""
    draft = packs.Draft(
        [
            packs.DraftEntry("essere|verb|", "essere", "", ("to be",), ("essere",)),
            packs.DraftEntry(
                "suonare|verb|", "suonare", "", ("to play",), ("suonare",)
            ),
        ],
        {"essere": ["essere|verb|"], "suonare": ["suonare|verb|"]},
        {"sono": {"essere", "suonare"}},
        split_shared_forms=True,
    )
    freq = {"essere": 9e-4, "suonare": 1e-4, "sono": 6e-3}
    total = packs.frequencies(draft, freq)
    assert total["essere|verb|"] == pytest.approx(9e-4 + 6e-3 * 0.9)
    assert total["suonare|verb|"] == pytest.approx(1e-4 + 6e-3 * 0.1)
    draft.split_shared_forms = False  # the older readers: the whole to each
    assert packs.frequencies(draft, freq)["suonare|verb|"] == pytest.approx(6.1e-3)


def test_a_word_is_found_in_a_list_that_folds_its_case() -> None:
    """wordfreq folds ß to ss: "Straße" had no frequency, so German's pack
    left it out."""
    wordfreq = {"strasse": 2e-4, "gross": 1e-4}
    assert packs.frequency_of("Straße", wordfreq) == 2e-4
    assert packs.frequency_of("groß-straße", wordfreq) == pytest.approx(
        1 / (1 / 1e-4 + 1 / 2e-4) / packs.JOINED
    )


def test_a_form_of_target_with_an_aspect_a_gender_or_two_lemmas_is_no_phrase() -> None:
    """kaikki writes after a form-of target's word its aspect ("стать pf"),
    a gender ("uovo m") or a second lemma ("fondare and fondere"; "avere
    and"): the form is still an inflection, not a word of its own whose
    meaning is "plural past indicative of стать pf" - Russian's "стали" had
    been its 683rd word, Italian's "ha" and "ho" entries. A real phrase ("di la")
    stays a meaning."""

    def read(word: str, target: str) -> kaikki.Language:
        obj = {
            "word": word,
            "pos": "verb",
            "lang_code": "xx",
            "senses": [sense(f"some form of {target}", target)],
        }
        return kaikki.read_language(kaikki.lines_of([json.dumps(obj)], "xx"))

    for word, target, lemmas in [
        ("стали", "стать pf", {"стать"}),
        ("боюсь", "бояться impf", {"бояться"}),
        ("uova", "uovo m", {"uovo"}),
        ("gran", "grande m or f by sense", {"grande"}),
        ("fonderò", "fondare and fondere", {"fondare", "fondere"}),
        ("ha", "avere and", {"avere"}),
    ]:
        found = read(word, target)
        assert found.entries == [] and found.forms[word] == lemmas, word
    lo = kaikki.read_language(  # a small word's two lemmas are its meaning
        kaikki.lines_of(
            [
                json.dumps(
                    {
                        "word": "lo",
                        "pos": "pron",
                        "lang_code": "xx",
                        "senses": [sense("accusative of él and usted", "él and usted")],
                    }
                )
            ],
            "xx",
        )
    )
    assert [e.meanings for e in lo.entries] == [("accusative of él and usted",)]
    della = read("della", "di la")
    assert [e.meanings for e in della.entries] == [("some form of di la",)]
    assert "della" not in della.forms


def test_a_name_like_a_lower_case_word_keeps_its_own_forms_frequency() -> None:
    """Polska (Poland) is "polska", polski's feminine, in lower case: it
    takes none of that, but its own "Polsce" ("in Poland", Polish's 167th
    word) is no lower-case word's, and counts. It had been cut from the
    pack."""
    draft = packs.Draft(
        [
            packs.DraftEntry(
                "Polska|name|", "Polska", "", ("(name) Poland",), ("Polska",)
            ),
            packs.DraftEntry(
                "polski|adj|", "polski", "", ("(adj) Polish",), ("polski",)
            ),
        ],
        {"Polska": ["Polska|name|"], "polski": ["polski|adj|"]},
        {"Polsce": {"Polska"}, "Polski": {"Polska"}, "polska": {"polski"}},
    )
    freq = {"polska": 5e-4, "polsce": 2e-4, "polski": 4e-4}
    total = packs.frequencies(draft, freq)
    assert total["Polska|name|"] == pytest.approx(2e-4)  # Polsce's alone
    assert total["polski|adj|"] == pytest.approx(9e-4)


def test_arabic_is_found_written_without_hamza_or_with_alif_maqsura() -> None:
    """Five of Arabic's 200 commonest words in wordfreq's list are written
    so (انت for أنت, فى for في) and found nothing."""
    assert packs.arabic_spellings("أنت") == {"انت"}
    assert packs.arabic_spellings("في") == {"فى"}
    assert packs.arabic_spellings("إلى") == {"الى", "إلي", "الي"}
    words = kaikki.Language(
        entries=[
            kaikki.WiktEntry("أنت|pron|", "أنت", "pron", ("you",)),
            kaikki.WiktEntry("انت|verb|", "انت", "verb", ("a word of its own",)),
            kaikki.WiktEntry("إلى|prep|", "إلى", "prep", ("to",)),
        ]
    )
    words.forms["كتب"] = {"كتاب"}
    found = packs.also_written(words, packs.arabic_spellings)
    assert found.forms["الى"] == {"إلى"}
    assert "انت" not in found.forms  # a word of its own keeps what it finds
    assert found.forms["كتب"] == {"كتاب"}


def test_one_word_repeated_with_a_hyphen_is_as_rare_as_can_be() -> None:
    """Filipino's stutters "ang-ang" and "at-at" had been its 30th and 62nd
    words: the phrase of two very common parts over `JOINED` is still
    common. Two different words keep the rule."""
    freq = {"ang": 5e-2, "at": 3e-2, "tem": 1e-3}
    assert packs.frequency_of("ang-ang", freq) == packs.REPEATED
    assert packs.frequency_of("at-at-at", freq) == packs.REPEATED
    assert packs.frequency_of("ang-at", freq) == pytest.approx(
        1 / (1 / 5e-2 + 1 / 3e-2) / packs.JOINED
    )


def test_a_short_form_in_a_table_never_counts_its_page_does() -> None:
    """A broken Romanian template listed "ii" and "i" as forms of vârtejire
    (whirlwind), its 47th word; nouns list bare endings. Spanish's "va" is ir's form
    by its own page."""

    def obj(word: str, pos: str, *forms: str, gloss: str = "x") -> str:
        return json.dumps(
            {
                "word": word,
                "pos": pos,
                "lang_code": "xx",
                "senses": [sense(gloss)],
                "forms": [{"form": f, "tags": ["plural"]} for f in forms],
            }
        )

    found = kaikki.read_language(
        kaikki.lines_of(
            [
                obj("vârtejire", "noun", "ii", "i", "-lor", "vârtejiri"),
                obj("ir", "verb", "va", "vamos"),
                line(
                    "va",
                    "verb",
                    sense("third-person singular of ir", "ir"),
                    lang_code="xx",
                ),
            ],
            "xx",
        )
    )
    assert dict(found.forms) == {
        "vârtejiri": {"vârtejire"},
        "va": {"ir"},
        "vamos": {"ir"},
    }
    assert ("va", "ir") in found.verb_forms


def table(word: str, pos: str, *forms: str, gloss: str = "x") -> str:
    """A kaikki line of `word` with `forms` in its table."""
    return json.dumps(
        {
            "word": word,
            "pos": pos,
            "lang_code": "xx",
            "senses": [sense(gloss)],
            "forms": [{"form": f, "tags": ["dative"]} for f in forms],
        },
        ensure_ascii=False,
    )


def test_a_short_form_in_a_small_words_table_counts() -> None:
    """Romanian's clitics le, îl, ne are forms only in pronoun tables:
    their pages say "them", "him", "us" with no lemma, so the short-form
    cut lost them, words in Romanian's top 40; Ukrainian's же is listed
    only as ж's other spelling. A noun's and a
    verb's tables keep the cut."""
    found = kaikki.read_language(
        kaikki.lines_of(
            [
                table("ei", "pron", "le", "lor"),
                table("el", "pron", "îl", "lui"),
                table("ж", "particle", "же"),
                table("entomostraceu", "noun", "le", "entomostracee"),
                table("va", "verb", "vă"),
                table("ٔ", "particle", "ی"),  # Persian's ezafe hamza: a mark
                line("le", "pron", sense("them", tags=["form-of"]), lang_code="xx"),
            ],
            "xx",
        )
    )
    assert found.forms["le"] == {"ei"}
    assert found.forms["îl"] == {"el"}
    assert found.forms["же"] == {"ж"}
    assert found.forms["lor"] == {"ei"}
    assert "vă" not in found.forms
    assert "ی" not in found.forms


def test_a_short_forms_own_page_says_whose_form_it_is() -> None:
    """Ukrainian's personal pronouns share one table, so їм (to them) is in
    я's and ти's too; its page says "dative of вони́", stress-marked, and
    only вони counts. A page in another part of speech (їм, "I eat")
    doesn't decide for the pronoun's table."""
    found = kaikki.read_language(
        kaikki.lines_of(
            [
                table("я", "pron", "їм", "мене"),
                table("ти", "pron", "їм"),
                table("вони", "pron", "їм"),
                table("я", "pron", "вони́"),  # the shared table; вони́ has no page
                line("їм", "pron", sense("dative of вони́", "вони́"), lang_code="xx"),
                line("їм", "verb", sense("I eat", "ї́сти"), lang_code="xx"),
                table("ea", "pron", "îi"),
                line("îi", "verb", sense("is", "fi"), lang_code="xx"),
            ],
            "xx",
        )
    )
    assert found.forms["їм"] == {"вони", "ї́сти"}  # вони́ is the page вони
    assert found.forms["îi"] == {"ea", "fi"}
    assert found.forms["мене"] == {"я"}


def test_a_form_of_a_word_without_an_entry_counts_for_that_words_lemma() -> None:
    """Czech's není (is not) is nebýt's form, and nebýt's page is only
    "negative form of být": není had found nothing. One step; a link that finds an
    entry stays as it was."""
    found = kaikki.read_language(
        kaikki.lines_of(
            [
                line("být", "verb", sense("to be"), lang_code="xx"),
                line(
                    "nebýt",
                    "verb",
                    sense("negative form of být", "být"),
                    lang_code="xx",
                ),
                line("není", "verb", sense("is not", "nebýt"), lang_code="xx"),
                line("maßnehmen", "verb", sense("to take measure"), lang_code="xx"),
                line(
                    "massnehmen",
                    "verb",
                    {
                        "glosses": ["Swiss spelling of maßnehmen"],
                        "alt_of": [{"word": "maßnehmen"}],
                        "tags": ["alt-of"],
                    },
                    lang_code="xx",
                ),
                line("massnahmen", "verb", sense("past", "massnehmen"), lang_code="xx"),
                line("el", "article", sense("the"), lang_code="xx"),
                line(
                    "er", "article", sense("dialectal form of el", "el"), lang_code="xx"
                ),
                line(
                    "r",
                    "article",
                    {
                        "glosses": ["alternative spelling of er"],
                        "alt_of": [{"word": "er"}],
                        "tags": ["alt-of"],
                    },
                    lang_code="xx",
                ),
                line("je", "verb", sense("is", "být"), lang_code="xx"),
                line("mít", "verb", sense("to have"), lang_code="xx"),
                line(
                    "nemít",
                    "verb",
                    sense("negative form of mít", "mít"),
                    lang_code="xx",
                ),
                line(
                    "je2",
                    "verb",
                    sense("is", "být"),
                    sense("x", "nemít"),
                    lang_code="xx",
                ),
            ],
            "xx",
        ),
        chain=True,
    )
    assert found.forms["není"] == {"nebýt", "být"}
    assert found.forms["je"] == {"být"}
    assert found.forms["je2"] == {"být", "nemít"}  # it found být: left as it was
    # not through another spelling: Swiss "massnahmen" stays Maßnahmen's
    assert found.forms["massnahmen"] == {"massnehmen"}
    assert found.forms["r"] == {"er"}  # a spelling of er, a form of el
    assert ("není", "být") in found.verb_forms


def test_a_stress_marked_target_is_the_page_without_its_marks() -> None:
    """Ukrainian's form-of targets are stress-marked ("вони́") and its pages
    aren't: 31,755 of its 34,449 targets were dead links, so it found its
    forms through tables alone. A marked target
    with no page without its marks stays as it is."""
    found = kaikki.read_language(
        kaikki.lines_of(
            [
                uk("вони", "pron", sense("they")),
                uk("їх", "pron", sense("genitive of вони́", "вони́")),
                uk("ходити", "verb", sense("to walk")),
                uk("ходжу", "verb", sense("first-person of ходи́ти", "ходи́ти")),
                uk("рука", "noun", sense("hand")),
                uk("ручка", "noun", sense("diminutive of рука́", "рука́")),
                uk("кота", "noun", sense("genitive of ко́тик", "ко́тик")),
            ],
            "uk",
        )
    )
    assert found.forms["їх"] == {"вони"}
    assert found.forms["ходжу"] == {"ходити"}
    assert ("ходжу", "ходити") in found.verb_forms
    assert found.came_through[("їх", "вони")] == {"pron"}
    assert found.forms["ручка"] == {"рука"}
    assert found.forms["кота"] == {"ко́тик"}  # no page котик: left as it was


def pronouns(*rows: tuple[str, str]) -> list[dict[str, object]]:
    """A personal pronouns' table as Ukrainian's pages carry it: (form, tags)."""
    return [{"form": f, "tags": ["personal", "pronoun", *t.split()]} for f, t in rows]


UKRAINIAN_PRONOUNS = pronouns(
    ("я", "first-person nominative singular"),
    ("мені́", "dative first-person singular"),
    ("ми", "first-person nominative plural"),
    ("нам", "dative first-person plural"),
    ("вона́", "feminine nominative singular third-person"),
    ("їй", "dative feminine singular third-person"),
    ("-", "nominative reflexive"),
    ("себе́", "genitive reflexive"),
    ("собі́", "dative reflexive"),
)


def test_a_personal_pronouns_table_row_is_its_own_pronouns() -> None:
    """Ukrainian's personal pronouns share one table, on each one's page, so
    нам ("to us") was я's form too, and its card opened on я, "I". A row is its own
    pronoun's - the nominative
    with its person and number - or, with no nominative (себе's "-"), the
    page's own word's if it is one of them, else nobody's."""
    found = kaikki.read_language(
        kaikki.lines_of(
            [
                uk("я", "pron", sense("I"), forms=UKRAINIAN_PRONOUNS),
                uk("ми", "pron", sense("we"), forms=UKRAINIAN_PRONOUNS),
                uk("вона", "pron", sense("she"), forms=UKRAINIAN_PRONOUNS),
                uk("себе", "pron", sense("oneself"), forms=UKRAINIAN_PRONOUNS),
            ],
            "uk",
        )
    )
    assert found.forms["нам"] == {"ми"}
    assert found.forms["мені́"] == {"я"}
    assert found.forms["їй"] == {"вона"}
    assert found.forms["собі́"] == {"себе"}
    assert "ми" not in found.forms and "вона́" not in found.forms


def test_a_page_split_by_language_is_its_word() -> None:
    """English Wiktionary splits its longest pages by language, and kaikki
    keeps the part's title: Polish's "i" ("and", 2.7 % of its running words)
    is "i/languages M to Z", so the packs had written it by hand. Its key is the
    word's, as any page's."""
    pl = in_("pl")
    found = kaikki.read_language(
        kaikki.lines_of(
            [pl("i/languages M to Z", "conj", sense("and"), etymology_number=2)], "pl"
        )
    )
    assert [(e.key, e.word, e.meanings) for e in found.entries] == [
        ("i|conj|2", "i", ("and",))
    ]
    assert kaikki.page_word("i/languages A to L") == "i"
    assert kaikki.page_word("AC/DC") == "AC/DC"


def test_a_small_words_meaning_tagged_a_form_of_nothing_is_a_meaning() -> None:
    """Romanian's îi, îți and vă say "to him", "to you", "you", tagged a form
    of no word: they had no entry, so îi found only fi's "is". A noun's such sense
    stays a heading."""
    found = kaikki.read_language(
        kaikki.lines_of(
            [
                ro("îi", "pron", sense("to him", tags=["dative", "form-of"])),
                ro("case", "noun", sense("plural", tags=["form-of", "plural"])),
            ],
            "ro",
        )
    )
    assert [(e.word, e.meanings) for e in found.entries] == [("îi", ("to him",))]


def test_romanians_clitics_written_short_are_the_whole_words(built: Path) -> None:
    """Romanian writes its clitics short onto a verb with a hyphen (i-am
    spus, vezi-i): wordfreq cuts at hyphens, so its "i" is îi's, and a
    hyphenated word the pack hasn't got whole is looked up by its pieces -
    "i" had found nothing, or Wiktionary's old "and"."""
    file = SqliteDictionary(built / "wiktro.sqlite")
    dictionary = BasicDictionary(file, SpacedSplit("ro", simplemma=False), "ro")
    assert dictionary.lookup("i")[0].headword == "îi"
    assert dictionary.lookup("i")[0].meanings[0] == "(pron) to him"
    assert [(p.form, p.found) for p in dictionary.parts("vezi-i")] == [
        ("vezi", True),
        ("i", True),
    ]
    assert [e.headword for e in dictionary.lookup("vezi")] == ["vedea"]
    ranked = {r.headword: r.frequency_rank for r in every_record(file)}
    assert ranked["îi"] == 1  # "i"'s frequency is îi's
    assert "i" not in ranked  # the old "and": no frequency of its own
    assert packs.PACKS["ro"].read.keywords["spelling"] is packs.ROMANIAN  # type: ignore[attr-defined]


def test_a_forms_card_opens_on_the_part_of_speech_it_came_through(
    built: Path,
) -> None:
    """Romanian's vă is in the pronoun voi's table, and its card opened on
    the verb voi, "to want", the first of voi's entries. voi's own card keeps its
    order."""
    file = SqliteDictionary(built / "wiktro.sqlite")
    dictionary = BasicDictionary(file, SpacedSplit("ro", simplemma=False), "ro")
    assert [e.meanings[0] for e in dictionary.lookup("vă")] == [
        "(pron) you (plural)",
        "(verb) to want",
    ]
    assert [e.meanings[0] for e in dictionary.lookup("voi")] == [
        "(verb) to want",
        "(pron) you (plural)",
    ]


def test_a_verb_or_a_pronoun_of_its_own_comes_before_a_verb_it_is_a_form_of() -> None:
    """German's sein ("to be") is in werden's table, Dutch's zij ("she") is
    zijn's subjunctive: once a shared pronoun table no longer made ich and
    het their commonest lemma, their cards opened on werden and zijn. A form with a
    meaning of its own in another part
    of speech ("era", an age) still opens on the verb, and so does a verb
    of its own that is the rarer (Portuguese's "assobiaram", whose page
    gives a meaning only "third-person plural... of assobiar")."""
    words = kaikki.read_language(
        kaikki.lines_of(
            [
                line("werden", "verb", sense("will"), forms=forms(("sein", "perfect"))),
                line("sein", "verb", sense("to be")),
                line(
                    "zijn", "verb", sense("to be"), forms=forms(("zij", "subjunctive"))
                ),
                line("zij", "pron", sense("she")),
                line("ze", "pron", sense("she"), forms=forms(("zij", "emphatic"))),
                line("ser", "verb", sense("to be"), forms=forms(("era", "imperfect"))),
                line("era", "noun", sense("age")),
                line(
                    "assobiar",
                    "verb",
                    sense("to whistle"),
                    forms=forms(("assobiaram", "plural")),
                ),
                line("assobiaram", "verb", sense("third-person plural of")),
            ],
            "es",
        )
    )
    uses = {"zij": {"PRON": 40, "AUX": 2}, "era": {"AUX": 50, "NOUN": 3}}
    draft = packs.draft_of(words)
    draft.own_first, draft.own_verbs = packs.own_first(words, uses)
    assert draft.own_first == {"zij"}
    assert draft.own_verbs == {"sein", "assobiaram"}
    every = {e.key for e in draft.entries}
    total = dict.fromkeys(every, 1.0) | {"ser|verb|": 9.0, "werden|verb|": 9.0}
    total |= {"zijn|verb|": 9.0, "sein|verb|": 20.0, "assobiar|verb|": 9.0}
    lemmas, after = packs.lemma_table(draft, every, total, {})
    assert lemmas == {"era": "ser", "assobiaram": "assobiar"}
    assert after == {"sein": "werden", "zij": "zijn"}


def test_a_form_opens_on_its_own_lemmas_entries_not_those_its_row_shows_after() -> None:
    """Polish's momencikom is momencik's (a moment, wait a moment) through
    its noun table; momencik's row shows the interjection, then moment's
    noun after it. The card opens on momencik's own noun, not on moment."""
    draft = packs.Draft([], {}, came_through={("momencikom", "momencik"): {"noun"}})
    forms = {"momencik": ["intj", "noun", "moment"]}
    pos_of = {
        "intj": ("momencik", "intj"),
        "noun": ("momencik", "noun"),
        "moment": ("moment", "noun"),
    }
    opened = packs.opened_through(draft, forms, {"momencikom": "momencik"}, pos_of)
    assert opened == {"momencikom": ["noun", "intj", "moment"]}
    pos_of["noun"] = ("momencik", "intj")  # no noun of its own: as it was
    assert packs.opened_through(draft, forms, {"momencikom": "momencik"}, pos_of) == {}


def test_a_form_that_is_its_lemma_said_twice_keeps_its_lemmas_order() -> None:
    """Indonesian's indah-indah is in the noun indah's table (infant feces)
    as its plural, but is the adjective indah (beautiful) said twice: its
    card opened on the noun. A form made otherwise
    still opens on the part of speech it came through."""
    came = {("indah-indah", "indah"): {"noun"}, ("keindahan", "indah"): {"noun"}}
    draft = packs.Draft([], {}, came_through=came)
    forms = {"indah": ["adj", "noun"]}
    pos_of = {"adj": ("indah", "adj"), "noun": ("indah", "noun")}
    lemmas = {"indah-indah": "indah", "keindahan": "indah"}
    opened = packs.opened_through(draft, forms, lemmas, pos_of)
    assert opened == {"keindahan": ["noun", "adj"]}


def test_a_word_reached_as_a_lemma_shows_only_its_own_entries(built: Path) -> None:
    """ти's own card shows "you", then той ("that"), whose plural ти is
    too; a form reached through ти showed both, so тобі ("to you") read
    "you", then "that". ти's own card keeps them."""
    file = SqliteDictionary(built / "wiktuk.sqlite")
    ukrainian = BasicDictionary(file, SpacedSplit("uk", simplemma=False), "uk")
    assert [e.headword for e in ukrainian.lookup("ти")] == ["ти", "той"]
    assert [e.headword for e in ukrainian.lookup("тобі")] == ["ти"]


def test_the_word_shown_after_stays_where_it_may_be_the_forms_word() -> None:
    """ "casita" came to casa as a noun, and casar, shown after casa, is
    only a verb: casita shows the house and its own entry, not "to marry".
    "iles" is ile's plural and ile a spelling of île (island), a noun too:
    île stays, it says what iles means. So do a form of the word shown
    after too ("casas"), a form that others are looked up through, and a
    reader that doesn't say how forms came."""
    inflections = {"casas": {"casa", "casar"}, "casita": {"casa"}}
    came = {
        ("casas", "casa"): {"noun"},
        ("casita", "casa"): {"noun"},
        ("iles", "ile"): {"noun"},
    }
    draft = packs.Draft([], {}, inflections=inflections, came_through=came)
    own = {"casa": ["house"], "casar": ["marry"], "casita": ["hut"]}
    own |= {"ile": ["spelling"], "île": ["island"]}
    pos_of = {"house": ("casa", "noun"), "marry": ("casar", "verb")}
    pos_of |= {"hut": ("casita", "noun"), "island": ("île", "noun")}
    lemmas = {"casas": "casa", "casita": "casa", "iles": "ile"}
    after = {"casa": "casar", "ile": "île"}
    found = {"casita": ["house", "hut"]}
    assert packs.own_entries_only(draft, own, lemmas, after, pos_of) == found
    lemmas["casitas"] = "casita"  # casitas shows casita's row: it stays
    assert packs.own_entries_only(draft, own, lemmas, after, pos_of) == {}
    draft.came_through = {}
    assert packs.own_entries_only(draft, own, {"casita": "casa"}, after, pos_of) == {}


def test_a_small_word_naming_several_words_that_says_what_it_means_is_a_meaning(
    built: Path,
) -> None:
    """Romanian's își is "unstressed reflexive dative of el, ea, ei and ele:
    (to) himself/herself/themselves": it had no entry, as a form of el, ea
    and ei, so și-a ("contraction of își + a") found nothing and was read
    as și (and) + a. A form of one word stays that
    word's form ("dich: accusative of du; you")."""
    file = SqliteDictionary(built / "wiktro.sqlite")
    romanian = BasicDictionary(file, SpacedSplit("ro", simplemma=False), "ro")
    assert [e.meanings[0] for e in romanian.lookup("își")] == [
        "(pron) unstressed reflexive dative of el, ea: (to) himself"
    ]
    assert [e.headword for e in romanian.lookup("și-a")] == ["își"]
    one = {
        "glosses": ["accusative of du; you"],
        "tags": ["accusative", "form-of"],
        "form_of": [{"word": "du", "extra": "you"}],
    }
    assert not kaikki.said_for_several(one)


def test_the_verb_a_table_conjugates_is_not_its_form() -> None:
    """Spanish's "se" (a spelling of sé) has a table naming saber as its
    base form: "saber" became se's form, and its card opened on the pronoun
    se before "to know"."""
    found = kaikki.read_language(
        kaikki.lines_of(
            [
                line("saber", "verb", sense("to know")),
                line(
                    "se",
                    "verb",
                    sense("alternative form of sé", "sé"),
                    forms=[{"form": "saber", "tags": ["base-form"]}],
                ),
            ],
            "es",
        )
    )
    assert "saber" not in found.forms


def test_macedonian_forms_typed_with_a_latin_j_are_found_in_cyrillic() -> None:
    """Wiktionary's tables for свој, мој and твој write "своjот" with a
    Latin j, so својот and својата (its 150th and 188th words) had no
    entry."""
    assert packs.cyrillic_j("своjот") == "својот"
    assert packs.cyrillic_j("Jас") == "Јас"
    assert packs.cyrillic_j("jazz") == "jazz"
    assert packs.PACKS["mk"].read.keywords["spelling"] is packs.MACEDONIAN  # type: ignore[attr-defined]


def test_only_a_name_keeps_its_own_forms_frequency() -> None:
    """German's surname Haus is "haus" in lower case, hausen's imperative:
    unlike Polska, a word that isn't only a name stays without a frequency,
    so the noun's card isn't joined by a surname."""
    draft = packs.Draft(
        [
            packs.DraftEntry(
                "Haus|name|", "Haus", "", ("(name) a surname",), ("Haus",)
            ),
            packs.DraftEntry("Haus|verb|", "Haus", "", ("(verb) lives",), ("Haus",)),
            packs.DraftEntry(
                "hausen|verb|", "hausen", "", ("(verb) to dwell",), ("hausen",)
            ),
        ],
        {"Haus": ["Haus|name|", "Haus|verb|"], "hausen": ["hausen|verb|"]},
        {"Hauses": {"Haus"}, "haus": {"hausen"}},
    )
    total = packs.frequencies(draft, {"hauses": 1e-4, "haus": 1e-3, "hausen": 1e-5})
    assert total["Haus|name|"] == total["Haus|verb|"] == 0.0


def test_a_letter_takes_no_frequency_as_an_abbreviation_or_a_capital() -> None:
    found = kaikki.read_language(
        kaikki.lines_of(
            [
                json.dumps(
                    {
                        "word": "D",
                        "pos": "noun",
                        "lang_code": "xx",
                        "senses": [
                            {
                                "glosses": ["abbreviation of dame"],
                                "tags": ["abbreviation", "alt-of"],
                                "alt_of": [{"word": "dame"}],
                            }
                        ],
                    }
                ),
                json.dumps(
                    {
                        "word": "Mme",
                        "pos": "noun",
                        "lang_code": "xx",
                        "senses": [
                            {
                                "glosses": ["abbreviation of madame"],
                                "tags": ["abbreviation", "alt-of"],
                                "alt_of": [{"word": "madame"}],
                            }
                        ],
                    }
                ),
            ],
            "xx",
        )
    )
    assert dict(found.forms) == {"Mme": {"madame"}} and found.entries == []
    contraction = kaikki.read_language(  # kaikki tags it "abbreviation" too
        kaikki.lines_of(
            [
                json.dumps(
                    {
                        "word": "do",
                        "pos": "contraction",
                        "lang_code": "xx",
                        "senses": [
                            {
                                "glosses": ["contraction of de + o"],
                                "tags": ["abbreviation", "alt-of", "contraction"],
                                "alt_of": [{"word": "de"}],
                            }
                        ],
                    }
                )
            ],
            "xx",
        )
    )
    assert dict(contraction.forms) == {"do": {"de"}}
    assert packs.frequency_of("S", {"s": 1e-3}) == 0.0
    assert packs.frequency_of("s", {"s": 1e-3}) == 1e-3  # a lower-case word: kept


def test_a_korean_predicate_is_ranked_by_its_stem(tmp_path: Path) -> None:
    """wordfreq counts Korean by its parts (같 for 같다): a verb's or an
    adjective's stem is made its form, so it is ranked, and every entry is
    kept."""
    source = tmp_path / "ko.jsonl.gz"
    entries = [
        {
            "word": "같다",
            "pos": "adj",
            "lang_code": "ko",
            "senses": [{"glosses": ["the same"]}],
        },
        {
            "word": "가다",
            "pos": "verb",
            "lang_code": "ko",
            "senses": [{"glosses": ["to go"]}],
        },
        {
            "word": "학교",
            "pos": "noun",
            "lang_code": "ko",
            "senses": [{"glosses": ["school"]}],
        },
    ]
    source.write_bytes(
        gzip.compress(
            "\n".join(json.dumps(e, ensure_ascii=False) for e in entries).encode()
        )
    )
    draft = packs.read_korean({"kaikki-ko": source})
    assert draft.inflections["같"] == {"같다"}
    assert "가" not in draft.inflections  # 가 is the subject particle too
    assert draft.keep_unranked


def ko(word: str, pos: str, *senses: dict[str, object], **extra: object) -> str:
    obj = {"word": word, "pos": pos, "lang_code": "ko", "senses": list(senses)}
    return json.dumps({**obj, **extra}, ensure_ascii=False)


@pytest.fixture(scope="module")
def korean_pack(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The Korean pack built from a few words as Wiktionary lists them, and
    wordfreq's Korean as it counts it: by parts."""
    tmp_path = tmp_path_factory.mktemp("korean")
    (tmp_path / "ko.txt").write_text("교전 중 독일에 대한 봉쇄.", encoding="utf-8")
    words = [
        ko("대하다", "verb", sense("to pertain or relate to a topic")),
        ko("대한", "noun", sense("great khan"), etymology_number=1),
        ko(
            "대한",
            "verb",
            sense("formal non-polite form of 대하다 (daehada, “to pertain”)"),
            etymology_number=7,
        ),
        ko("마다", "verb", sense("to smash")),
        ko("-마다", "particle", sense("each, every")),
        ko("가다", "verb", sense("to go"), forms=forms(("갈", "prospective"))),
        ko("가", "noun", sense("border, edge, end")),
        ko("-가", "particle", sense("nominative case marker")),
        ko("갈", "noun", sense("common reed")),
        ko("있다", "verb", sense("to stay, remain in a location")),
        ko("있다", "adj", sense("to be (in a place); to exist")),
        ko("는", "particle", sense("See the entry at -는 (-neun).")),
        ko("-는", "particle", sense("topic marker")),
        ko(
            "海上",
            "noun",
            {
                "glosses": ["hanja form of 해상 (“maritime”)"],
                "tags": ["form-of", "hanja"],
                "form_of": [{"word": "해상", "extra": "maritime"}],
            },
            forms=roman("haesang"),
        ),
        ko("하다", "verb", sense("to do"), forms=forms(("하지만", "concessive"))),
        ko("하지만", "adv", sense("but, however")),
        ko("크", "noun", sense("alternative name for the jamo 키읔 (kieuk)")),
        ko("크다", "adj", sense("to be big")),
        ko("-째", "suffix", sense("-th (ordinal)")),
        ko("째다", "verb", sense("to cleave")),
        ko("째", "verb", sense("infinitive of 째다", "째다")),
        ko("듣다", "verb", sense("to listen"), forms=forms(("들리다", "passive"))),
        ko("들리다", "verb", sense("to be heard")),
        ko("날", "noun", sense("day")),
        ko("날다", "verb", sense("to fly"), forms=forms(("날", "prospective"))),
        ko("먹", "noun", sense("inkstick")),
        ko("먹다", "verb", sense("to eat")),
    ]
    paths = {"kaikki-ko": tmp_path / "ko.jsonl.gz", "wordfreq": tmp_path / "wf.whl"}
    paths["kaikki-ko"].write_bytes(gzip.compress("\n".join(words).encode()))
    with zipfile.ZipFile(paths["wordfreq"], "w") as wheel:
        data = msgpack(
            [
                {"format": "cB", "version": 1},
                *([[]] * 200),
                ["가", "는", "있", "하", "대한", "마다", "크", "째", "날", "먹"],
                *([[]] * 50),
                ["갔", "했", "갈"],
            ]
        )
        wheel.writestr("wordfreq/data/small_ko.msgpack.gz", gzip.compress(data))
    with MonkeyPatch.context() as patch:
        patch.setattr(packs, "REGISTRY", tmp_path)
        patch.setattr(coverage, "PROBE", tmp_path)
        packs.build(packs.PACKS["ko"], paths, tmp_path)
    return tmp_path / "wiktko.sqlite"


def test_a_korean_word_opens_on_the_reading_a_caption_most_likely_means(
    korean_pack: Path,
) -> None:
    """Homographs: 대한 opens on 대하다 ("about"), not
    "great khan"; 마다 alone on the particle "every"; 갈 on 가다; 는, whose
    page only points to -는, on -는; 하지만 keeps its own "but"; 들리다 its
    own "to be heard", not 듣다 whose passive it is; 크, a jamo's name, on
    크다."""
    file = SqliteDictionary(korean_pack)
    dictionary = BasicDictionary(file, SpacedSplit("ko"), "ko")

    def first(word: str) -> str:
        return dictionary.lookup(word)[0].headword

    assert first("대한") == "대하다"
    assert [e.headword for e in dictionary.lookup("대한")][-1] == "대한"  # still there
    assert first("마다") == "-마다"
    assert first("갈") == "가다"
    assert first("는") == "-는"
    assert first("하지만") == "하지만"
    assert first("들리다") == "들리다"
    assert first("크") == "크다"
    assert first("날") == "날"  # day, before 날다's "will fly"
    assert (
        dictionary.lookup("있다")[0].meanings[0] == "(adj) to be (in a place); to exist"
    )
    file.close()


def test_a_korean_predicate_is_ranked_by_its_stem_and_fused_past(
    korean_pack: Path,
) -> None:
    """wordfreq counts Korean by parts: 가다 by 갔 (its stem 가 is the
    subject particle's), 하다 by 했, 먹다 by 먹 (whose own word, inkstick,
    is rare); not 날다 by 날 (day). A jamo's name or a hanja syllable takes
    no rank, and an affix's count (-째, "-th") ranks no predicate (째다, "to
    cleave", had been the 235th word)."""
    file = SqliteDictionary(korean_pack)
    rank = {r.headword: r.frequency_rank for r in every_record(file)}
    assert rank["가다"] and rank["하다"] and rank["있다"] and rank["크다"]
    assert rank["먹다"] and rank["날"] and rank["날다"] is None
    assert rank["째다"] is None
    assert not [
        r
        for r in every_record(file)
        if r.meanings[0].startswith("(noun) alt") and r.frequency_rank
    ]
    file.close()


def test_a_word_wiktionary_has_only_under_its_hanja_has_its_meaning(
    korean_pack: Path,
) -> None:
    file = SqliteDictionary(korean_pack)
    [record] = file.records("해상")
    assert record.meanings == ("(noun) maritime",) and record.reading == "haesang"
    file.close()


def test_the_packs_are_built_once_per_module(
    builds: PackBuilds,
    tmp_path: Path,
    rebuild_sources: Callable[[packs.Pack], dict[str, Path]],
) -> None:
    """Rebuilds use private outputs and registries, leaving shared inputs intact."""
    from tests.packs_storage import tree_hash

    assert sorted(name for name, _ in builds.rank_checks) == sorted(
        pack.name for pack in packs.PACKS.values()
    )
    shared = builds.output.parent
    assert tree_hash(shared) == builds.digest
    spanish = rebuild_sources(packs.PACKS["es"])
    assert "kaikki-fr" not in spanish
    spanish["wordfreq"] = tmp_path / "other.whl"
    assert builds.upstream["wordfreq"] != spanish["wordfreq"]
    (tmp_path / "wiktes.sqlite").write_bytes(b"written")
    (packs.REGISTRY / "wiktes.tsv").write_text("x\n", encoding="utf-8")
    assert tree_hash(shared) == builds.digest
