"""Smoke-test built or fetched shipped dictionary files for completeness.

    uv run --no-sync python -m tools.dictionaries.smoke --dir build/dictionaries
    uv run --no-sync python -m tools.dictionaries.smoke --dir build/dictionaries --manifest tools/dictionaries/published.json

Uses only the standard library, runtime `polyglotic_desktop` lexicon/adapter
modules, and `tools.dictionaries.{release,sources}` so it runs under the
`--no-default-groups --group package` environment used by packaging workflows.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from polyglotic_desktop.adapters.sqlite_dictionary import (
    DictionaryFormatError,
    SqliteDictionary,
)
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary, has_han
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.lexicon.entries import DictionaryEntry
from tools.dictionaries import release, sources


class SmokeError(RuntimeError):
    """One or more packed dictionary checks failed."""


@dataclass(frozen=True)
class LookupCheck:
    query: str
    expected_headword: str | None = None
    require_reading: bool = False
    require_respelling: bool = False
    forbid_han_meanings: bool = False


@dataclass(frozen=True)
class DictSpec:
    filename: str
    kind: Literal["zh", "en"]
    required_info: tuple[tuple[str, str], ...]
    min_ranked_entries: int
    min_table_counts: tuple[tuple[str, int], ...]
    lookups: tuple[LookupCheck, ...]
    forbidden_info: tuple[tuple[str, str], ...] = ()


CREDITS_FILE = "CREDITS.md"
CREDITS_MARKERS = ("CC-CEDICT", "ECDICT")

# Floors are ~75-80% of the 2026-12-26 shipped builds so legitimate upstream
# updates pass while empty, truncated, or synthetic databases fail immediately.
SHIPPED_SPECS: tuple[DictSpec, ...] = (
    DictSpec(
        filename="cedict.sqlite",
        kind="zh",
        required_info=(
            ("format", "1"),
            ("dictionary", "cedict"),
            ("ranks", "1"),
        ),
        min_ranked_entries=70_000,
        min_table_counts=(
            ("entries", 100_000),
            ("forms", 150_000),
            ("meaning_words", 35_000),
        ),
        lookups=(
            LookupCheck("学习", expected_headword="学习", require_reading=True),
            LookupCheck("學習", expected_headword="学习", require_reading=True),
            LookupCheck("银行", expected_headword="银行", require_reading=True),
            LookupCheck("结果", expected_headword="结果", require_reading=True),
        ),
    ),
    DictSpec(
        filename="ecdict.sqlite",
        kind="en",
        required_info=(
            ("format", "1"),
            ("dictionary", "ecdict"),
            ("ranks", "1"),
        ),
        forbidden_info=(("meanings", "en"),),
        min_ranked_entries=45_000,
        min_table_counts=(
            ("entries", 45_000),
            ("forms", 45_000),
            ("lemmas", 30_000),
            ("form_readings", 10_000),
            ("sense_classes", 45_000),
        ),
        lookups=(
            LookupCheck(
                "book",
                expected_headword="book",
                require_reading=True,
                require_respelling=True,
            ),
            LookupCheck(
                "running",
                expected_headword="run",
                require_reading=True,
                require_respelling=True,
            ),
        ),
    ),
    DictSpec(
        filename="ecdict-en.sqlite",
        kind="en",
        required_info=(
            ("format", "1"),
            ("dictionary", "ecdict"),
            ("meanings", "en"),
            ("ranks", "1"),
        ),
        min_ranked_entries=45_000,
        min_table_counts=(
            ("entries", 45_000),
            ("forms", 45_000),
            ("lemmas", 30_000),
            ("form_readings", 10_000),
            ("sense_classes", 70_000),
        ),
        lookups=(
            LookupCheck(
                "book",
                expected_headword="book",
                forbid_han_meanings=True,
            ),
            LookupCheck(
                "running",
                expected_headword="run",
                forbid_han_meanings=True,
            ),
        ),
    ),
)


def _check_credits(folder: Path, failures: list[str]) -> str | None:
    path = folder / CREDITS_FILE
    if not path.is_file():
        failures.append(f"{CREDITS_FILE}: missing")
        return None
    if path.stat().st_size == 0:
        failures.append(f"{CREDITS_FILE}: empty")
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        failures.append(f"{CREDITS_FILE}: unreadable ({error})")
        return None
    missing = [marker for marker in CREDITS_MARKERS if marker not in text]
    if missing:
        failures.append(
            f"{CREDITS_FILE}: missing attribution marker(s): {', '.join(missing)}"
        )
        return None
    return f"{CREDITS_FILE}: ok ({path.stat().st_size} bytes)"


def _check_manifest(
    folder: Path, manifest_path: Path, failures: list[str]
) -> str | None:
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        failures.append(f"{manifest_path}: unreadable manifest ({error})")
        return None
    if not isinstance(payload, dict):
        failures.append(f"{manifest_path}: manifest must be a JSON object")
        return None
    raw_files = payload.get("files")
    if not isinstance(raw_files, dict):
        failures.append(f"{manifest_path}: manifest missing 'files' object")
        return None

    before = len(failures)
    expected: dict[str, str] = {}
    for name, digest in raw_files.items():
        if not isinstance(name, str) or not isinstance(digest, str):
            failures.append(
                f"{manifest_path}: manifest entry must map filename to sha256: {name!r}"
            )
            continue
        if name not in release.PUBLISHED_FILES:
            failures.append(f"{manifest_path}: unexpected file entry {name!r}")
            continue
        try:
            expected[name] = release.validate_sha256(digest, name)
        except ValueError as error:
            failures.append(f"{manifest_path}: {error}")

    for name in release.PUBLISHED_FILES:
        if name not in expected:
            failures.append(f"{manifest_path}: missing required file {name!r}")
            continue
        artifact = folder / name
        if not artifact.is_file():
            failures.append(f"{name}: missing for manifest SHA-256 verification")
            continue
        actual = sources.sha256_of(artifact)
        if actual != expected[name]:
            failures.append(
                f"{name}: SHA-256 {actual} does not match manifest {expected[name]}"
            )
    if len(failures) > before:
        return None
    return f"{manifest_path.name}: ok ({len(release.PUBLISHED_FILES)} files verified)"


def _check_sqlite_metadata_and_counts(
    path: Path, spec: DictSpec, failures: list[str]
) -> tuple[int | None, dict[str, int]]:
    ranked: int | None = None
    counts: dict[str, int] = {}
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(
            f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True
        )
        tables = {
            name
            for (name,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if "info" not in tables:
            failures.append(f"{spec.filename}: missing 'info' table")
            return None, counts
        info = dict(conn.execute("SELECT key, value FROM info"))
        for key, wanted in spec.required_info:
            actual = info.get(key)
            if actual != wanted:
                failures.append(
                    f"{spec.filename}: info[{key!r}] is {actual!r}, expected {wanted!r}"
                )
        for key, forbidden in spec.forbidden_info:
            if info.get(key) == forbidden:
                failures.append(
                    f"{spec.filename}: info[{key!r}] must not be {forbidden!r}"
                )
        raw_ranked = info.get("ranked_entries")
        if raw_ranked is None:
            failures.append(f"{spec.filename}: missing info['ranked_entries']")
        else:
            try:
                ranked = int(raw_ranked)
            except ValueError:
                failures.append(
                    f"{spec.filename}: invalid info['ranked_entries']={raw_ranked!r}"
                )
            else:
                if ranked < spec.min_ranked_entries:
                    failures.append(
                        f"{spec.filename}: ranked_entries {ranked} < minimum {spec.min_ranked_entries}"
                    )

        for table, floor in spec.min_table_counts:
            if table not in tables:
                failures.append(f"{spec.filename}: missing table {table!r}")
                continue
            row = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()
            count = int(row[0]) if row is not None else 0
            counts[table] = count
            if count < floor:
                failures.append(
                    f"{spec.filename}: table {table!r} has {count} rows < minimum {floor}"
                )
    except sqlite3.Error as error:
        failures.append(f"{spec.filename}: SQLite error ({error})")
    finally:
        if conn is not None:
            conn.close()
    return ranked, counts


def _check_lookups(path: Path, spec: DictSpec, failures: list[str]) -> None:
    dictionary: SqliteDictionary | None = None
    try:
        dictionary = SqliteDictionary(path)
        if spec.kind == "zh":
            zh = ChineseDictionary(dictionary)
            for check in spec.lookups:
                entries = zh.lookup(check.query)
                if not entries:
                    failures.append(
                        f"{spec.filename}: lookup {check.query!r} returned no entries"
                    )
                    continue
                _check_entry(spec.filename, check, entries[0], "", failures)
        else:
            en = EnglishDictionary(dictionary)
            for check in spec.lookups:
                entries = en.lookup(check.query)
                if not entries:
                    failures.append(
                        f"{spec.filename}: lookup {check.query!r} returned no entries"
                    )
                    continue
                respelling = en.respelling(check.query)
                _check_entry(spec.filename, check, entries[0], respelling, failures)
    except (DictionaryFormatError, OSError, sqlite3.Error) as error:
        failures.append(f"{spec.filename}: failed to open for lookup ({error})")
    finally:
        if dictionary is not None:
            dictionary.close()


def _check_entry(
    filename: str,
    check: LookupCheck,
    entry: DictionaryEntry,
    respelling: str,
    failures: list[str],
) -> None:
    if (
        check.expected_headword is not None
        and entry.headword != check.expected_headword
    ):
        failures.append(
            f"{filename}: lookup {check.query!r} returned headword {entry.headword!r}, "
            f"expected {check.expected_headword!r}"
        )
    if not entry.meanings or not any(m.strip() for m in entry.meanings):
        failures.append(f"{filename}: lookup {check.query!r} has empty meanings")
    if check.require_reading and not entry.reading.strip():
        failures.append(f"{filename}: lookup {check.query!r} has empty reading")
    if check.require_respelling and not respelling.strip():
        failures.append(f"{filename}: lookup {check.query!r} has empty respelling")
    if check.forbid_han_meanings and any(has_han(m) for m in entry.meanings):
        failures.append(
            f"{filename}: lookup {check.query!r} returned Han text in English meanings"
        )
    if (
        not isinstance(entry.frequency_rank, int)
        or isinstance(entry.frequency_rank, bool)
        or entry.frequency_rank <= 0
    ):
        failures.append(
            f"{filename}: lookup {check.query!r} has non-positive rank {entry.frequency_rank!r}"
        )


def verify_packed_dictionaries(
    folder: Path,
    *,
    manifest: Path | None = None,
    specs: Sequence[DictSpec] = SHIPPED_SPECS,
) -> list[str]:
    """Verify packed dictionary artifacts in `folder`; raise `SmokeError` on any failure."""
    failures: list[str] = []
    summaries: list[str] = []

    for spec in specs:
        path = folder / spec.filename
        if not path.is_file():
            failures.append(f"{spec.filename}: missing")
            continue
        if path.stat().st_size == 0:
            failures.append(f"{spec.filename}: empty")
            continue
        before = len(failures)
        ranked, counts = _check_sqlite_metadata_and_counts(path, spec, failures)
        _check_lookups(path, spec, failures)
        if len(failures) == before:
            details = ", ".join(f"{table}={count}" for table, count in counts.items())
            summaries.append(
                f"{spec.filename}: ok ({details}, ranked_entries={ranked})"
            )

    credits_summary = _check_credits(folder, failures)
    if credits_summary is not None:
        summaries.append(credits_summary)

    if manifest is not None:
        manifest_summary = _check_manifest(folder, manifest, failures)
        if manifest_summary is not None:
            summaries.append(manifest_summary)

    if failures:
        raise SmokeError(
            "Dictionary smoke check failed:\n" + "\n".join(f"- {f}" for f in failures)
        )
    return summaries


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dir", type=Path, default=release.DEFAULT_OUT)
    parser.add_argument("--manifest", type=Path, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        summaries = verify_packed_dictionaries(
            args.dir, manifest=args.manifest, specs=SHIPPED_SPECS
        )
    except SmokeError as error:
        print(error, file=sys.stderr)
        return 1
    for line in summaries:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
