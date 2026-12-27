"""Synthetic and release-only smoke checks for packed shipped dictionaries."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from tools.dictionaries import release, smoke

from polyglotic_desktop.adapters.sqlite_dictionary import write_dictionary
from polyglotic_desktop.ports.dictionary import EntryRecord
from polyglotic_desktop.ports.word_classes import WordClass

pytestmark = pytest.mark.real_fs(
    reason="Writes synthetic SQLite dictionary files and manifests in tmp_path to exercise tools.dictionaries.smoke"
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _synthetic_specs() -> tuple[smoke.DictSpec, ...]:
    return (
        smoke.DictSpec(
            filename="cedict.sqlite",
            kind="zh",
            required_info=(
                ("format", "1"),
                ("dictionary", "cedict"),
                ("ranks", "1"),
            ),
            min_ranked_entries=1,
            min_table_counts=(
                ("entries", 1),
                ("forms", 2),
                ("meaning_words", 1),
            ),
            lookups=(
                smoke.LookupCheck(
                    "学习", expected_headword="学习", require_reading=True
                ),
                smoke.LookupCheck(
                    "學習", expected_headword="学习", require_reading=True
                ),
            ),
        ),
        smoke.DictSpec(
            filename="ecdict.sqlite",
            kind="en",
            required_info=(
                ("format", "1"),
                ("dictionary", "ecdict"),
                ("ranks", "1"),
            ),
            forbidden_info=(("meanings", "en"),),
            min_ranked_entries=2,
            min_table_counts=(
                ("entries", 2),
                ("forms", 2),
                ("lemmas", 1),
                ("form_readings", 1),
                ("sense_classes", 1),
            ),
            lookups=(
                smoke.LookupCheck(
                    "book",
                    expected_headword="book",
                    require_reading=True,
                    require_respelling=True,
                ),
                smoke.LookupCheck(
                    "running",
                    expected_headword="run",
                    require_reading=True,
                    require_respelling=True,
                ),
            ),
        ),
        smoke.DictSpec(
            filename="ecdict-en.sqlite",
            kind="en",
            required_info=(
                ("format", "1"),
                ("dictionary", "ecdict"),
                ("meanings", "en"),
                ("ranks", "1"),
            ),
            min_ranked_entries=2,
            min_table_counts=(
                ("entries", 2),
                ("forms", 2),
                ("lemmas", 1),
                ("sense_classes", 1),
            ),
            lookups=(
                smoke.LookupCheck(
                    "book",
                    expected_headword="book",
                    forbid_han_meanings=True,
                ),
                smoke.LookupCheck(
                    "running",
                    expected_headword="run",
                    forbid_han_meanings=True,
                ),
            ),
        ),
    )


def _write_synthetic_bundle(
    folder: Path,
    *,
    ecdict_en_meanings_flag: str = "en",
    ecdict_en_gloss: str = "a written work",
    credits_text: str = "Sources: CC-CEDICT and ECDICT.\n",
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    zh_entry = EntryRecord(
        entry_id="cedict:1",
        headword="学习",
        traditional="學習",
        reading="xue2 xi2",
        meanings=("to learn; to study",),
        frequency_rank=579,
    )
    write_dictionary(
        folder / "cedict.sqlite",
        {"dictionary": "cedict", "ranks": "1", "ranked_entries": "1"},
        [zh_entry],
        {"学习": ["cedict:1"], "學習": ["cedict:1"]},
        meaning_words={"learn": ["cedict:1"]},
    )

    en_zh_entries = [
        EntryRecord(
            entry_id="ecdict:book",
            headword="book",
            traditional="",
            reading="buk",
            meanings=("n. 书",),
            frequency_rank=247,
            sense_classes=((WordClass.NOUN,),),
        ),
        EntryRecord(
            entry_id="ecdict:run",
            headword="run",
            traditional="",
            reading="rʌn",
            meanings=("v. 跑",),
            frequency_rank=168,
            sense_classes=((WordClass.VERB,),),
        ),
    ]
    write_dictionary(
        folder / "ecdict.sqlite",
        {"dictionary": "ecdict", "ranks": "1", "ranked_entries": "2"},
        en_zh_entries,
        {"book": ["ecdict:book"], "run": ["ecdict:run"]},
        lemmas={"running": "run"},
        form_readings={"book": "BUUK", "running": "RUN-ing"},
    )

    en_en_entries = [
        EntryRecord(
            entry_id="ecdict:book",
            headword="book",
            traditional="",
            reading="buk",
            meanings=(ecdict_en_gloss,),
            frequency_rank=247,
            sense_classes=((WordClass.NOUN,),),
        ),
        EntryRecord(
            entry_id="ecdict:run",
            headword="run",
            traditional="",
            reading="rʌn",
            meanings=("to move fast on foot",),
            frequency_rank=168,
            sense_classes=((WordClass.VERB,),),
        ),
    ]
    write_dictionary(
        folder / "ecdict-en.sqlite",
        {
            "dictionary": "ecdict",
            "meanings": ecdict_en_meanings_flag,
            "ranks": "1",
            "ranked_entries": "2",
        },
        en_en_entries,
        {"book": ["ecdict:book"], "run": ["ecdict:run"]},
        lemmas={"running": "run"},
        form_readings={"book": "BUUK", "running": "RUN-ing"},
    )

    (folder / "CREDITS.md").write_text(credits_text, encoding="utf-8")
    manifest = folder / "published.json"
    manifest.write_text(
        json.dumps(
            {
                "repo": release.DEFAULT_REPO,
                "tag": "dicts-2026-12-26",
                "files": {
                    name: _sha256(folder / name) for name in release.PUBLISHED_FILES
                },
            }
        ),
        encoding="utf-8",
    )
    return manifest


def test_synthetic_bundle_passes_with_and_without_manifest(tmp_path: Path) -> None:
    manifest = _write_synthetic_bundle(tmp_path)
    specs = _synthetic_specs()

    without = smoke.verify_packed_dictionaries(tmp_path, specs=specs)
    assert len(without) == 4
    with_manifest = smoke.verify_packed_dictionaries(
        tmp_path, manifest=manifest, specs=specs
    )
    assert len(with_manifest) == 5
    assert "published.json: ok" in with_manifest[-1]


def test_small_synthetic_bundle_fails_shipped_specs(tmp_path: Path) -> None:
    _write_synthetic_bundle(tmp_path)
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.verify_packed_dictionaries(tmp_path)
    message = str(exc.value)
    assert "cedict.sqlite: ranked_entries 1 < minimum 70000" in message
    assert "cedict.sqlite: table 'entries' has 1 rows < minimum 100000" in message
    assert "ecdict.sqlite: table 'entries' has 2 rows < minimum 45000" in message
    assert (
        "ecdict-en.sqlite: table 'sense_classes' has 2 rows < minimum 70000" in message
    )


def test_missing_and_empty_files_fail_clearly(tmp_path: Path) -> None:
    _write_synthetic_bundle(tmp_path)
    (tmp_path / "cedict.sqlite").unlink()
    (tmp_path / "ecdict.sqlite").write_bytes(b"")

    with pytest.raises(smoke.SmokeError) as exc:
        smoke.verify_packed_dictionaries(tmp_path, specs=_synthetic_specs())
    message = str(exc.value)
    assert "cedict.sqlite: missing" in message
    assert "ecdict.sqlite: empty" in message


def test_missing_credits_attribution_fails_clearly(tmp_path: Path) -> None:
    _write_synthetic_bundle(tmp_path, credits_text="No dictionary names here.\n")
    with pytest.raises(smoke.SmokeError, match="CC-CEDICT, ECDICT"):
        smoke.verify_packed_dictionaries(tmp_path, specs=_synthetic_specs())


def test_manifest_sha256_mismatch_and_bad_schema_fail_clearly(tmp_path: Path) -> None:
    manifest = _write_synthetic_bundle(tmp_path)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["files"]["cedict.sqlite"] = "0" * 64
    manifest.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(smoke.SmokeError, match="cedict.sqlite: SHA-256"):
        smoke.verify_packed_dictionaries(
            tmp_path, manifest=manifest, specs=_synthetic_specs()
        )

    manifest.write_text(json.dumps({"files": {"cedict.sqlite": "not-hex"}}), "utf-8")
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.verify_packed_dictionaries(
            tmp_path, manifest=manifest, specs=_synthetic_specs()
        )
    message = str(exc.value)
    assert "Invalid SHA-256" in message
    assert "missing required file 'cedict.sqlite'" in message


def test_manifest_rejects_missing_extra_non_object_and_non_utf8(tmp_path: Path) -> None:
    manifest = _write_synthetic_bundle(tmp_path)
    valid = json.loads(manifest.read_text(encoding="utf-8"))

    missing_key = {
        "files": {k: v for k, v in valid["files"].items() if k != "CREDITS.md"}
    }
    manifest.write_text(json.dumps(missing_key), encoding="utf-8")
    with pytest.raises(smoke.SmokeError, match="missing required file 'CREDITS.md'"):
        smoke.verify_packed_dictionaries(
            tmp_path, manifest=manifest, specs=_synthetic_specs()
        )

    extra_key = {"files": {**valid["files"], "extra.sqlite": "a" * 64}}
    manifest.write_text(json.dumps(extra_key), encoding="utf-8")
    with pytest.raises(smoke.SmokeError, match="unexpected file entry 'extra.sqlite'"):
        smoke.verify_packed_dictionaries(
            tmp_path, manifest=manifest, specs=_synthetic_specs()
        )

    manifest.write_text(json.dumps(["not", "an", "object"]), encoding="utf-8")
    with pytest.raises(smoke.SmokeError, match="manifest must be a JSON object"):
        smoke.verify_packed_dictionaries(
            tmp_path, manifest=manifest, specs=_synthetic_specs()
        )

    manifest.write_bytes(b"\xff\xfe\x00invalid")
    with pytest.raises(smoke.SmokeError, match="unreadable manifest"):
        smoke.verify_packed_dictionaries(
            tmp_path, manifest=manifest, specs=_synthetic_specs()
        )


def test_non_utf8_credits_fails_clearly(tmp_path: Path) -> None:
    _write_synthetic_bundle(tmp_path)
    (tmp_path / "CREDITS.md").write_bytes(b"\xff\xfe\x00invalid")
    with pytest.raises(smoke.SmokeError, match="CREDITS.md: unreadable"):
        smoke.verify_packed_dictionaries(tmp_path, specs=_synthetic_specs())


def test_wrong_meanings_flag_and_han_gloss_fail_on_ecdict_en(tmp_path: Path) -> None:
    _write_synthetic_bundle(
        tmp_path, ecdict_en_meanings_flag="zh", ecdict_en_gloss="n. 书"
    )
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.verify_packed_dictionaries(tmp_path, specs=_synthetic_specs())
    message = str(exc.value)
    assert "ecdict-en.sqlite: info['meanings'] is 'zh', expected 'en'" in message
    assert "returned Han text in English meanings" in message


def test_failed_lookup_fails_clearly(tmp_path: Path) -> None:
    _write_synthetic_bundle(tmp_path)
    bad_spec = smoke.DictSpec(
        filename="cedict.sqlite",
        kind="zh",
        required_info=(("format", "1"),),
        min_ranked_entries=1,
        min_table_counts=(("entries", 1),),
        lookups=(smoke.LookupCheck("不存在的词", require_reading=True),),
    )
    with pytest.raises(
        smoke.SmokeError,
        match="cedict.sqlite: lookup '不存在的词' returned no entries",
    ):
        smoke.verify_packed_dictionaries(tmp_path, specs=(bad_spec,))


def test_smoke_main_cli_exit_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manifest = _write_synthetic_bundle(tmp_path)
    monkeypatch.setattr(smoke, "SHIPPED_SPECS", _synthetic_specs())
    assert smoke.main(["--dir", str(tmp_path), "--manifest", str(manifest)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "cedict.sqlite: ok" in captured.out
    assert "ecdict.sqlite: ok" in captured.out
    assert "ecdict-en.sqlite: ok" in captured.out
    assert "CREDITS.md: ok" in captured.out
    assert "published.json: ok" in captured.out

    monkeypatch.undo()
    missing_dir = tmp_path / "missing"
    assert smoke.main(["--dir", str(missing_dir)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Dictionary smoke check failed:" in captured.err
    assert "cedict.sqlite: missing" in captured.err
    assert "ecdict.sqlite: missing" in captured.err
    assert "ecdict-en.sqlite: missing" in captured.err


def test_smoke_and_release_import_isolation() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    script = """
import sys
import tools.dictionaries.release
import tools.dictionaries.smoke

forbidden = (
    "tools.dictionaries.build",
    "tools.dictionaries.treebanks",
    "sudachipy",
    "pytest",
)
loaded = [name for name in forbidden if name in sys.modules]
assert not loaded, f"Unexpectedly imported modules: {loaded}"
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_packed_dictionaries_pass_smoke_check() -> None:
    folder = os.environ.get("POLYGLOTIC_PACKED_DICTIONARIES")
    if not folder:
        pytest.skip("POLYGLOTIC_PACKED_DICTIONARIES is not set")
    manifest_env = os.environ.get("POLYGLOTIC_PACKED_MANIFEST")
    manifest = Path(manifest_env) if manifest_env else None
    summaries = smoke.verify_packed_dictionaries(Path(folder), manifest=manifest)
    assert len(summaries) >= 4
