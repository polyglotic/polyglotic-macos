"""A stand-in for the update storage's packs (decision 0122), for tests:
tiny packs built here, published by the real command into a folder laid
out as the bucket is, with a test key."""

from __future__ import annotations

import base64
import hashlib
from contextlib import closing, redirect_stdout
from dataclasses import dataclass
from functools import cache
from io import BytesIO, TextIOWrapper
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from nacl.signing import SigningKey
from tests.sqlite_files import MemoryDatabase
from tools.package import publish_packs

from polyglotic_desktop.adapters import sqlite_dictionary
from polyglotic_desktop.ports.dictionary import EntryRecord

KEY = SigningKey(b"\x05" * 32)
PUBLIC = base64.b64encode(KEY.verify_key.encode()).decode()
PRIVATE = base64.b64encode(bytes(KEY)).decode()

WORDS = (
    ("wiktru:1", "дом", "до́м", "house"),
    ("wiktru:2", "говорить", "говори́ть", "to speak"),
)


def write_fixture_dictionary(path: Path, *args: Any, **kwargs: Any) -> None:
    """Run the writer's initial commit and VACUUM in a private SQLite database.
    Coverage probes, publishing and discovery need the finished file on disk.
    """
    database = MemoryDatabase()
    with (
        closing(database.connect()) as keeper,
        patch.object(sqlite_dictionary, "sqlite3", database.sqlite_for(path)),
    ):
        sqlite_dictionary.write_dictionary(path, *args, **kwargs)
        path.write_bytes(keeper.serialize())


def tiny_pack(
    folder: Path,
    language: str = "ru",
    dictionary: str = "wiktru",
    meanings: str = "en",
    padding: int = 0,
) -> Path:
    """A real pack file, two entries, as `tools.dictionaries.packs` names
    it (`<dictionary>.sqlite`, `-zh` for Chinese meanings); `padding` rows
    of filler make it bigger, for downloads worth cutting short."""
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{dictionary}{'-zh' if meanings == 'zh' else ''}.sqlite"
    records = [
        EntryRecord(
            entry_id=f"{dictionary}:{n}",
            headword=head,
            traditional="",
            reading=said,
            meanings=(meaning if meanings == "en" else "房子",),
            frequency_rank=n,
            levels=(),
        )
        for n, (_, head, said, meaning) in enumerate(WORDS, start=1)
    ]
    # Give each row distinct bytes that survive compression. Repeating a
    # digest inflates the SQLite files but adds little to the HTTP transfer.
    records += [
        EntryRecord(
            entry_id=f"{dictionary}:{n}",
            headword=f"слово{n}",
            traditional="",
            reading="",
            meanings=(
                base64.b64encode(
                    hashlib.shake_128(str(n).encode()).digest(40)
                ).decode(),
            ),
            frequency_rank=None,
            levels=(),
        )
        for n in range(100, 100 + padding)
    ]
    write_fixture_dictionary(
        folder / name,
        {
            "dictionary": dictionary,
            "language": language,
            "tier": "basic",
            "meanings_language": meanings,
            "licence": "CC BY-SA 4.0",
        },
        records,
        {r.headword: [r.entry_id] for r in records},
    )
    # Both meanings editions use the same dictionary credits.
    credits = folder / f"{dictionary}.CREDITS.md"
    if not credits.exists():
        credits.write_text("# credits\n", encoding="utf-8")
    return folder / name


@cache
def empty_list(test_profile: Path) -> Path:
    """Immutable previous list for dry runs starting from empty storage."""
    previous = test_profile / "no-list.signed"
    previous.write_bytes(publish_packs.sign_list(publish_packs.list_bytes([], 1), KEY))
    return previous


def publish(
    monkeypatch: pytest.MonkeyPatch,
    out: Path,
    built: Path,
    previous: Path,
    version: str = "2026.11.14",
    language: str = "ru",
) -> int:
    """The real publishing command, a dry run, into `out` - a stand-in for
    the bucket - signed with the test key."""
    monkeypatch.setenv(publish_packs.KEY_VARIABLE, PRIVATE)
    return publish_packs.main(
        [
            language,
            "--packs",
            str(built),
            "--out",
            str(out),
            "--version",
            version,
            "--previous",
            str(previous),
        ]
    )


def tree_hash(root: Path) -> str:
    """Every file's path and bytes under root."""
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


@dataclass(frozen=True)
class Bucket:
    """A published stand-in bucket, shared read-only across tests:
    the tests' faults and request logs live on each test's own `StandIn`.
    A test that writes into a bucket works on a copy of `folder`."""

    folder: Path
    built_hash: str

    def unchanged(self) -> Path:
        assert tree_hash(self.folder) == self.built_hash, (
            f"an earlier test wrote into the shared bucket {self.folder}"
        )
        return self.folder


@cache
def russian_packs(test_profile: Path) -> Path:
    """The publisher reads these files and stamps only its own output copies."""
    built = test_profile / "pack-downloads" / "built"
    tiny_pack(built)
    tiny_pack(built, meanings="zh")
    return built


@cache
def plain_publication(test_profile: Path) -> tuple[Bucket, str]:
    # Re-exported fixtures have distinct pytest caches. Keep the real dry
    # run and its console output together regardless of which suite runs first.
    built = russian_packs(test_profile)
    out = built.parent / "bucket"
    # The CLI reconfigures stdout to UTF-8 before printing the upload plan.
    log = BytesIO()
    with (
        pytest.MonkeyPatch.context() as patch,
        TextIOWrapper(log, write_through=True) as stdout,
        redirect_stdout(stdout),
    ):
        assert publish(patch, out, built, empty_list(test_profile)) == 0
        return Bucket(out, tree_hash(out)), log.getvalue().decode()


@pytest.fixture(scope="session")
def plain_bucket(test_profile: Path) -> Bucket:
    return plain_publication(test_profile)[0]
