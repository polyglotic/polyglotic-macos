"""Deterministic Romance grammatical gender extraction (es, fr, pt, it)."""

from __future__ import annotations

import gzip
import json
import zipfile
from pathlib import Path

from pytest import MonkeyPatch
from tools.dictionaries import coverage, kaikki, packs

from polyglotic_desktop.adapters.sqlite_dictionary import SqliteDictionary
from polyglotic_desktop.ports.dictionary import Gender


def _line(
    lang_code: str,
    word: str,
    pos: str,
    *senses: dict[str, object],
    head_templates: list[dict[str, object]] | None = None,
) -> str:
    obj: dict[str, object] = {
        "word": word,
        "pos": pos,
        "lang_code": lang_code,
        "senses": list(senses),
    }
    if head_templates is not None:
        obj["head_templates"] = head_templates
    return json.dumps(obj, ensure_ascii=False)


def _ht(name: str, expansion: str) -> list[dict[str, object]]:
    return [{"name": name, "args": {}, "expansion": expansion}]


def test_extracts_romance_noun_genders_preserving_plural_gender() -> None:
    lines = [
        _line(
            "es",
            "libro",
            "noun",
            {"glosses": ["book"], "tags": ["masculine"]},
            head_templates=_ht("es-noun", "libro m (plural libros)"),
        ),
        _line(
            "es",
            "casa",
            "noun",
            {"glosses": ["house"], "tags": ["feminine"]},
            head_templates=_ht("es-noun", "casa f (plural casas)"),
        ),
        _line(
            "es",
            "artista",
            "noun",
            {"glosses": ["artist"], "tags": ["feminine", "masculine"]},
            head_templates=_ht("es-noun", "artista m or f by sense (plural artistas)"),
        ),
        _line(
            "es",
            "gafas",
            "noun",
            {"glosses": ["glasses"], "tags": ["feminine", "plural", "plural-only"]},
            head_templates=_ht("es-noun", "gafas f pl (plural only)"),
        ),
        _line(
            "es",
            "hablar",
            "verb",
            {"glosses": ["to speak"], "tags": ["intransitive"]},
        ),
        _line(
            "es",
            "Madrid",
            "name",
            {"glosses": ["capital of Spain"], "tags": ["masculine"]},
            head_templates=_ht("es-proper noun", "Madrid m"),
        ),
    ]
    lang = kaikki.read_language(
        kaikki.lines_of(lines, "es"),
        noun_genders=packs.ROMANCE_GENDERS,
        keep_plural_gender=True,
    )
    by_key = {e.key: e.genders for e in lang.entries}
    assert by_key["libro|noun|"] == (Gender.MASCULINE,)
    assert by_key["casa|noun|"] == (Gender.FEMININE,)
    assert by_key["artista|noun|"] == (Gender.MASCULINE, Gender.FEMININE)
    assert by_key["gafas|noun|"] == (Gender.FEMININE, Gender.PLURAL_ONLY)
    assert by_key["hablar|verb|"] == ()
    assert by_key["Madrid|name|"] == ()


def test_romance_packs_wire_genders_for_es_fr_pt_it(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from tests.tools.test_packs import msgpack

    monkeypatch.setattr(packs, "REGISTRY", tmp_path / "registry")
    (tmp_path / "registry").mkdir()
    monkeypatch.setattr(coverage, "PROBE", tmp_path)

    samples = {
        "es": [
            (
                "libro",
                "es-noun",
                "libro m (plural libros)",
                ["masculine"],
                "book",
                (Gender.MASCULINE,),
            ),
            (
                "gafas",
                "es-noun",
                "gafas f pl (plural only)",
                ["feminine", "plural-only"],
                "glasses",
                (Gender.FEMININE, Gender.PLURAL_ONLY),
            ),
        ],
        "fr": [
            (
                "chat",
                "fr-noun",
                "chat m (plural chats)",
                ["masculine"],
                "cat",
                (Gender.MASCULINE,),
            ),
            (
                "lunettes",
                "fr-noun",
                "lunettes f pl (plural only)",
                ["feminine", "plural-only"],
                "glasses",
                (Gender.FEMININE, Gender.PLURAL_ONLY),
            ),
        ],
        "pt": [
            (
                "casa",
                "pt-noun",
                "casa f (plural casas)",
                ["feminine"],
                "house",
                (Gender.FEMININE,),
            ),
            (
                "óculos",
                "pt-noun",
                "óculos m pl (plural only)",
                ["masculine", "plural-only"],
                "glasses",
                (Gender.MASCULINE, Gender.PLURAL_ONLY),
            ),
        ],
        "it": [
            (
                "libro",
                "it-noun",
                "libro m (plural libri)",
                ["masculine"],
                "book",
                (Gender.MASCULINE,),
            ),
            (
                "caramba",
                "it-noun",
                "caramba m (plural only)",
                ["masculine", "plural-only"],
                "exclamation",
                (Gender.MASCULINE, Gender.PLURAL_ONLY),
            ),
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
                {"glosses": [gloss], "tags": tags},
                head_templates=_ht(tmpl, exp),
            )
            for word, tmpl, exp, tags, gloss, _expected in rows
        ]
        kaikki_path = tmp_path / f"{lang}.jsonl.gz"
        kaikki_path.write_bytes(gzip.compress("\n".join(raw_lines).encode("utf-8")))
        sources = {f"kaikki-{lang}": kaikki_path, "wordfreq": wf_path}
        if lang == "es":
            sources["kaikki-zh"] = zh_empty
        stats = packs.build(packs.PACKS[lang], sources, out)
        assert stats["entries with gender"] == len(rows)

        sqlite_file = SqliteDictionary(out / f"wikt{lang}.sqlite")
        try:
            for word, _t, _e, _tags, _g, expected in rows:
                assert sqlite_file.records(word)[0].genders == expected
        finally:
            sqlite_file.close()
