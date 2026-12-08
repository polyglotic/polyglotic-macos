"""The newest release's response to today's learning store.

A rollback republishes the newest release writer (`LAST_RELEASE_REF`). Its own
`SqliteLearningStore`, run in a child process, must either refuse the learning
store today's build writes cleanly, leaving the file byte for byte unchanged
(when today's store is newer than it reads), or open it without an error. When
it opens it, it may add indexes and set the file's `PRAGMA user_version` to its
own version, but it changes no table or row, and it never takes the version
past what today's build reads: coming back to today's build, the learner's
saved words, notes and saved sentences open again as they were.
"""

import hashlib
import json
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tools.settings_corpus.reopen import (
    LAST_RELEASE_REF,
    PROVISION_COMMAND,
    ReleaseSourceUnavailable,
    load_release_src,
    release_writer_required,
)

from polyglotic_desktop.adapters.sqlite_learning import VERSION, SqliteLearningStore
from polyglotic_desktop.ports.learning import (
    StoredCategory,
    StoredSavedWord,
    StoredSentence,
    StoredSentencePart,
)

LAST_RELEASE = LAST_RELEASE_REF


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _dump(path: Path) -> list[str]:
    connection = sqlite3.connect(path)
    try:
        return list(connection.iterdump())
    finally:
        connection.close()


_VERSION_PROBE = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    "from polyglotic_desktop.adapters.sqlite_learning import VERSION; print(VERSION)"
)


def _release_version(source: Path) -> int:
    """The newest learning-data version the extracted release reads."""
    probe = subprocess.run(
        [sys.executable, "-I", "-c", _VERSION_PROBE, str(source)],
        text=True,
        capture_output=True,
        check=True,
    )
    return int(probe.stdout)


_OPEN_SCRIPT = """
import json
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
try:
    SqliteLearningStore(Path(sys.argv[2])).close()
except Exception as error:
    print(json.dumps({'type': type(error).__name__, 'message': str(error)}))
else:
    print(json.dumps({'type': None, 'message': ''}))
"""


def _open_with_release(source: Path, path: Path) -> dict[str, object]:
    """Open `path` with the extracted release's own `SqliteLearningStore`, in a
    child process, and report the error it raised, if any."""
    opened = subprocess.run(
        [sys.executable, "-I", "-c", _OPEN_SCRIPT, str(source), str(path)],
        text=True,
        capture_output=True,
        check=True,
    )
    outcome: dict[str, object] = json.loads(opened.stdout)
    return outcome


def _user_version(path: Path) -> int:
    connection = sqlite3.connect(path)
    try:
        version: int = connection.execute("PRAGMA user_version").fetchone()[0]
        return version
    finally:
        connection.close()


def _release_source(tmp_path: Path) -> Path:
    try:
        return load_release_src(LAST_RELEASE, tmp_path / "release")
    except ReleaseSourceUnavailable as exc:
        if release_writer_required():
            pytest.fail(f"{exc} (provision with `{PROVISION_COMMAND}`)")
        pytest.skip(str(exc))


def test_last_release_refuses_newer_learning_store_and_leaves_it_unharmed(
    tmp_path: Path,
) -> None:
    """Today's store is version `VERSION`. When the last release reads that
    version (0.1.16 reads 14) it opens it without an error, changing no table or
    row and adding at most indexes; otherwise it reports the newer-data refusal
    and leaves the file byte for byte unchanged."""
    source = _release_source(tmp_path)

    path = tmp_path / "learning.sqlite"
    SqliteLearningStore(path).close()
    before = _digest(path)
    before_dump = _dump(path)
    outcome = _open_with_release(source, path)
    reads_up_to = _release_version(source)
    if reads_up_to >= VERSION:
        assert outcome == {"type": None, "message": ""}
        after_dump = _dump(path)
        assert [line for line in after_dump if line in before_dump] == before_dump
        added = [line for line in after_dump if line not in before_dump]
        assert all(line.startswith("CREATE INDEX ") for line in added), added
    else:
        assert outcome == {
            "type": "LearningStoreFormatError",
            "message": f"learning data version {VERSION}; this app reads up to "
            f"{reads_up_to}",
        }
        assert _digest(path) == before


AT = datetime(2026, 11, 17, 4, 30, 15, tzinfo=UTC)


def test_after_the_last_release_opens_todays_learning_data_today_still_opens_it(
    tmp_path: Path,
) -> None:
    """Today's store, opened by LAST_RELEASE_REF's own SqliteLearningStore in a
    child process (as the test above does), then reopened by today's
    SqliteLearningStore: no LearningStoreFormatError, and every saved word,
    note and saved-sentence line written before is read back. PRAGMA
    user_version after the release's open is <= today's VERSION. Desk
    desktop-d1 (PR #1556): at 51884397e029 this was red, 'learning data
    version 14; this app reads up to 13'."""
    source = _release_source(tmp_path)
    path = tmp_path / "learning.sqlite"
    word = StoredSavedWord(
        "e1", "吃饭", "吃飯", "chī fàn", "to eat", "saved",
        "我们去吃饭吧", "Let's go and eat.", AT,
        note="a made-up note", note_edited_at=AT,
    )  # fmt: skip
    sentence = StoredSentence(
        "s1", "我们去吃饭吧", "Let's go and eat.",
        (StoredSentencePart("我们去吃饭吧", "Let's go and eat.", ((3, 5, 13, 16, True),), "You"),),
        "en", "saved", AT, session_id="session-1", line_number=7,
    )  # fmt: skip
    store = SqliteLearningStore(path)
    store.save_category(StoredCategory("saved", "Saved", "#6fc3ff", 0))
    store.save_word(word)
    store.save_sentence(sentence)
    store.close()

    if _release_version(source) < VERSION:
        pytest.skip("the last release refuses today's learning data (test above)")
    assert _open_with_release(source, path) == {"type": None, "message": ""}
    assert _user_version(path) <= VERSION

    reopened = SqliteLearningStore(path)
    try:
        snapshot = reopened.load()
        assert snapshot.saved_words == [word]
        assert list(reopened.saved_sentences()) == [sentence]
        assert list(reopened.saved_sentence_lines("session-1")) == [7]
    finally:
        reopened.close()
