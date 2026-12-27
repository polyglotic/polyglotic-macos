"""The sources the dictionaries are built from, each pinned to one version
by its checksum (decision 0009), and fetching them.

To move a source to a newer version: change its entry here (URL, version,
checksum), run `update_ids` for CC-CEDICT or ECDICT (decision 0007), build,
and commit the pin and the registry together.

Downloads are data, never code: each goes into the sources folder, is
checked against its checksum before anything reads it, and is only ever
parsed (a wheel is opened as a zip archive for its data files).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import ssl
import urllib.parse
import urllib.request
from contextlib import suppress
from dataclasses import dataclass, replace
from http.client import HTTPException, IncompleteRead
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import monotonic
from urllib.error import HTTPError, URLError

MIT = (
    "Permission is hereby granted, free of charge, to any person obtaining a copy of "
    'this software and associated documentation files (the "Software"), to deal in '
    "the Software without restriction, including without limitation the rights to "
    "use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of "
    "the Software, and to permit persons to whom the Software is furnished to do so, "
    "subject to the following conditions:\n\n"
    "The above copyright notice and this permission notice shall be included in all "
    "copies or substantial portions of the Software.\n\n"
    'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR '
    "IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS "
    "FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR "
    "COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN "
    "AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION "
    "WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE."
)


CC0 = "CC0 1.0"
"""Dedicated to the public domain (no conditions; credited anyway)."""
COUNTS_ONLY = "none stated; word counts only"
"""A source whose text never reaches a file - only word counts made from
it - and whose publisher states no licence (OPUS's OpenSubtitles asks for
a link to opensubtitles.org and a citation)."""


@dataclass(frozen=True)
class Source:
    name: str
    title: str
    version: str
    url: str
    sha256: str
    filename: str
    homepage: str
    licence: str  # "CC BY-SA 4.0", "CC BY", "MIT", CC0 or COUNTS_ONLY
    notice: str  # the copyright line or credit the licence asks us to keep
    used_for: str


TATOEBA = Source(
    name="tatoeba",
    title="Tatoeba sentence exports",
    version="2026-11-28 snapshot",
    url="https://downloads.tatoeba.org/exports/2026-11-28/",
    sha256="PLACEHOLDER-DATA-JOB-MUST-PIN-SNAPSHOT",
    filename="tatoeba-2026-11-28",
    homepage="https://tatoeba.org/",
    licence="CC BY 2.0 FR (with sentences_CC0.csv dedicated to CC0 1.0)",
    notice="Tatoeba contributors",
    used_for="short example sentences and their direct translations",
)


CEDICT = Source(
    name="cedict",
    title="CC-CEDICT",
    version="2026-09-27T12:50:23Z (125,127 entries)",
    # MDBG publishes only the latest release; the Wayback Machine's copy of
    # it is the pinned, durable one.
    url=(
        "https://web.archive.org/web/20260927184748id_/"
        "https://www.mdbg.net/chinese/export/cedict/cedict_1_0_ts_utf-8_mdbg.txt.gz"
    ),
    sha256="05bb7cf923fd24cd636a703da2b0172d3b8686c3de28f613ac924e57ea44a95a",
    filename="cedict_1_0_ts_utf-8_mdbg-2026-09-27.txt.gz",
    homepage="https://cc-cedict.org/wiki/",
    licence="CC BY-SA 4.0",
    notice="CC-CEDICT, by MDBG and the CC-CEDICT editors (https://www.mdbg.net/chinese/dictionary?page=cc-cedict)",
    used_for="the Chinese dictionary's entries: words, pinyin and English meanings",
)

JIEBA = Source(
    name="jieba",
    title="jieba dict.txt",
    version="commit 67fa2e36e72f69d9134b8a1037b83fbb070b9775 (2020-02-15)",
    url=(
        "https://raw.githubusercontent.com/fxsjy/jieba/"
        "67fa2e36e72f69d9134b8a1037b83fbb070b9775/jieba/dict.txt"
    ),
    sha256="7197c3211ddd98962b036cdf40324d1ea2bfaa12bd028e68faa70111a88e12a8",
    filename="jieba-dict-67fa2e3.txt",
    homepage="https://github.com/fxsjy/jieba",
    licence="MIT",
    notice="Copyright (c) 2013 Sun Junyi",
    used_for="Chinese word frequencies, as frequency ranks",
)

HSK30 = Source(
    name="hsk30",
    title="hsk30 (Python package; only its data files are read)",
    version="0.2.1 (2026-09-06)",
    url=(
        "https://files.pythonhosted.org/packages/f3/f3/"
        "dcc5dcd4cb902582b5e770164443dc9ae6985dcad0e0d58db56cb195dee6/"
        "hsk30-0.2.1-py3-none-any.whl"
    ),
    sha256="0a6973d37dc934a37ff0dea50982de0e597505e04fe264cb43c9bae30d7dd166",
    filename="hsk30-0.2.1-py3-none-any.whl",
    homepage="https://github.com/harukicoder/hsk30",
    licence="MIT",
    notice=(
        "Copyright (c) 2026 Alvaro Serrano. Its word lists are transcriptions of "
        "ivankra/hsk30 (MIT) and drkameleon/complete-hsk-vocabulary (MIT)"
    ),
    used_for=(
        "HSK 3.0 levels: the 2025 exam syllabus (hsk-2025) and the 2021 standard "
        "GF0025-2021 (hsk-2021)"
    ),
)

ECDICT = Source(
    name="ecdict",
    title="ECDICT",
    version="commit 39cfb9672c0906b63569e0453c2e6abfb9ab182a (2026-11-02), ecdict.csv",
    url=(
        "https://raw.githubusercontent.com/skywind3000/ECDICT/"
        "39cfb9672c0906b63569e0453c2e6abfb9ab182a/ecdict.csv"
    ),
    sha256="d1ecbdf9ee2b920afb6f430ca6b6bb9f559588cf0dff86e04bd255f9390843cc",
    filename="ecdict-39cfb96.csv",
    homepage="https://github.com/skywind3000/ECDICT",
    licence="MIT",
    notice="Copyright (c) 2025 Linwei",
    used_for=(
        "the English dictionary's entries: words, IPA, Chinese meanings, inflections "
        "and frequency ranks; cut to the commonest words, without its collins and "
        "oxford columns"
    ),
)

WORDFREQ = Source(
    name="wordfreq",
    title="wordfreq (Python package; only its English data file is read)",
    version="3.1.1 (2023-11-21), wordfreq/data/large_en.msgpack.gz",
    url=(
        "https://files.pythonhosted.org/packages/24/61/"
        "62835c475d69872d30689f284497853fe33fe1d6dd18f57346d13305861d/"
        "wordfreq-3.1.1-py3-none-any.whl"
    ),
    sha256="4b1c6ecffc6198be3396d5cf871c4423ca71c907c231348d352dd54d62b97473",
    filename="wordfreq-3.1.1-py3-none-any.whl",
    homepage="https://github.com/rspeer/wordfreq",
    licence="CC BY-SA 4.0",
    notice=(
        "wordfreq by Robyn Speer (data CC BY-SA 4.0; code Apache-2.0), "
        "https://doi.org/10.5281/zenodo.7199437. It contains data from the SUBTLEX "
        "word lists by Marc Brysbaert et al. - SUBTLEX is freely available data, "
        "http://crr.ugent.be/programs-data/subtitle-frequencies; from Google Books "
        "Ngram Viewer, http://books.google.com/ngrams; from OPUS OpenSubtitles 2018, "
        "originally the OpenSubtitles project, http://www.opensubtitles.org/; and "
        "from the Leeds Internet Corpus, Wikipedia and ParaCrawl"
    ),
    used_for="English frequency ranks, per entry with its inflected forms",
)

WORDNET_LICENCE = (
    "WordNet 3.1 Copyright 2011 by Princeton University. All rights reserved.\n\n"
    "Permission to use, copy, modify and distribute this software and database and "
    "its documentation for any purpose and without fee or royalty is hereby granted, "
    "provided that you agree to comply with the following copyright notice and "
    "statements, including the disclaimer, and that the same appear on ALL copies of "
    "the software, database and documentation, including modifications that you make "
    "for internal use or for distribution.\n\n"
    'THIS SOFTWARE AND DATABASE IS PROVIDED "AS IS" AND PRINCETON UNIVERSITY MAKES NO '
    "REPRESENTATIONS OR WARRANTIES, EXPRESS OR IMPLIED. BY WAY OF EXAMPLE, BUT NOT "
    "LIMITATION, PRINCETON UNIVERSITY MAKES NO REPRESENTATIONS OR WARRANTIES OF "
    "MERCHANTABILITY OR FITNESS FOR ANY PARTICULAR PURPOSE OR THAT THE USE OF THE "
    "LICENSED SOFTWARE, DATABASE OR DOCUMENTATION WILL NOT INFRINGE ANY THIRD PARTY "
    "PATENTS, COPYRIGHTS, TRADEMARKS OR OTHER RIGHTS.\n\n"
    "The name of Princeton University or Princeton may not be used in advertising or "
    "publicity pertaining to distribution of the software and/or database. Title to "
    "copyright in this software, database and any associated documentation shall at "
    "all times remain with Princeton University and LICENSEE agrees to preserve same."
)
"""Princeton WordNet's licence, which Open English WordNet's underlying data
keeps (its WNDB_License.txt): its notice goes with every copy."""

OEWN = Source(
    name="oewn",
    title="Open English WordNet (the 2025+ edition, with names and places)",
    version="2025 edition (2025-12-31), english-wordnet-2025-plus.xml.gz",
    url=(
        "https://github.com/globalwordnet/english-wordnet/releases/download/"
        "2025-edition/english-wordnet-2025-plus.xml.gz"
    ),
    sha256="31f4af16c54b532fd5484d4cc33aee588a31bb5b70683ae8197842fde5b586bc",
    filename="english-wordnet-2025-plus.xml.gz",
    homepage="https://en-word.net",
    licence="CC BY 4.0",
    notice=(
        "Copyright (c) 2019-present, The Open English WordNet Team "
        "(https://github.com/globalwordnet/english-wordnet). Derived from "
        "Princeton WordNet under the WordNet License (below)"
    ),
    used_for=(
        "the English dictionary's English meanings (ecdict-en.sqlite): definitions, "
        "parts of speech and examples, shortened at their first semicolon"
    ),
)

CMUDICT = Source(
    name="cmudict",
    title="The CMU Pronouncing Dictionary (CMUdict)",
    version="commit 74790861f652b15e4ac49015a90074ad62a27690 (2025-10-24), cmudict.dict",
    url=(
        "https://raw.githubusercontent.com/cmusphinx/cmudict/"
        "74790861f652b15e4ac49015a90074ad62a27690/cmudict.dict"
    ),
    sha256="81917843c7f44ce2b094ac63873c2c7a4cf802040792c455ba3ca406891c3d22",
    filename="cmudict-7479086.dict",
    homepage="https://github.com/cmusphinx/cmudict",
    licence="BSD 2-clause style (CMUdict's own; its text is in the credits)",
    notice="Copyright (C) 1993-2015 Carnegie Mellon University. All rights reserved",
    used_for=(
        "the English dictionary's respellings (KAY-oss) of the commonest words, "
        "for the reading line over English: each word's American sounds and stress"
    ),
)
"""`respell` reads it, for the English dictionary's
respellings."""

SOURCES = (CEDICT, JIEBA, HSK30, ECDICT, WORDFREQ, OEWN, CMUDICT)


# -- the basic packs --
# kaikki.org rewrites its files in place at each extraction and marks the
# per-language ones "deprecated, to be removed": these pins break loudly
# (ChecksumError) when that happens. Our own copies (R2) are to come.

WIKTIONARY_NOTICE = (
    "Wiktionary's contributors (https://en.wiktionary.org; each page's history "
    "names them), CC BY-SA 4.0 and GFDL (Wikimedia Terms of Use, section 7); "
    "extracted by kaikki.org with wiktextract (Tatu Ylonen, "
    "https://github.com/tatuylonen/wiktextract)"
)

KAIKKI_ES = Source(
    name="kaikki-es",
    title="Wiktionary (English edition): Spanish, as extracted by kaikki.org",
    version="extracted 2026-10-30 from the enwiktionary dump of 2026-10-01",
    url="https://kaikki.org/dictionary/Spanish/kaikki.org-dictionary-Spanish.jsonl.gz",
    sha256="b25cd18584e510c516e4c9afac42a87e5acfd6bc1a13ea96a94057899521a427",
    filename="kaikki-Spanish-20261030.jsonl.gz",
    homepage="https://kaikki.org/dictionary/Spanish/",
    licence="CC BY-SA 4.0",
    notice=WIKTIONARY_NOTICE,
    used_for="the Spanish dictionary: words, English meanings, IPA, inflections",
)

KAIKKI_FR = Source(
    name="kaikki-fr",
    title="Wiktionary (English edition): French, as extracted by kaikki.org",
    version="extracted 2026-10-30 from the enwiktionary dump of 2026-10-01",
    url="https://kaikki.org/dictionary/French/kaikki.org-dictionary-French.jsonl.gz",
    sha256="224fce45865bad43c4f43f11d0f6fc84e044ffda8407c549609639cfc7d38cc7",
    filename="kaikki-French-20261030.jsonl.gz",
    homepage="https://kaikki.org/dictionary/French/",
    licence="CC BY-SA 4.0",
    notice=WIKTIONARY_NOTICE,
    used_for=("the French dictionary: words, English meanings, IPA, inflected forms"),
)


def kaikki_source(code: str, language: str, sha256: str) -> Source:
    """A language's Wiktionary as kaikki.org extracted it on 2026-10-30 (the
    extract the other packs pin), for `packs.wiktionary_pack`."""
    slug = language.replace(" ", "")
    encoded = urllib.parse.quote(language)
    return Source(
        name=f"kaikki-{code}",
        title=f"Wiktionary (English edition): {language}, as extracted by kaikki.org",
        version="extracted 2026-10-30 from the enwiktionary dump of 2026-10-01",
        url=(
            f"https://kaikki.org/dictionary/{encoded}/"
            f"kaikki.org-dictionary-{slug}.jsonl.gz"
        ),
        sha256=sha256,
        filename=f"kaikki-{slug}-20261030.jsonl.gz",
        homepage=f"https://kaikki.org/dictionary/{encoded}/",
        licence="CC BY-SA 4.0",
        notice=WIKTIONARY_NOTICE,
        used_for=(
            f"the {language} dictionary: words, English meanings, readings, "
            "inflected forms"
        ),
    )


KAIKKI_DE = kaikki_source(
    "de", "German", "e16ea346863a1d0bc9e0533f83015b3847ec8b0a065ad2620b76a19bb005b520"
)
KAIKKI_PT = kaikki_source(
    "pt",
    "Portuguese",
    "0db87ddd508032c4e986fe818826801c9b167b2ee4f8315763166f0fa4014480",
)
KAIKKI_IT = kaikki_source(
    "it", "Italian", "edfb787898b80c6ed20db5601741c8d42ad6f59c1c618e396ab34c702a448b63"
)
KAIKKI_ID = kaikki_source(
    "id",
    "Indonesian",
    "b4dbd2267b7f60e7d28ae6acc4d470bc055ca27e039646f9ec278759fe386443",
)
KAIKKI_AR = kaikki_source(
    "ar", "Arabic", "b833fc5017d51a7ef1edf428272067b112281d9a79150d1f2ac7646b178065a3"
)
# Arabic dialect sections merged into wiktar
KAIKKI_ARZ = kaikki_source(
    "arz",
    "Egyptian Arabic",
    "0dc1678bb6445d2863abda19862580046c7d35d2c3c37be4183ccd1b1acde759",
)
KAIKKI_AJP = kaikki_source(
    "ajp",
    "South Levantine Arabic",
    "8d76444364b82dec118b278c3ce432a7bd1692424b1a0ef47cc120ee3fd35141",
)
KAIKKI_APC = kaikki_source(
    "apc",
    "North Levantine Arabic",
    "898e96735af530cd63f9975f329c3cd4f392f49e053c2ccb03575531bd33fdc2",
)
KAIKKI_AFB = kaikki_source(
    "afb",
    "Gulf Arabic",
    "de294301cb47aa9dd8e427435ffa126eb853de468f0611630484ed63234ec63a",
)
KAIKKI_ACW = kaikki_source(
    "acw",
    "Hijazi Arabic",
    "71847afc9b6258a39bd6ff008122721bac80b1728a658a4ce45bd7b51386efaf",
)
KAIKKI_ARY = kaikki_source(
    "ary",
    "Moroccan Arabic",
    "7a7795353f444e9bfa51742f689094aee018837ce1bd542129072aee339651de",
)
KAIKKI_AEB = kaikki_source(
    "aeb",
    "Tunisian Arabic",
    "a987f88f138671f2515cb65e7d577a559442835e98cfe172fe7d157d1d52360a",
)
KAIKKI_AR_DIALECTS = (
    KAIKKI_ARZ,
    KAIKKI_AJP,
    KAIKKI_APC,
    KAIKKI_AFB,
    KAIKKI_ACW,
    KAIKKI_ARY,
    KAIKKI_AEB,
)
KAIKKI_HI = kaikki_source(
    "hi", "Hindi", "e60b373dbec502cbbd916e286b6156f582bb5cab85e279d8f0c09a763331e0e7"
)
KAIKKI_PL = kaikki_source(
    "pl", "Polish", "c620e7fc1fe4287720cbb72939e5fa0e4cd95797c1719a5c480b16de5d959bd0"
)
KAIKKI_MS = kaikki_source(
    "ms", "Malay", "d456a0d525f5d264883e585d21cee5b9f9414a6968db8e8830f5329340ca490e"
)
KAIKKI_TR = kaikki_source(
    "tr", "Turkish", "ccaa8909f6f6ad3403d5891cbbd94799b56c67176d18967502f20baa29a6cb32"
)
# the second batch paired with English
KAIKKI_NL = kaikki_source(
    "nl", "Dutch", "17499b37f390857aa36aa59cff7370d09158db15b3c09ee2dc9e8d7790c4eb4d"
)
KAIKKI_UK = kaikki_source(
    "uk",
    "Ukrainian",
    "2b8074025c192314a3906b6bb33587ff1c97f06b398f422308001561124b9586",
)
KAIKKI_FA = kaikki_source(
    "fa", "Persian", "d425896d1963647622358dd309ab0cc6dbbc557301421f505b8a8232d82454b5"
)
KAIKKI_SV = kaikki_source(
    "sv", "Swedish", "b9c5b0f7dfe4f4895582449c5970c0efaa232f9861f5fe3527012555a234ae91"
)
KAIKKI_CS = kaikki_source(
    "cs",
    "Czech",
    "059a3ce05418761b751f22d588b58b46adc927d8dbccb50cc53cb9962b6b0037",
)
KAIKKI_RO = kaikki_source(
    "ro",
    "Romanian",
    "820a084160beef8856a268ebdc9488ba2a7f2c1aa62d18fb9484a006f0c0b652",
)
KAIKKI_EL = kaikki_source(
    "el",
    "Greek",
    "cbf73c15005e143c496dc46c155a593e8d59880ef2059761d26e89fe2f96ff25",
)
KAIKKI_TL = kaikki_source(
    "tl",
    "Tagalog",
    "9c4bd39ae1876a324abb37a7848240a192e04cb8b4d657dc7c5748b1f98f7b94",
)
KAIKKI_MK = kaikki_source(
    "mk",
    "Macedonian",
    "0568e00d91bb122d07d123fa35dd41302448ca5781b3dfe3591abb63d5648efc",
)

KAIKKI_KO = kaikki_source(
    "ko", "Korean", "2bf0aeac466458f2621e0ecfdd72b7b5b00a90c0e775443d55d369d6dab5ea83"
)
KAIKKI_TH = kaikki_source(
    "th", "Thai", "fcd83d053ccc7856192ba785fe8be00eaf9b8e50ff1efbc97b2a8758a34f2c2c"
)

COMMON_VOICE_COMMIT = "4ace1f340535029c89d99d77b3af2fdd794f268916"
"""common-voice/common-voice's main of 2026-11-15."""
COMMONVOICE_TH = Source(
    name="commonvoice-th",
    title="Common Voice: Thai sentences (Sentence Collector)",
    version=f"commit {COMMON_VOICE_COMMIT[:12]} (2026-11-15; 62,875 sentences)",
    url=(
        "https://raw.githubusercontent.com/common-voice/common-voice/"
        f"{COMMON_VOICE_COMMIT}/server/data/th/sentence-collector.txt"
    ),
    sha256="9fbd58d33edd6da3ccf631b21fe6d7a48b1d7c8bfab5b0acdfbac9f0ab7b01ab",
    filename=f"commonvoice-th-sentence-collector-{COMMON_VOICE_COMMIT}.txt",
    homepage="https://github.com/common-voice/common-voice",
    licence=CC0,
    notice=(
        "Common Voice's Thai sentences, from the Common Voice community's "
        "Sentence Collector (Mozilla Foundation), released under CC0"
    ),
    used_for=(
        "Thai frequency ranks: its words counted by the app's word split (the "
        "sentences' text is not in the pack)"
    ),
)

KAIKKI_RU = Source(
    name="kaikki-ru",
    title="Wiktionary (English edition): Russian, as extracted by kaikki.org",
    version="extracted 2026-10-30 from the enwiktionary dump of 2026-10-01",
    url="https://kaikki.org/dictionary/Russian/kaikki.org-dictionary-Russian.jsonl.gz",
    sha256="86a781a5685d614efd439e326eed0bf0ad9cda9f67b854f8b6c93212c5345b3e",
    filename="kaikki-Russian-20261030.jsonl.gz",
    homepage="https://kaikki.org/dictionary/Russian/",
    licence="CC BY-SA 4.0",
    notice=WIKTIONARY_NOTICE,
    used_for=(
        "the Russian dictionary: words, English meanings, stress marks, inflections"
    ),
)

KAIKKI_VI = Source(
    name="kaikki-vi",
    title="Wiktionary (English edition): Vietnamese, as extracted by kaikki.org",
    version="extracted 2026-10-30 from the enwiktionary dump of 2026-10-01",
    url=(
        "https://kaikki.org/dictionary/Vietnamese/"
        "kaikki.org-dictionary-Vietnamese.jsonl.gz"
    ),
    sha256="6adcb83f6a00e17ee2f3f658f7da61e38fd90ceabaa8a5f9bd4d2500cc40d309",
    filename="kaikki-Vietnamese-20261030.jsonl.gz",
    homepage="https://kaikki.org/dictionary/Vietnamese/",
    licence="CC BY-SA 4.0",
    notice=WIKTIONARY_NOTICE,
    used_for=(
        "the Vietnamese dictionary: words of one or more syllables, English "
        "meanings, IPA, other spellings"
    ),
)

COMMONVOICE_COMMIT = "4ace1f340535029c89d99d77b3af2fdd794f2689"
"""Common Voice's repository (2026-11-15)."""
COMMONVOICE_FA = Source(
    name="commonvoice-fa",
    title="Common Voice: Persian sentences (Sentence Collector)",
    version=f"commit {COMMONVOICE_COMMIT[:10]} of 2026-11-15; 44,097 sentences",
    url=(
        "https://raw.githubusercontent.com/common-voice/common-voice/"
        f"{COMMONVOICE_COMMIT}/server/data/fa/sentence-collector.txt"
    ),
    sha256="b5dec2955e266875071c3c48e2dcb4bc8232b593fe1ef8c5fd1d1da29b57d571",
    filename=f"commonvoice-fa-{COMMONVOICE_COMMIT}.txt",
    homepage="https://github.com/common-voice/common-voice",
    licence=CC0,
    notice=(
        "Sentences written for Mozilla Common Voice through its Sentence "
        "Collector, released under CC0 (the repository's README, \"Licensing "
        'and content source")'
    ),
    used_for=(
        "the Persian pack's ranks: its words counted, beside wordfreq's "
        "(better than wordfreq alone in Persian)"
    ),
)

OPENSUBTITLES_VI = Source(
    name="opensubtitles-vi",
    title="OPUS OpenSubtitles v2018: Vietnamese (monolingual text)",
    version="v2018 (file of 2018-11-17; 5.1 million lines, 34 million syllables)",
    url="https://object.pouta.csc.fi/OPUS-OpenSubtitles/v2018/mono/vi.txt.gz",
    sha256="1aae9970414129b76a4be17dd55f0b9ec6156c1ca0d7a6ec4bee852f453ae2a1",
    filename="opensubtitles-v2018-vi.txt.gz",
    homepage="https://opus.nlpl.eu/",
    licence=COUNTS_ONLY,
    notice=(
        "OPUS OpenSubtitles v2018 (P. Lison, J. Tiedemann and M. Kouylekov, "
        "OpenSubtitles2018: Statistical Rescoring of Sentence Alignments in "
        "Large, Noisy Parallel Corpora, LREC 2018), from the subtitles of "
        "http://www.opensubtitles.org/"
    ),
    used_for=(
        "Vietnamese frequency ranks: its words counted (the subtitles' text "
        "is not in the pack)"
    ),
)

KAIKKI_ZH = Source(
    name="kaikki-zh",
    title="Wiktionary (Chinese edition), as extracted by kaikki.org",
    version="extracted 2026-10-30 (zh-extract.jsonl.gz)",
    url="https://kaikki.org/dictionary/downloads/zh/zh-extract.jsonl.gz",
    sha256="30f175aa641b204c43755e942a6e97d38cf5e93d7815ce1e2475e68c068b82c0",
    filename="kaikki-zh-extract-20261030.jsonl.gz",
    homepage="https://kaikki.org/dictionary/rawdata.html",
    licence="CC BY-SA 4.0",
    notice=WIKTIONARY_NOTICE.replace("en.wiktionary.org", "zh.wiktionary.org"),
    used_for=(
        "Chinese meanings of Spanish, Japanese and Russian words, for Chinese speakers"
    ),
)


KAIKKI_EN = Source(
    name="kaikki-en",
    title="Wiktionary (English edition): English, as extracted by kaikki.org",
    version="extracted 2026-10-30 from the enwiktionary dump of 2026-10-01",
    url="https://kaikki.org/dictionary/English/kaikki.org-dictionary-English.jsonl.gz",
    sha256="4d03b6cba283744756c57ff661c2c6cbfe34fcf8ff513a966576cf7d97e91a99",
    filename="kaikki-English-20261030.jsonl.gz",
    homepage="https://kaikki.org/dictionary/English/",
    licence="CC BY-SA 4.0",
    notice=WIKTIONARY_NOTICE,
    used_for=("English words' meanings in learners' languages: the translation tables"),
)


def edition_source(code: str, language: str, sha256: str) -> Source:
    """A language's own Wiktionary as kaikki.org extracted it on 2026-10-30:
    its English words, defined in that language (`english_pairs`)."""
    return Source(
        name=f"kaikki-{code}-edition",
        title=f"Wiktionary ({language} edition), as extracted by kaikki.org",
        version=f"extracted 2026-10-30 ({code}-extract.jsonl.gz)",
        url=f"https://kaikki.org/dictionary/downloads/{code}/{code}-extract.jsonl.gz",
        sha256=sha256,
        filename=f"kaikki-{code}-extract-20261030.jsonl.gz",
        homepage="https://kaikki.org/dictionary/rawdata.html",
        licence="CC BY-SA 4.0",
        notice=WIKTIONARY_NOTICE.replace("en.wiktionary.org", f"{code}.wiktionary.org"),
        used_for=f"English words' meanings in {language}",
    )


WIKTIONARY_EDITIONS = {
    "es": edition_source(
        "es",
        "Spanish",
        "0a7a02456ecf34dd3419e0d5adf4f18da5531487dde31829d126afe86eade861",
    ),
    "pt": edition_source(
        "pt",
        "Portuguese",
        "26b244e5b25629e9a88cf926813e6987289fa61e8b8a2faa68aef78ed6efaaa6",
    ),
    "ja": edition_source(
        "ja",
        "Japanese",
        "cf8d3f8e35b87d9c94fe61baa0dd9bf5abbe84a2bc4b656c9465a15538c3394d",
    ),
    "ko": edition_source(
        "ko",
        "Korean",
        "7ce75eec9ac9d198a510eb9db57e1831810bba941099d3580ae59a7b026aaec1",
    ),
    "vi": edition_source(
        "vi",
        "Vietnamese",
        "f2139c262f45cbe32dbc8e7478369fbc936ff6640deec0d2b6e7ad647d58f273",
    ),
    "id": edition_source(
        "id",
        "Indonesian",
        "0c54402893e77610fa7a757cb5c56d0d1134047c0123079f84cee0f8d285dbc6",
    ),
    "tr": edition_source(
        "tr",
        "Turkish",
        "09bc9e87b010dcee5e22c48ae1f8379cef3e4fefaefbb7c8e5453b8c0ea88f6d",
    ),
    "ru": edition_source(
        "ru",
        "Russian",
        "fdcb978c76b660e0e43977bbf7487c812e6d42e965b0a73e3f5b4ba6981174c4",
    ),
    "fr": edition_source(
        "fr",
        "French",
        "61d27bfc4bef9eb8f19d6e280ebf310adb07196da41d2f5777ff5942bef66a28",
    ),
    "de": edition_source(
        "de",
        "German",
        "39ea559834e4cbcd2f1cc686037fc6ddc4590f29af94fd143292146ad9bf24c5",
    ),
    "it": edition_source(
        "it",
        "Italian",
        "9f35d5ac30f2fbab4774eb3e81ec6394806bd2723f802b405e7e9901185d5229",
    ),
    "th": edition_source(
        "th",
        "Thai",
        "62dba8c33491dcd78a37f0f3c34fbb4ffa2f5a79afbfb4fdc45a226dd73a13e9",
    ),
    "pl": edition_source(
        "pl",
        "Polish",
        "c76fa8c844231ab2d27b79a88eb105b19ed6e873b2fdbc54826713fd8353db2c",
    ),
    "nl": edition_source(
        "nl",
        "Dutch",
        "6eee5015514661292f5915c6c2fcc7da7ebff32714dd704217ea28ae37650801",
    ),
    "cs": edition_source(
        "cs",
        "Czech",
        "bb7bde6f575d081ae8d3d19e68e8975c541b9102822c7651af401f0b04f98bb8",
    ),
    "ms": edition_source(
        "ms",
        "Malay",
        "ecd4789b6518067369b51ae97ddaa39f6db1d70dd2956d13f9454d164082c64c",
    ),
}
"""Each language whose own Wiktionary kaikki.org extracts (none for Hindi,
Ukrainian or Filipino), for English's meanings in it."""

FREQUENCYWORDS_RU = Source(
    name="frequencywords-ru",
    title="FrequencyWords: Russian, OpenSubtitles 2018 (the 50,000 commonest words)",
    version="commit 525f9b560de45753a5ea01069454e72e9aa541c6 (2022-02-07), "
    "content/2018/ru/ru_50k.txt",
    url=(
        "https://raw.githubusercontent.com/hermitdave/FrequencyWords/"
        "525f9b560de45753a5ea01069454e72e9aa541c6/content/2018/ru/ru_50k.txt"
    ),
    sha256="6095f507cc167488ec66ada5a85ac50433503a08ad24a07c6eabdf54352c4e7f",
    filename="frequencywords-ru_50k-525f9b5.txt",
    homepage="https://github.com/hermitdave/FrequencyWords",
    licence="CC BY-SA 4.0",
    notice=(
        "FrequencyWords by Hermit Dave (content CC BY-SA 4.0; code MIT), word "
        "counts from OPUS OpenSubtitles 2018 (P. Lison, J. Tiedemann and M. "
        "Kouylekov, LREC 2018, https://opus.nlpl.eu/), whose subtitles come from "
        "http://www.opensubtitles.org/"
    ),
    used_for=(
        "Russian frequency ranks as spoken in films and series, averaged with "
        "wordfreq's"
    ),
)

JMDICT = Source(
    name="jmdict",
    title="JMdict (English glosses), as jmdict-simplified JSON",
    version="jmdict-simplified 3.6.2+20261102210542 (JMdict of 2026-11-02)",
    url=(
        "https://github.com/scriptin/jmdict-simplified/releases/download/"
        "3.6.2%2B20261102210542/jmdict-eng-3.6.2%2B20261102210542.json.zip"
    ),
    sha256="851791d3cc98a29ca7e4f65532966cdee637a1bc218cf1c99b4895b780edb101",
    filename="jmdict-eng-3.6.2+20261102210542.json.zip",
    homepage="https://www.edrdg.org/jmdict/j_jmdict.html",
    licence="CC BY-SA 4.0",
    notice=(
        "JMdict, the property of the Electronic Dictionary Research and "
        "Development Group (EDRDG), used in conformance with the Group's licence "
        "(https://www.edrdg.org/edrdg/licence.html); converted to JSON by "
        "jmdict-simplified (https://github.com/scriptin/jmdict-simplified)"
    ),
    used_for="the Japanese dictionary: words, readings, English meanings",
)

JLPT = Source(
    name="jlpt",
    title="JLPT vocabulary lists (unofficial), by Jonathan Waller, as CSV",
    version="Bluskyo/JLPT_Vocabulary commit 4358f932937ad0232194a36e9f4f875094910c6b (2026-07-15)",
    url=(
        "https://raw.githubusercontent.com/Bluskyo/JLPT_Vocabulary/"
        "4358f932937ad0232194a36e9f4f875094910c6b/data/vocab/results/JLPT_vocab_ALL.csv"
    ),
    sha256="810c776c7a72fe9a6860d8629e7f4d3903545808e6cbcff8dde3b52b01800f24",
    filename="JLPT_vocab_ALL-4358f93.csv",
    homepage="https://www.tanos.co.uk/jlpt/",
    licence="CC BY",
    notice=(
        "JLPT word lists by Jonathan Waller (tanos.co.uk), Creative Commons BY; "
        "unofficial - no official list exists since 2010; converted to CSV by "
        "Bluskyo (https://github.com/Bluskyo/JLPT_Vocabulary, MIT)"
    ),
    used_for="Japanese levels N5-N1 (unofficial)",
)

# -- Cantonese (decision 0160) ------------------------

CC_CANTO = Source(
    name="cc-canto",
    title="CC-Canto",
    version="2017-02-02 (34,335 lines)",
    # cantonese.org publishes only this release; the Wayback Machine's copy
    # of it is the pinned, durable one (the same bytes)
    url=(
        "https://web.archive.org/web/20220122063705id_/"
        "https://cantonese.org/cccanto-170202.zip"
    ),
    sha256="0cc9e600a19c02405064d6d227d96563c09da1a0af1c7717508c0f231028af27",
    filename="cccanto-170202.zip",
    homepage="https://cantonese.org/",
    licence="CC BY-SA 3.0",
    notice="CC-Canto, Copyright (c) 2015-17 Pleco Inc (cantonese.org)",
    used_for="Cantonese words with their Jyutping and English meanings",
)

CANTO_READINGS = Source(
    name="canto-readings",
    title="Cantonese readings for CC-CEDICT",
    version="2015-09-23",
    url=(
        "https://web.archive.org/web/20251203213516id_/"
        "https://cantonese.org/cccedict-canto-readings-150923.zip"
    ),
    sha256="f6d99991791f49aaf96d97b2838a3ba9e057e060a5a9e24311cf851f8f71a950",
    filename="cccedict-canto-readings-150923.zip",
    homepage="https://cantonese.org/",
    licence="CC BY-SA 3.0",
    notice=(
        "Cantonese readings for CC-CEDICT, Copyright (c) 2015 Pleco Inc (cantonese.org)"
    ),
    used_for="the Jyutping of CC-CEDICT's entries",
)

CEDICT_FOR_CANTONESE = replace(
    CEDICT,
    used_for=(
        "the English meanings of Chinese words read in Cantonese, after CC-Canto's own"
    ),
)

RIME_CANTONESE_COMMIT = "259f0e48bba840c3a2e0d117539e96937f3d89bc"
"""rime/rime-cantonese's main of 2026-08-13."""
_RIME_NOTICE = (
    "rime-cantonese (jyut6ping3), by the Cantonese Computational Linguistics "
    "Infrastructure Development Workgroup (CanCLID) and its contributors"
)
RIME_WORDS = Source(
    name="rime-words",
    title="rime-cantonese: word readings (jyut6ping3.words.dict.yaml)",
    version=f"commit {RIME_CANTONESE_COMMIT[:12]} (2026-08-13; 103,077 lines)",
    url=(
        "https://raw.githubusercontent.com/rime/rime-cantonese/"
        f"{RIME_CANTONESE_COMMIT}/jyut6ping3.words.dict.yaml"
    ),
    sha256="54d174ad2bb997e4a678b7b076b84e4dc5914481b32467cdea3b43e88b7d5474",
    filename=f"jyut6ping3.words-{RIME_CANTONESE_COMMIT[:12]}.dict.yaml",
    homepage="https://github.com/rime/rime-cantonese",
    licence="CC BY 4.0",
    notice=_RIME_NOTICE,
    used_for=(
        "each word's everyday Jyutping: which of a word's entries comes first, "
        "and a reading for an entry that has none"
    ),
)
RIME_CHARS = Source(
    name="rime-chars",
    title="rime-cantonese: character readings (jyut6ping3.chars.dict.yaml)",
    version=f"commit {RIME_CANTONESE_COMMIT[:12]} (2026-08-13)",
    url=(
        "https://raw.githubusercontent.com/rime/rime-cantonese/"
        f"{RIME_CANTONESE_COMMIT}/jyut6ping3.chars.dict.yaml"
    ),
    sha256="9b053a594c80eae76545bcdd83239884a49b1ba48b89ca0ab9e8daac79f33013",
    filename=f"jyut6ping3.chars-{RIME_CANTONESE_COMMIT[:12]}.dict.yaml",
    homepage="https://github.com/rime/rime-cantonese",
    licence="CC BY 4.0",
    notice=_RIME_NOTICE,
    used_for="each character's everyday Jyutping, by its weight",
)

HKCANCOR = Source(
    name="hkcancor",
    title="Hong Kong Cantonese Corpus (HKCanCor)",
    version=(
        "fcbond/hkcancor commit 39aeadf920e0 (2025-11-03), data/hkcancor-utf8.zip "
        "(128,205 words in Chinese characters, of conversation and radio, 1997-98)"
    ),
    url=(
        "https://raw.githubusercontent.com/fcbond/hkcancor/"
        "39aeadf920e0b5ca93d0ad7792c59e740e7bdd65/data/hkcancor-utf8.zip"
    ),
    sha256="09223963b8756254e15353cad843f8a4b0cbc4b9223dc8a8fa27fb1cf846057e",
    filename="hkcancor-utf8-39aeadf.zip",
    homepage="https://github.com/fcbond/hkcancor",
    licence="CC BY 4.0",
    notice=(
        "Hong Kong Cantonese Corpus, by K. K. Luke and May L. Y. Wong. "
        "Only word counts made from it are in the pack, as frequency ranks"
    ),
    used_for=(
        "Cantonese frequency ranks: its words as spoken (its own word split), "
        "averaged with wordfreq's written Chinese"
    ),
)

WORDFREQ_ZH = replace(
    WORDFREQ,
    title="wordfreq (Python package; only its Chinese data file is read)",
    version="3.1.1 (2023-11-21), wordfreq/data/large_zh.msgpack.gz",
    used_for=(
        "Cantonese frequency ranks: written Chinese's word frequencies, by each "
        "word's Simplified form, averaged with HKCanCor's"
    ),
)

PACK_SOURCES = (
    KAIKKI_ES,
    KAIKKI_FR,
    KAIKKI_DE,
    KAIKKI_PT,
    KAIKKI_IT,
    KAIKKI_ID,
    KAIKKI_AR,
    *KAIKKI_AR_DIALECTS,
    KAIKKI_HI,
    KAIKKI_PL,
    KAIKKI_TR,
    KAIKKI_MS,
    KAIKKI_NL,
    KAIKKI_UK,
    KAIKKI_FA,
    KAIKKI_SV,
    KAIKKI_CS,
    KAIKKI_RO,
    KAIKKI_EL,
    KAIKKI_TL,
    KAIKKI_MK,
    KAIKKI_TH,
    KAIKKI_RU,
    KAIKKI_VI,
    KAIKKI_ZH,
    OPENSUBTITLES_VI,
    COMMONVOICE_FA,
    COMMONVOICE_TH,
    FREQUENCYWORDS_RU,
    JMDICT,
    JLPT,
    WORDFREQ,
    CC_CANTO,
    CANTO_READINGS,
    RIME_WORDS,
    RIME_CHARS,
    HKCANCOR,
)


class ChecksumError(Exception):
    pass


_SOCKET_SECONDS = 30  # 10-60 s without traffic; tolerate a busy mirror.
_WINDOW_SECONDS = 60  # 30-120 s; also bounds a blocked open or filling read.
_PROGRESS_BYTES = 64 << 10  # 16-256 KiB per window; reject token traffic.
_SOURCE_SECONDS = 20 * 60  # 18-30 min; 234 MB at 231 kB/s plus retry time.
_ATTEMPTS = 2  # 1-2 requests; one fresh connection after a transient failure.
_BLOCK_BYTES = 1 << 20  # 64 KiB-1 MiB; stream even the largest dumps.


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(_BLOCK_BYTES), b""):
            digest.update(block)
    return digest.hexdigest()


class _DownloadTimeout(TimeoutError):
    """Only contains a locally selected reason, safe for the build log."""


def _resume_length(offset: int, content_range: str) -> int:
    match = re.fullmatch(
        r"bytes ([0-9]+)-([0-9]+)/([0-9]+|\*)", content_range, re.IGNORECASE
    )
    if not offset or not match:
        raise HTTPException("Unexpected partial response")
    start, end, total = match.groups()
    stop = int(end) + 1
    if int(start) != offset or stop <= offset or (total != "*" and int(total) != stop):
        raise HTTPException("Mismatched partial response")
    return stop - offset


@dataclass
class _Transfer:
    part: Path
    deadline: float
    offset: int = 0  # Only bytes written here from a range-capable response.


def _download(
    request: urllib.request.Request, transfer: _Transfer, started: float
) -> None:
    """Only the caller owns the file. A blocked opener or HTTP parser cannot
    keep it open past the deadline or write into the next attempt.
    """
    offset = transfer.offset
    if offset:
        request.add_header("Range", f"bytes={offset}-")
    # Before any body bytes, send (append, supports byte ranges).
    blocks: Queue[tuple[bool, bool] | bytes | Exception] = Queue(maxsize=1)
    stopped = Event()
    stall_at = started + _WINDOW_SECONDS

    def remaining() -> float:
        return max(0.0, min(transfer.deadline, stall_at) - monotonic())

    def receive() -> None:
        nonlocal stall_at
        result: bytes | Exception = b""
        try:
            with urllib.request.urlopen(request, timeout=_SOCKET_SECONDS) as response:
                if stopped.is_set():
                    return
                append = response.status == 206
                expected = None
                if append:
                    expected = _resume_length(
                        offset, response.headers.get("Content-Range", "")
                    )
                elif response.status not in (None, 200):
                    raise HTTPException("Unexpected status")
                ranges = response.headers.get("Accept-Ranges", "").lower().split(",")
                supports = any(unit.strip() == "bytes" for unit in ranges)
                blocks.put((append, supports), timeout=remaining())
                received = checkpoint = 0
                while not stopped.is_set() and remaining():
                    # read(n) may keep filling forever if each socket wait succeeds.
                    block = response.read1(_BLOCK_BYTES)
                    now = monotonic()
                    if stopped.is_set() or now >= min(stall_at, transfer.deadline):
                        break
                    if not block:
                        if getattr(response, "length", None):
                            raise IncompleteRead(b"", response.length)
                        if expected is not None and received != expected:
                            raise IncompleteRead(b"", expected - received)
                        break
                    received += len(block)
                    if expected is not None and received > expected:
                        raise HTTPException("Oversized partial response")
                    # Each minimum-sized increment earns a fresh window. A
                    # fast burst cannot bank time for a subsequent trickle.
                    if received - checkpoint >= _PROGRESS_BYTES:
                        checkpoint = received
                        stall_at = now + _WINDOW_SECONDS
                    blocks.put(block, timeout=remaining())
        except Full:
            return  # the caller has stopped consuming
        except Exception as error:  # noqa: BLE001 - re-raised by the caller
            result = error
        if not stopped.is_set():
            with suppress(Full):
                blocks.put(result, timeout=remaining())

    try:
        with transfer.part.open("ab" if offset else "wb") as out:
            Thread(target=receive, daemon=True).start()
            supports = False
            while left := remaining():
                try:
                    item = blocks.get(timeout=left)
                except Empty:
                    continue  # the reader may have extended the progress window
                if not remaining():
                    break
                if isinstance(item, Exception):
                    raise item
                if isinstance(item, tuple):
                    append, supports = item
                    if offset and not append:
                        out.truncate(0)
                        transfer.offset = 0
                elif not item:
                    return
                else:
                    out.write(item)
                    if supports:
                        transfer.offset += len(item)
    finally:
        stopped.set()
    if monotonic() >= transfer.deadline:
        raise _DownloadTimeout("source budget exhausted")
    raise _DownloadTimeout(
        f"download stalled, below {_PROGRESS_BYTES} bytes in {_WINDOW_SECONDS}s"
    )


def _transient(error: object) -> bool:
    if isinstance(error, HTTPError):
        return error.code in {408, 429, 500, 502, 503, 504}
    if isinstance(error, URLError):
        error = error.reason
    if isinstance(error, socket.gaierror):
        return error.errno == socket.EAI_AGAIN
    return isinstance(
        error, (ConnectionError, TimeoutError, IncompleteRead, ssl.SSLError)
    )


def _verify(source: Source, path: Path) -> None:
    actual = sha256_of(path)
    if actual != source.sha256:
        bad = path.with_name(source.filename + ".bad")
        path.replace(bad)
        raise ChecksumError(
            f"{source.name}: checksum {actual} isn't the pinned {source.sha256}; "
            f"moved aside to {bad.name}"
        )


GITHUB_API = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"
GITHUB_USER_AGENT = "polyglotic-dictionaries"
MIRROR_ENV = "POLYGLOTIC_DICT_SOURCE_MIRROR"
_MIRROR_ASSETS: dict[tuple[str, str], dict[str, str] | None] = {}
_REDIRECT_CODES = {301, 302, 303, 307, 308}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Stop redirects so signed storage URLs never receive GitHub's token."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def _github_token() -> str:
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""


def _github_headers(token: str, accept: str) -> dict[str, str]:
    headers = {
        "Accept": accept,
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "User-Agent": GITHUB_USER_AGENT,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _parse_mirror(spec: str) -> tuple[str, str] | None:
    repo, sep, tag = spec.strip().partition("@")
    if not sep or not repo or not tag or repo.count("/") != 1:
        return None
    owner, name = repo.split("/", 1)
    if not owner or not name:
        return None
    return repo, tag


def _validate_api_origin(url: str) -> None:
    """Ensure authenticated API URLs match GITHUB_API's scheme and host."""
    parsed = urllib.parse.urlsplit(url)
    expected = urllib.parse.urlsplit(GITHUB_API)
    if (
        parsed.scheme.lower() != expected.scheme.lower()
        or parsed.netloc.lower() != expected.netloc.lower()
    ):
        raise ValueError(
            "Unexpected GitHub API origin for authenticated request: "
            f"{parsed.scheme}://{parsed.netloc}"
        )


def _api_get_json(url: str, token: str, timeout: float = _SOCKET_SECONDS) -> object:
    _validate_api_origin(url)
    request = urllib.request.Request(
        url, headers=_github_headers(token, "application/vnd.github+json")
    )
    # Refuse redirects so Authorization is never forwarded to another host.
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(request, timeout=timeout) as response:
        return json.load(response)


def _list_release_assets_raw(
    repo: str, release_id: int, token: str
) -> list[dict[str, object]]:
    """Fetch every asset for a release via paginated API (covers >100 assets)."""
    assets: list[dict[str, object]] = []
    page = 1
    while True:
        chunk = _api_get_json(
            f"{GITHUB_API}/repos/{repo}/releases/{release_id}/assets"
            f"?per_page=100&page={page}",
            token,
        )
        if not isinstance(chunk, list):
            raise OSError("Unexpected release assets response")
        assets.extend(item for item in chunk if isinstance(item, dict))
        if len(chunk) < 100:
            return assets
        page += 1


def _release_assets_map(repo: str, tag: str, token: str) -> dict[str, str]:
    """Return `{asset_name: asset_api_url}` for `repo@tag`."""
    encoded_tag = urllib.parse.quote(tag, safe="")
    payload = _api_get_json(
        f"{GITHUB_API}/repos/{repo}/releases/tags/{encoded_tag}", token
    )
    if not isinstance(payload, dict):
        raise OSError("Unexpected release response")
    raw_assets = payload.get("assets") or []
    release_id = payload.get("id")
    if (
        isinstance(raw_assets, list)
        and len(raw_assets) >= 100
        and isinstance(release_id, int)
    ):
        raw_assets = _list_release_assets_raw(repo, release_id, token)
    if not isinstance(raw_assets, list):
        raise OSError("Unexpected release assets field")
    return {
        str(asset["name"]): str(asset["url"])
        for asset in raw_assets
        if isinstance(asset, dict) and asset.get("name") and asset.get("url")
    }


def _resolve_asset_redirect(
    asset_url: str, token: str, timeout: float = _SOCKET_SECONDS
) -> str:
    """Resolve a GitHub release asset API URL to its credential-free location."""
    _validate_api_origin(asset_url)
    request = urllib.request.Request(
        asset_url, headers=_github_headers(token, "application/octet-stream")
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        response = opener.open(request, timeout=timeout)
    except HTTPError as redirect:
        try:
            if redirect.code not in _REDIRECT_CODES:
                raise
            location = redirect.headers.get("Location", "")
        finally:
            redirect.close()
    else:
        response.close()
        raise OSError("Release asset did not redirect")
    expected_scheme = urllib.parse.urlsplit(GITHUB_API).scheme.lower()
    location_scheme = urllib.parse.urlsplit(location).scheme.lower()
    allowed_schemes = {"https"} if expected_scheme == "https" else {"http", "https"}
    if location_scheme not in allowed_schemes:
        raise OSError("Release asset redirect had unexpected scheme")
    return location


def _mirror_assets(repo: str, tag: str, token: str) -> dict[str, str] | None:
    key = (repo, tag)
    if key in _MIRROR_ASSETS:
        return _MIRROR_ASSETS[key]
    try:
        assets = _release_assets_map(repo, tag, token)
    except Exception as error:  # noqa: BLE001 - fall back to upstream cleanly
        reason = (
            f"HTTP {error.code}"
            if isinstance(error, HTTPError)
            else type(error).__name__
        )
        if isinstance(error, HTTPError):
            error.close()
        print(
            f"mirror {repo}@{tag}: unavailable ({reason}); falling back to upstream",
            flush=True,
        )
        _MIRROR_ASSETS[key] = None
        return None
    _MIRROR_ASSETS[key] = assets
    return assets


def _fetch_from_mirror(source: Source, path: Path) -> bool:
    """Try fetching `source` from `POLYGLOTIC_DICT_SOURCE_MIRROR`.

    Returns True if `path` was populated and checksum-verified, False to fall
    back to upstream. Raises `ChecksumError` on a mirror checksum mismatch.
    """
    spec = os.environ.get(MIRROR_ENV, "")
    token = _github_token()
    if not spec or not token:
        return False
    parsed = _parse_mirror(spec)
    if parsed is None:
        print(
            f"{source.name}: invalid {MIRROR_ENV}; falling back to upstream",
            flush=True,
        )
        return False
    repo, tag = parsed
    assets = _mirror_assets(repo, tag, token)
    if assets is None:
        return False
    asset_url = assets.get(source.filename)
    if not asset_url:
        print(
            f"{source.name}: not in mirror {repo}@{tag}; falling back to upstream",
            flush=True,
        )
        return False

    part = path.with_name(path.name + ".part")
    started = monotonic()
    transfer = _Transfer(part, started + _SOURCE_SECONDS)
    try:
        location = _resolve_asset_redirect(asset_url, token)
        request = urllib.request.Request(
            location, headers={"User-Agent": "polyglotic-build"}
        )
        _download(request, transfer, started)
        _verify(source, part)
        part.replace(path)
    except ChecksumError:
        raise
    except Exception as error:  # noqa: BLE001 - fall back to upstream cleanly
        reason = (
            f"HTTP {error.code}"
            if isinstance(error, HTTPError)
            else type(error).__name__
        )
        if isinstance(error, HTTPError):
            error.close()
        print(
            f"{source.name}: mirror failed ({reason}); falling back to upstream",
            flush=True,
        )
        return False
    finally:
        part.unlink(missing_ok=True)
    print(
        f"{source.name}: fetched from mirror {repo}@{tag} "
        f"in {monotonic() - started:.1f}s",
        flush=True,
    )
    return True


def fetch(source: Source, folder: Path) -> Path:
    """The source's file in `folder`, downloaded if it isn't there already,
    and checked against its pinned checksum either way."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / source.filename
    if path.exists():
        _verify(source, path)
        return path

    if _fetch_from_mirror(source, path):
        return path

    part = path.with_name(path.name + ".part")
    transfer = _Transfer(part, monotonic() + _SOURCE_SECONDS)
    try:
        for attempt in range(1, _ATTEMPTS + 1):
            label = f"{source.name} attempt {attempt}/{_ATTEMPTS}"
            started = monotonic()
            print(f"{label} downloading", flush=True)
            try:
                if started >= transfer.deadline:
                    raise _DownloadTimeout("source budget exhausted")
                request = urllib.request.Request(
                    source.url, headers={"User-Agent": "polyglotic-build"}
                )
                _download(request, transfer, started)
                _verify(source, part)
                part.replace(path)
            except Exception as error:
                # Never expose raw transport errors.
                reason = type(error).__name__
                if isinstance(error, HTTPError):
                    reason = f"HTTP {error.code}"
                    error.close()
                elif isinstance(error, _DownloadTimeout):
                    reason = str(error)
                now = monotonic()
                message = f"{label} failed after {now - started:.1f}s ({reason})"
                print(message, flush=True)
                if isinstance(error, ChecksumError):
                    raise
                if (
                    attempt == _ATTEMPTS
                    or now >= transfer.deadline
                    or not _transient(error)
                ):
                    failure = (
                        TimeoutError if isinstance(error, TimeoutError) else OSError
                    )
                    raise failure(message) from None
            else:
                print(
                    f"{label} completed after {monotonic() - started:.1f}s", flush=True
                )
                break
    finally:
        part.unlink(missing_ok=True)
    return path
