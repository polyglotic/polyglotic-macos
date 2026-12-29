"""Tests for the pytest real-filesystem audit guard and ratchet allowlist."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from tools.pytest_fs_guard import ALLOWLIST_PATH, load_allowlist

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_guard_probe(tmp_path: Path, code: str) -> subprocess.CompletedProcess[str]:
    test_file = tmp_path / "test_probe.py"
    test_file.write_text(code, encoding="utf-8")
    ini_file = tmp_path / "pytest.ini"
    ini_file.write_text(
        "[pytest]\nmarkers =\n    real_fs: real filesystem I/O\n",
        encoding="utf-8",
    )
    probe_tmp = tmp_path / "probe_tmp"
    probe_tmp.mkdir(exist_ok=True)
    existing_pp = os.environ.get("PYTHONPATH", "")
    pythonpath = (
        f"{REPO_ROOT}{os.pathsep}{REPO_ROOT / 'src'}{os.pathsep}{existing_pp}"
        if existing_pp
        else f"{REPO_ROOT}{os.pathsep}{REPO_ROOT / 'src'}"
    )
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "POLYGLOTIC_FS_GUARD": "1",
        "PYTHONPATH": pythonpath,
        "TEMP": str(probe_tmp),
        "TMP": str(probe_tmp),
        "TMPDIR": str(probe_tmp),
    }
    env.pop("POLYGLOTIC_FS_GUARD_RECORD", None)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "--noconftest",
            "--rootdir",
            str(tmp_path),
            "--basetemp",
            str(tmp_path / "basetemp"),
            "-p",
            "tools.pytest_fs_guard",
            "-q",
            "--tb=short",
            "-c",
            str(ini_file),
            str(test_file),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_real_fs_allowlist_is_sorted_unique_and_existing() -> None:
    entries = load_allowlist(ALLOWLIST_PATH)
    assert entries == sorted(set(entries)), "allowlist must be sorted and unique"
    missing = [entry for entry in entries if not (REPO_ROOT / entry).is_file()]
    assert not missing, f"allowlist references missing file(s): {missing}"


@pytest.mark.real_fs(reason="writes isolated probe file for guard subprocess")
def test_guard_blocks_unmarked_file_write(tmp_path: Path) -> None:
    done = _run_guard_probe(
        tmp_path,
        """
from pathlib import Path

def test_bad_write(tmp_path: Path) -> None:
    (tmp_path / "note.txt").write_text("oops", encoding="utf-8")
""",
    )
    assert done.returncode != 0
    assert "Unexpected real filesystem I/O" in done.stdout


@pytest.mark.real_fs(reason="writes isolated probe file for guard subprocess")
def test_guard_blocks_unmarked_sqlite_file_connect(tmp_path: Path) -> None:
    done = _run_guard_probe(
        tmp_path,
        """
import sqlite3
from pathlib import Path

def test_bad_sqlite(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "bad.db")
    conn.close()
""",
    )
    assert done.returncode != 0
    assert "sqlite3.connect" in done.stdout


@pytest.mark.real_fs(reason="writes isolated probe file for guard subprocess")
def test_guard_blocks_unmarked_background_thread_write(tmp_path: Path) -> None:
    done = _run_guard_probe(
        tmp_path,
        """
import threading
from pathlib import Path

def test_thread_write(tmp_path: Path) -> None:
    target = tmp_path / "bg.txt"
    t = threading.Thread(target=lambda: target.write_text("oops", encoding="utf-8"))
    t.start()
    t.join()
""",
    )
    assert done.returncode != 0
    assert "Unexpected real filesystem I/O" in done.stdout


@pytest.mark.real_fs(reason="writes isolated probe file and read-only seed file")
def test_guard_allows_memory_sqlite_memdb_readonly_and_marked_real_fs(
    tmp_path: Path,
) -> None:
    seed = tmp_path / "seed.txt"
    seed.write_text("hello", encoding="utf-8")
    done = _run_guard_probe(
        tmp_path,
        f"""
import sqlite3
from pathlib import Path
import pytest

def test_memory_and_readonly() -> None:
    assert Path({str(seed)!r}).read_text(encoding="utf-8") == "hello"
    c1 = sqlite3.connect(":memory:")
    c1.close()
    c2 = sqlite3.connect("file:/guard-probe?vfs=memdb", uri=True)
    c2.close()

@pytest.mark.real_fs(reason="verifies explicit real_fs opt-in passes")
def test_marked_ok(tmp_path: Path) -> None:
    (tmp_path / "ok.txt").write_text("ok", encoding="utf-8")
""",
    )
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.real_fs(reason="writes isolated probe file for guard subprocess")
def test_guard_rejects_missing_or_empty_real_fs_reason(tmp_path: Path) -> None:
    for decorator in (
        "@pytest.mark.real_fs",
        '@pytest.mark.real_fs(reason="")',
        '@pytest.mark.real_fs(reason="   ")',
    ):
        done = _run_guard_probe(
            tmp_path,
            f"""
import pytest

{decorator}
def test_missing_reason() -> None:
    pass
""",
        )
        assert done.returncode != 0, decorator
        assert "non-empty reason=" in done.stdout, done.stdout + done.stderr


def test_memory_sqlite_helpers_respect_last_value_wins_and_uri_decoding() -> None:
    from tools.pytest_fs_guard import _is_allowed_sqlite

    from polyglotic_desktop.adapters.sqlite_common import _uri_params, is_memory_sqlite
    from polyglotic_desktop.platform.clip_store import _is_memory

    assert _uri_params("file:/mem?a=1+2&b=3%204&%63=5#frag") == {
        "a": "1+2",
        "b": "3 4",
        "c": "5",
    }
    assert _uri_params("file:/mem?mode=memory%26mode=rwc") == {
        "mode": "memory&mode=rwc"
    }

    for helper in (is_memory_sqlite, _is_memory, _is_allowed_sqlite):
        assert helper(":memory:") is True
        assert helper("file:/mem?vfs=memdb") is True
        assert helper("file:/mem?mode=memory") is True
        assert helper("file:/mem?mode=m%65mory") is True
        assert helper("file:/mem?vfs=memdb&mode=rw") is True
        assert helper("file:///tmp/bypass.db?mode=memory&mode=rwc") is False
        assert helper("file:///tmp/bypass.db?mode=memory&%6dode=rwc") is False
        assert helper("file:///tmp/bypass.db?mode=memory&mode=%72wc") is False
        assert helper("file:///tmp/bypass.db?mode=memory&%6Dode=rwc") is False
        assert helper("file:///tmp/bypass.db?vfs=memdb&vfs=unix") is False
        assert helper("file:///tmp/bypass.db?vfs=memdb&%76fs=unix") is False
        assert helper("file:///tmp/bypass.db?mode=memory%26mode=rwc") is False
        assert helper("file:///tmp/bypass.db?mode=memory+") is False

    assert _is_allowed_sqlite("file:///tmp/seed.db?mode=ro") is True
    assert _is_allowed_sqlite("file:///tmp/seed.db?mode=ro&%6dode=rwc") is False
    assert _is_allowed_sqlite("file:///tmp/seed.db?mode=ro+") is False
    assert _is_allowed_sqlite("file:///tmp/bypass.db#?mode=ro") is False
    assert _is_allowed_sqlite("file:///tmp/bypass.db#?mode=memory") is False
    assert _is_allowed_sqlite("file:///tmp/bypass.db#?vfs=memdb") is False


@pytest.mark.real_fs(reason="writes isolated probe file for guard subprocess")
def test_guard_blocks_sqlite_uri_duplicate_and_percent_encoded_bypasses(
    tmp_path: Path,
) -> None:
    for query in (
        "mode=memory&mode=rwc",
        "mode=memory&%6dode=rwc",
        "mode=memory&mode=%72wc",
        "vfs=memdb&vfs=unix",
        "vfs=memdb&%76fs=unix",
        "mode=ro&mode=rwc",
        "mode=ro&%6dode=rwc",
    ):
        target = (tmp_path / "bypass.db").as_uri() + "?" + query
        done = _run_guard_probe(
            tmp_path,
            f"""
import sqlite3

def test_bypass() -> None:
    conn = sqlite3.connect({target!r}, uri=True)
    conn.close()
""",
        )
        assert done.returncode != 0, query
        assert "sqlite3.connect" in done.stdout, done.stdout + done.stderr


@pytest.mark.real_fs(reason="writes isolated probe file for guard subprocess")
def test_guard_blocks_metadata_and_truncate_mutations(tmp_path: Path) -> None:
    target = tmp_path / "victim.txt"
    target.write_text("hello", encoding="utf-8")
    cases = (
        ("os.truncate", f"os.truncate({str(target)!r}, 1)"),
        ("os.chmod", f"os.chmod({str(target)!r}, 0o600)"),
        ("os.utime", f"os.utime({str(target)!r}, (1000, 1000))"),
        ("os.chown", f"os.chown({str(target)!r}, -1, -1)"),
    )
    for event, call in cases:
        done = _run_guard_probe(
            tmp_path,
            f"""
import os

def test_mutation() -> None:
    {call}
""",
        )
        assert done.returncode != 0, f"{event}: {done.stdout + done.stderr}"
        assert event in done.stdout, done.stdout + done.stderr


@pytest.mark.real_fs(reason="writes isolated probe file for guard subprocess")
def test_real_fs_session_allows_session_setup_only_and_rejects_misuse(
    tmp_path: Path,
) -> None:
    good = _run_guard_probe(
        tmp_path,
        """
from pathlib import Path
import pytest
from tools.pytest_fs_guard import real_fs_session

@pytest.fixture(scope="session")
@real_fs_session(reason="immutable probe seed")
def seed_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("seed") / "data.txt"
    path.write_text("ok", encoding="utf-8")
    return path

def test_read_ok(seed_file: Path) -> None:
    assert seed_file.read_text(encoding="utf-8") == "ok"

def test_body_still_blocked(seed_file: Path, tmp_path: Path) -> None:
    (tmp_path / "oops.txt").write_text("no", encoding="utf-8")
""",
    )
    assert good.returncode != 0
    assert "test_read_ok" not in good.stdout
    assert "test_body_still_blocked" in good.stdout
    assert "Unexpected real filesystem I/O during call" in good.stdout

    bad_scope = _run_guard_probe(
        tmp_path,
        """
import pytest
from tools.pytest_fs_guard import real_fs_session

@pytest.fixture(scope="function")
@real_fs_session(reason="wrong scope")
def fn_seed() -> None:
    pass

def test_bad(fn_seed: None) -> None:
    pass
""",
    )
    assert bad_scope.returncode != 0
    assert "scope='session'" in bad_scope.stdout

    with pytest.raises(ValueError, match="non-empty reason="):
        from tools.pytest_fs_guard import real_fs_session

        real_fs_session(reason="   ")
