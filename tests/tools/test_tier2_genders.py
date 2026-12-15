"""Tier 2 noun gender extraction tests: nl, sv, pl, hi, ar, uk, cs, ro, el, ru."""

from __future__ import annotations

import gzip
import json
import zipfile
from pathlib import Path

from pytest import MonkeyPatch
from tools.dictionaries import coverage, packs

from polyglotic_desktop.adapters.sqlite_dictionary import SqliteDictionary
from polyglotic_desktop.ports.dictionary import Gender


def _line(
    lang_code: str,
    word: str,
    pos: str,
    gloss: str,
    tags: list[str],
    expansion: str,
    *,
    form_text: str | None = None,
) -> str:
    obj: dict[str, object] = {
        "word": word,
        "pos": pos,
        "lang_code": lang_code,
        "senses": [{"glosses": [gloss], "tags": tags}],
        "head_templates": [{"name": "head", "args": {}, "expansion": expansion}],
    }
    if form_text is not None:
        obj["forms"] = [{"form": form_text, "tags": ["canonical"]}]
    return json.dumps(obj, ensure_ascii=False)


def test_tier2_packs_build_and_read_noun_genders(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from tests.tools.test_packs import msgpack

    monkeypatch.setattr(packs, "REGISTRY", tmp_path / "registry")
    (tmp_path / "registry").mkdir()
    monkeypatch.setattr(coverage, "PROBE", tmp_path)

    samples: dict[str, list[tuple[str, str, list[str], str, tuple[Gender, ...]]]] = {
        "nl": [
            ("huis", "house", ["neuter"], "huis n (plural huizen)", (Gender.NEUTER,)),
            (
                "tafel",
                "table",
                ["feminine", "masculine"],
                "tafel c (plural tafels)",
                (Gender.COMMON,),
            ),
        ],
        "sv": [
            ("bok", "book", ["common"], "bok c", (Gender.COMMON,)),
            ("hus", "house", ["neuter"], "hus n", (Gender.NEUTER,)),
        ],
        "pl": [
            ("kot", "cat", ["masculine"], "kot m anim", (Gender.MASCULINE,)),
            ("okno", "window", ["neuter"], "okno n", (Gender.NEUTER,)),
            (
                "drzwi",
                "door",
                ["plural", "plural-only"],
                "drzwi nv pl (plural only)",
                (Gender.PLURAL_ONLY,),
            ),
        ],
        "hi": [
            ("लड़का", "boy", ["masculine"], "लड़का m", (Gender.MASCULINE,)),
            ("किताब", "book", ["feminine"], "किताब f", (Gender.FEMININE,)),
        ],
        "ar": [
            ("كتاب", "book", ["masculine"], "كِتَاب m (kitāb)", (Gender.MASCULINE,)),
            ("مدرسة", "school", ["feminine"], "مَدْرَسَة f (madrasa)", (Gender.FEMININE,)),
        ],
        "uk": [
            ("кіт", "cat", ["masculine"], "кіт m", (Gender.MASCULINE,)),
            ("книга", "book", ["feminine"], "книга f", (Gender.FEMININE,)),
        ],
        "cs": [
            ("pes", "dog", ["masculine"], "pes m anim", (Gender.MASCULINE,)),
            ("město", "city", ["neuter"], "město n", (Gender.NEUTER,)),
        ],
        "ro": [
            ("casă", "house", ["feminine"], "casă f (plural case)", (Gender.FEMININE,)),
            ("scaun", "chair", ["neuter"], "scaun n (plural scaune)", (Gender.NEUTER,)),
        ],
        "el": [
            ("βιβλίο", "book", ["neuter"], "βιβλίο • (vivlío) n", (Gender.NEUTER,)),
            ("γάτα", "cat", ["feminine"], "γάτα • (gáta) f", (Gender.FEMININE,)),
        ],
        "ru": [
            ("дом", "house", ["masculine"], "дом • (dom) m inan", (Gender.MASCULINE,)),
            (
                "книга",
                "book",
                ["feminine"],
                "кни́га • (kníga) f inan",
                (Gender.FEMININE,),
            ),
            ("окно", "window", ["neuter"], "окно́ • (oknó) n inan", (Gender.NEUTER,)),
        ],
    }

    wf_path = tmp_path / "wf.whl"
    with zipfile.ZipFile(wf_path, "w") as wheel:
        for lang, rows in samples.items():
            data = msgpack(
                [{"format": "cB", "version": 1}, *([[]] * 100), [r[0] for r in rows]]
            )
            wheel.writestr(
                f"wordfreq/data/small_{lang}.msgpack.gz", gzip.compress(data)
            )

    zh_empty = tmp_path / "zh.jsonl.gz"
    zh_empty.write_bytes(gzip.compress(b""))
    fw_ru = tmp_path / "fw_ru.txt"
    fw_ru.write_text("дом 100\nкнига 90\nокно 80\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()

    for lang, rows in samples.items():
        (tmp_path / f"{lang}.txt").write_text(
            " ".join(r[0] for r in rows), encoding="utf-8"
        )
        raw_lines = [
            _line(
                lang,
                word,
                "noun",
                gloss,
                tags,
                exp,
                form_text=exp.split()[0] if lang == "ar" else None,
            )
            for word, gloss, tags, exp, _expected in rows
        ]
        kaikki_path = tmp_path / f"{lang}.jsonl.gz"
        kaikki_path.write_bytes(gzip.compress("\n".join(raw_lines).encode("utf-8")))
        sources = {f"kaikki-{lang}": kaikki_path, "wordfreq": wf_path}
        if lang == "ru":
            sources["kaikki-zh"] = zh_empty
            sources["frequencywords-ru"] = fw_ru
        stats = packs.build(packs.PACKS[lang], sources, out)
        assert stats["entries with gender"] == len(rows)

        sqlite_file = SqliteDictionary(out / f"wikt{lang}.sqlite")
        try:
            for word, _gloss, _tags, _exp, expected in rows:
                assert sqlite_file.records(word)[0].genders == expected, (lang, word)
        finally:
            sqlite_file.close()
