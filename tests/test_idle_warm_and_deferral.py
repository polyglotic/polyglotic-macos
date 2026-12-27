"""Pure-Python tests for deferred History recovery and idle SQLite warm-up."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from polyglotic_desktop.adapters.sqlite_collections import SqliteCollections
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.adapters.sqlite_learning_files import _newer
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.main.history_bindings import HistoryBindings
from polyglotic_desktop.main.idle_warm import warm_paths
from polyglotic_desktop.ports.history import SessionHeader


def _make_bindings(
    archive: object, *, recovery_pending: bool
) -> tuple[HistoryBindings, SimpleNamespace]:
    bindings = HistoryBindings(
        desktop=MagicMock(),
        windows=MagicMock(),
        tools=None,
        archive_path=None,
        history_start=KeepFor.FOREVER,
        rules=Retention(KeepFor.FOREVER),
        archive=archive,  # type: ignore[arg-type]
        history=None,
        recovered_orphans=frozenset(),
        _recovery_pending=recovery_pending,
    )
    interface = SimpleNamespace(
        recovered_orphans=frozenset(),
        history_recovery_failed=False,
        history_page=None,
        finish_history_close=None,
    )
    return bindings, interface


def test_complete_deferred_setup_runs_recovery_once_and_updates_interface() -> None:
    archive = MagicMock()
    archive.close_orphaned_sessions.return_value = ("s1", "s2")
    bindings, interface = _make_bindings(archive, recovery_pending=True)

    archive.finish_pending_live_discards.assert_not_called()
    archive.close_orphaned_sessions.assert_not_called()

    bindings.complete_deferred_setup(interface)  # type: ignore[arg-type]
    assert archive.finish_pending_live_discards.call_count == 1
    assert archive.close_orphaned_sessions.call_count == 1
    assert bindings.recovered_orphans == frozenset({"s1", "s2"})
    assert interface.recovered_orphans == frozenset({"s1", "s2"})
    assert interface.history_recovery_failed is False

    # Idempotent on repeat calls
    bindings.complete_deferred_setup(interface)  # type: ignore[arg-type]
    assert archive.finish_pending_live_discards.call_count == 1
    assert archive.close_orphaned_sessions.call_count == 1


def test_complete_deferred_setup_skipped_after_detach() -> None:
    archive = MagicMock()
    bindings, interface = _make_bindings(archive, recovery_pending=True)
    bindings.detach()
    bindings.complete_deferred_setup(interface)  # type: ignore[arg-type]
    archive.finish_pending_live_discards.assert_not_called()
    archive.close_orphaned_sessions.assert_not_called()


def test_complete_deferred_setup_survives_recovery_error() -> None:
    archive = MagicMock()
    archive.finish_pending_live_discards.side_effect = sqlite3.OperationalError("busy")
    bindings, interface = _make_bindings(archive, recovery_pending=True)
    bindings.complete_deferred_setup(interface)  # type: ignore[arg-type]
    assert bindings.recovered_orphans == frozenset()
    assert interface.recovered_orphans == frozenset()
    assert interface.history_recovery_failed is True


def test_open_session_audio_skips_recovery_when_deferred_recovery_failed(
    tmp_path: Path, monkeypatch: object
) -> None:
    import pytest

    from polyglotic_desktop.main.recording_setup import _open_session_audio
    from polyglotic_desktop.ports.clips import InterruptedRecording, RecoveryChoice

    mp = monkeypatch
    assert isinstance(mp, pytest.MonkeyPatch)
    captured: dict[str, object] = {}

    class FakeSessionAudio:
        def __init__(self, root: Path, **kwargs: object) -> None:
            self.root = root
            captured.update(kwargs)

    monkeypatch_target = "polyglotic_desktop.platform.session_audio.SessionAudio"
    mp.setattr(monkeypatch_target, FakeSessionAudio)
    archive = MagicMock()
    archive.opened_existing = True
    archive.pending_audio_deletions.return_value = ()
    interface = SimpleNamespace(
        recovered_orphans=frozenset(),
        history_recovery_failed=True,
        history_page=None,
    )

    _open_session_audio(tmp_path, interface, archive, MagicMock())  # type: ignore[arg-type]
    assert captured["recover_on_open"] is False
    choose = captured["choose_recovery"]
    assert callable(choose)
    from datetime import UTC, datetime

    now = datetime(2026, 12, 22, 0, 0, tzinfo=UTC)
    recording = InterruptedRecording(
        session="s-discarded",
        source="app:test",
        label="Test",
        clock_origin=now,
        ended_at=now,
    )
    assert choose(recording) is RecoveryChoice.RETRY


@pytest.mark.real_fs(
    reason="verifies warm_paths preserves mtime and handles missing/corrupt files on disk"
)
def test_warm_paths_reads_existing_stores_and_never_creates_missing_files(
    tmp_path: Path,
) -> None:
    missing_col = tmp_path / "missing-collections.sqlite"
    missing_hist = tmp_path / "missing-history.sqlite"
    warm_paths(collections_path=missing_col, history_path=missing_hist)
    assert not missing_col.exists()
    assert not missing_hist.exists()

    col_path = tmp_path / "collections.sqlite"
    col = SqliteCollections(col_path)
    col.close()

    hist_path = tmp_path / "history.sqlite"
    hist = SqliteHistory(hist_path, rules=Retention(KeepFor.FOREVER))
    hist.add_session(
        SessionHeader(
            id="s1",
            started_at="2026-12-22T00:00:00Z",
            ended_at=None,
            app_category="other",
            source_id="app:test",
            languages="ja",
            title="Test",
            notes="",
            keep=True,
        )
    )
    hist.close()

    before_col = col_path.stat().st_mtime_ns
    before_hist = hist_path.stat().st_mtime_ns
    assert warm_paths(collections_path=col_path, history_path=hist_path) == (True, True)
    assert col_path.stat().st_mtime_ns == before_col
    assert hist_path.stat().st_mtime_ns == before_hist

    # Cancelled skips without raising
    corrupt = tmp_path / "corrupt.sqlite"
    corrupt.write_bytes(b"not a database")
    assert warm_paths(
        collections_path=corrupt, history_path=corrupt, cancelled=lambda: True
    ) == (False, False)
    # Even uncancelled, corrupt files are suppressed cleanly
    assert warm_paths(collections_path=corrupt, history_path=corrupt) == (False, False)


def test_newer_formats_supported_version() -> None:
    assert (
        _newer(99, supported=16) == "learning data version 99; this app reads up to 16"
    )
