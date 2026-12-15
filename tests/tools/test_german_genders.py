"""Deterministic German grammatical gender extraction from Kaikki JSONL."""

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
    word: str,
    pos: str,
    *senses: dict[str, object],
    head_templates: list[dict[str, object]] | None = None,
    forms: list[dict[str, object]] | None = None,
    etymology_number: int | None = None,
) -> str:
    obj: dict[str, object] = {
        "word": word,
        "pos": pos,
        "lang_code": "de",
        "senses": list(senses),
    }
    if head_templates is not None:
        obj["head_templates"] = head_templates
    if forms is not None:
        obj["forms"] = forms
    if etymology_number is not None:
        obj["etymology_number"] = etymology_number
    return json.dumps(obj, ensure_ascii=False)


def _ht(expansion: str, *, name: str = "de-noun") -> list[dict[str, object]]:
    return [{"name": name, "args": {}, "expansion": expansion}]


def test_extracts_german_noun_genders_and_ignores_non_nouns_and_forms() -> None:
    lines = [
        _line(
            "Hund",
            "noun",
            {"glosses": ["dog, hound"], "tags": ["masculine", "strong"]},
            head_templates=_ht(
                "Hund m (strong, genitive Hundes, plural Hunde, diminutive Hündchen n)"
            ),
        ),
        _line(
            "Katze",
            "noun",
            {"glosses": ["cat"], "tags": ["feminine"]},
            head_templates=_ht(
                "Katze f (genitive Katze, plural Katzen, masculine Kater)"
            ),
        ),
        _line(
            "Haus",
            "noun",
            {"glosses": ["house"], "tags": ["neuter", "strong"]},
            head_templates=_ht("Haus n (strong, genitive Hauses, plural Häuser)"),
        ),
        _line(
            "Haus",
            "name",
            {
                "glosses": ["a municipality in Austria"],
                "tags": ["neuter", "proper-noun"],
            },
            head_templates=_ht("Haus n (proper noun)", name="de-proper noun"),
        ),
        _line(
            "Mädchen",
            "noun",
            {"glosses": ["girl"], "tags": ["neuter", "strong"]},
            head_templates=_ht(
                "Mädchen n (strong, genitive Mädchens, plural Mädchen or (uncommon) Mädchens)"
            ),
        ),
        _line(
            "See",
            "noun",
            {"glosses": ["lake"], "tags": ["masculine", "mixed"]},
            head_templates=_ht("See m (mixed, genitive Sees, plural Seen)"),
            etymology_number=1,
        ),
        _line(
            "See",
            "noun",
            {"glosses": ["sea, ocean"], "tags": ["feminine"]},
            head_templates=_ht("See f (genitive See, plural Seen)"),
            etymology_number=2,
        ),
        _line(
            "Joghurt",
            "noun",
            {
                "glosses": ["yogurt"],
                "tags": ["Austria", "Germany", "feminine", "masculine", "neuter"],
            },
            head_templates=[
                {
                    "name": "de-noun",
                    "args": {},
                    "expansion": "Joghurt (Germany) m or (Austria) n (strong)",
                },
                {"name": "de-noun", "args": {}, "expansion": "Joghurt (rare) f"},
            ],
        ),
        _line(
            "Daten",
            "noun",
            {"glosses": ["data"], "tags": ["neuter", "plural", "plural-only"]},
            head_templates=_ht("Daten n pl (plural only)"),
        ),
        _line(
            "Apfel",
            "noun",
            {"glosses": ["apple"], "tags": ["masculine", "strong"]},
            {
                "glosses": ["breasts"],
                "tags": ["masculine", "plural", "plural-only", "poetic"],
            },
            head_templates=_ht("Apfel m (strong, genitive Apfels, plural Äpfel)"),
        ),
        _line(
            "Treppenwitz",
            "noun",
            {"glosses": ["ironic coincidence"], "tags": ["common", "masculine"]},
            head_templates=_ht("Treppenwitz m (strong)"),
        ),
        _line(
            "Pampa",
            "noun",
            {"glosses": ["middle of nowhere"], "tags": ["definite", "usually"]},
            head_templates=_ht("die Pampa f (usually definite)"),
        ),
        _line(
            "Hunde",
            "noun",
            {
                "glosses": ["nominative/accusative/genitive plural of Hund"],
                "tags": ["accusative", "form-of", "masculine", "plural"],
                "form_of": [{"word": "Hund"}],
            },
            head_templates=_ht("Hunde m", name="head"),
        ),
        _line(
            "laufen",
            "verb",
            {"glosses": ["to run"], "tags": ["intransitive", "strong"]},
            forms=[{"form": "läuft", "tags": ["present", "singular", "third-person"]}],
        ),
        _line(
            "vertreten",
            "verb",
            {"glosses": ["to substitute"], "tags": ["common", "strong"]},
        ),
        _line(
            "weiblich",
            "adj",
            {"glosses": ["female"], "tags": ["feminine", "not-comparable"]},
            forms=[
                {"form": "weiblicher", "tags": ["masculine", "nominative", "singular"]}
            ],
        ),
    ]
    lang = kaikki.read_language(
        kaikki.lines_of(lines, "de"),
        noun_genders=packs.GERMAN_GENDERS,
    )
    by_key = {e.key: e.genders for e in lang.entries}
    assert by_key["Hund|noun|"] == (Gender.MASCULINE,)
    assert by_key["Katze|noun|"] == (Gender.FEMININE,)
    assert by_key["Haus|noun|"] == (Gender.NEUTER,)
    assert by_key["Haus|name|"] == ()
    assert by_key["Mädchen|noun|"] == (Gender.NEUTER,)
    assert by_key["See|noun|1"] == (Gender.MASCULINE,)
    assert by_key["See|noun|2"] == (Gender.FEMININE,)
    assert by_key["Joghurt|noun|"] == (
        Gender.MASCULINE,
        Gender.FEMININE,
        Gender.NEUTER,
    )
    assert by_key["Daten|noun|"] == (Gender.PLURAL_ONLY,)
    assert by_key["Apfel|noun|"] == (Gender.MASCULINE,)
    assert by_key["Treppenwitz|noun|"] == (Gender.MASCULINE,)
    assert by_key["Pampa|noun|"] == (Gender.FEMININE,)
    assert "Hunde|noun|" not in by_key
    assert by_key["laufen|verb|"] == ()
    assert by_key["vertreten|verb|"] == ()
    assert by_key["weiblich|adj|"] == ()


def test_german_pack_build_writes_and_reads_entry_genders(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.setattr(packs, "REGISTRY", tmp_path / "registry")
    (tmp_path / "registry").mkdir()
    monkeypatch.setattr(coverage, "PROBE", tmp_path)
    (tmp_path / "de.txt").write_text("Der Hund und die Katze.", encoding="utf-8")

    lines = [
        _line(
            "Hund",
            "noun",
            {"glosses": ["dog"], "tags": ["masculine"]},
            head_templates=_ht("Hund m (strong)"),
        ),
        _line(
            "Katze",
            "noun",
            {"glosses": ["cat"], "tags": ["feminine"]},
            head_templates=_ht("Katze f"),
        ),
        _line(
            "Haus",
            "noun",
            {"glosses": ["house"], "tags": ["neuter"]},
            head_templates=_ht("Haus n (strong)"),
        ),
        _line(
            "Eltern",
            "noun",
            {"glosses": ["parents"], "tags": ["plural", "plural-only"]},
            head_templates=_ht("Eltern pl (plural only)"),
        ),
        _line(
            "laufen",
            "verb",
            {"glosses": ["to run"], "tags": ["strong"]},
        ),
    ]
    kaikki_path = tmp_path / "de.jsonl.gz"
    kaikki_path.write_bytes(gzip.compress("\n".join(lines).encode("utf-8")))
    wf_path = tmp_path / "wf.whl"
    from tests.tools.test_packs import msgpack

    with zipfile.ZipFile(wf_path, "w") as wheel:
        data = msgpack(
            [
                {"format": "cB", "version": 1},
                *([[]] * 100),
                ["hund", "katze", "haus", "eltern", "laufen"],
            ]
        )
        wheel.writestr("wordfreq/data/small_de.msgpack.gz", gzip.compress(data))
    out = tmp_path / "out"
    out.mkdir()
    stats = packs.build(
        packs.PACKS["de"],
        {"kaikki-de": kaikki_path, "wordfreq": wf_path},
        out,
    )
    assert stats["entries with gender"] == 4
    file = SqliteDictionary(out / "wiktde.sqlite")
    try:
        assert file.records("Hund")[0].genders == (Gender.MASCULINE,)
        assert file.records("Katze")[0].genders == (Gender.FEMININE,)
        assert file.records("Haus")[0].genders == (Gender.NEUTER,)
        assert file.records("Eltern")[0].genders == (Gender.PLURAL_ONLY,)
        assert file.records("laufen")[0].genders == ()
    finally:
        file.close()


def test_sense_tag_fallback_and_plural_only_scoping() -> None:
    lines = [
        # No head_templates: falls back to sense tags
        _line(
            "Geist",
            "noun",
            {"glosses": ["spirit"], "tags": ["masculine"]},
        ),
        _line(
            "Leute",
            "noun",
            {"glosses": ["people"], "tags": ["plural", "plural-only"]},
        ),
        # Parenthetical note containing "plural only" must not mark masculine noun plural-only
        _line(
            "Fall",
            "noun",
            {"glosses": ["case"], "tags": ["masculine"]},
            head_templates=_ht("Fall m (used as plural only in idioms, plural Fälle)"),
        ),
    ]
    lang = kaikki.read_language(
        kaikki.lines_of(lines, "de"),
        noun_genders=packs.GERMAN_GENDERS,
    )
    by_key = {e.key: e.genders for e in lang.entries}
    assert by_key["Geist|noun|"] == (Gender.MASCULINE,)
    assert by_key["Leute|noun|"] == (Gender.PLURAL_ONLY,)
    assert by_key["Fall|noun|"] == (Gender.MASCULINE,)
