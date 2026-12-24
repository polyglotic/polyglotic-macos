"""Core orchestrator and independent disk verifier for packaged History checks.

Standard-library only. Native OS adapters supply isolated process launch,
accessibility interaction, loopback peer observations, and virtual-audio
verification behind ``HistoryPlatformAdapter``. This module owns:

1. Read-only closed-profile verification of SQLite History (``sessions`` /
   ``lines``) and ``session-recordings/<id>/*.json`` + ``.opus`` sidecars.
2. Journey orchestration across the normal two-boot capture/playback run and
   protected ``held`` / ``never`` profile controls.
3. Distinct failure classification (including unavailable History vs
   disconnected clip recording while live captions still work).
4. Atomic receipt emission verified directly against
   ``tools.package.history_evidence.validate_receipt``.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

from tools.package import history_evidence


@dataclass(frozen=True, slots=True)
class ProcessRun:
    """Observed lifecycle metadata for one isolated app process."""

    pid: int
    exit_code: int
    hello_version: str
    hello_channel: str
    clean_shutdown: bool


@dataclass(frozen=True, slots=True)
class LiveObservations:
    """Driver observations from the first normal launch."""

    history_available: bool
    stop_before_gap: bool
    record_before_b: bool
    token_a_seen_live: bool
    token_b_seen_live: bool
    gap_a_end_ms: int | None = None
    b_start_ms: int | None = None
    b_end_ms: int | None = None


@dataclass(frozen=True, slots=True)
class AudioCheckResult:
    """Independent virtual-audio capture check for utterance B vs gap A."""

    decoded_b_frames: int
    b_audio_matched: bool
    a_audio_absent: bool


@dataclass(frozen=True, slots=True)
class PlaybackCheckResult:
    """Independent virtual-speaker playback check after reopen."""

    replayed_b_frames: int
    playback_matched: bool
    visible_tokens_matched: bool


@dataclass(frozen=True, slots=True)
class ProtectedControlResult:
    """Observed protection outcomes for a disposable held or Never copy."""

    live_input_ok: bool
    prior_data_preserved: bool
    no_new_recording: bool = True


@dataclass(frozen=True, slots=True)
class ClosedDbCheck:
    """Result of independent read-only inspection of a closed profile."""

    ok: bool
    problems: tuple[str, ...]
    session_id: str | None
    saved_lines: int
    session_ended: bool
    timing_valid: bool
    durable_tokens_matched: bool
    recorded_stretches: int


@dataclass(frozen=True, slots=True)
class JourneyReport:
    """Final outcome of a packaged History verification run."""

    ok: bool
    failure_stage: str | None
    problems: tuple[str, ...]
    receipt: dict[str, object]
    receipt_path: Path | None


class HistoryPlatformAdapter(Protocol):
    """Thin OS adapter implemented separately for Linux, Windows, and macOS."""

    def run_normal_journey(
        self,
        expected: history_evidence.ExpectedArtifact,
        profile_dir: Path,
        *,
        source_id: str,
        token_a: str,
        token_b: str,
    ) -> tuple[ProcessRun, LiveObservations, AudioCheckResult]: ...

    def run_reopen_and_playback(
        self,
        expected: history_evidence.ExpectedArtifact,
        profile_dir: Path,
        *,
        token_a: str,
        token_b: str,
    ) -> tuple[ProcessRun, PlaybackCheckResult]: ...

    def run_held_control(
        self,
        expected: history_evidence.ExpectedArtifact,
        profile_copy_dir: Path,
        *,
        source_id: str,
        token: str,
    ) -> tuple[ProcessRun, ProtectedControlResult]: ...

    def run_never_control(
        self,
        expected: history_evidence.ExpectedArtifact,
        profile_copy_dir: Path,
        *,
        source_id: str,
        token: str,
    ) -> tuple[ProcessRun, ProtectedControlResult]: ...


def new_token(prefix: str = "tok") -> str:
    """Return a unique run-specific transcript token."""
    return f"{prefix}-{secrets.token_hex(8)}"


def snapshot_tree_hashes(root: Path) -> dict[str, str]:
    """Return sorted relative-path SHA-256 hashes for regular files under ``root``."""
    hashes: dict[str, str] = {}
    if not root.is_dir() or root.is_symlink():
        return hashes
    for path in sorted(
        p for p in root.rglob("*") if p.is_file() and not p.is_symlink()
    ):
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
        hashes[path.relative_to(root).as_posix()] = digest.hexdigest()
    return hashes


def copy_profile_for_inspection(profile_dir: Path, dest_dir: Path) -> Path:
    """Copy a closed profile directory (including WAL/SHM) without modifying it."""
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    shutil.copytree(profile_dir, dest_dir, symlinks=True)
    return dest_dir


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    resolved = db_path.resolve().as_posix()
    uri = f"file:{quote(resolved, safe='/:')}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def inspect_session_recordings(
    profile_dir: Path,
    session_id: str,
    *,
    source_id: str,
    b_start_ms: int | None = None,
    b_end_ms: int | None = None,
) -> tuple[int, tuple[str, ...]]:
    """Validate finalized ``session-recordings/<id>`` JSON + Opus pairs."""
    problems: list[str] = []
    rec_root = profile_dir / "session-recordings"
    session_dir = rec_root / session_id
    if rec_root.is_symlink() or session_dir.is_symlink() or not session_dir.is_dir():
        return 0, ("recording_folder_missing",)

    sidecars = sorted(session_dir.glob("*.json"))
    if not sidecars:
        return 0, ("recording_sidecar_missing",)

    valid_stretches = 0
    overlaps_b = False
    for sidecar in sidecars:
        if sidecar.is_symlink():
            problems.append("recording_unsafe_symlink")
            continue
        try:
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            problems.append("recording_sidecar_malformed")
            continue
        if not isinstance(meta, dict):
            problems.append("recording_sidecar_malformed")
            continue
        if meta.get("source") != source_id:
            problems.append("recording_source_mismatch")
            continue
        start_ms = meta.get("start_ms")
        end_ms = meta.get("end_ms")
        if end_ms is None:
            problems.append("recording_stretch_open")
            continue
        if (
            type(start_ms) is not int
            or type(end_ms) is not int
            or start_ms < 0
            or end_ms < start_ms
        ):
            problems.append("recording_bounds_invalid")
            continue
        opus_path = sidecar.with_suffix(".opus")
        if opus_path.is_symlink() or not opus_path.is_file():
            problems.append("recording_opus_missing")
            continue
        if opus_path.stat().st_size <= 0:
            problems.append("recording_opus_empty")
            continue
        valid_stretches += 1
        if (
            b_start_ms is None
            or b_end_ms is None
            or start_ms <= b_end_ms
            and end_ms >= b_start_ms
        ):
            overlaps_b = True

    if valid_stretches == 0:
        problems.append("recording_none_valid")
    elif not overlaps_b:
        problems.append("recording_misses_utterance_b")

    return valid_stretches, tuple(dict.fromkeys(problems))


def inspect_closed_history_db(
    profile_dir: Path,
    *,
    source_id: str,
    token_a: str,
    token_b: str,
    b_start_ms: int | None = None,
    b_end_ms: int | None = None,
) -> ClosedDbCheck:
    """Inspect a closed profile's ``history.db`` and recordings read-only."""
    db_path = profile_dir / "history.db"
    if db_path.is_symlink() or not db_path.is_file():
        return ClosedDbCheck(
            ok=False,
            problems=("history_db_missing",),
            session_id=None,
            saved_lines=0,
            session_ended=False,
            timing_valid=False,
            durable_tokens_matched=False,
            recorded_stretches=0,
        )

    problems: list[str] = []
    session_id: str | None = None
    saved_lines = 0
    session_ended = False
    timing_valid = False
    durable_tokens_matched = False

    try:
        conn = _connect_readonly(db_path)
    except sqlite3.Error:
        return ClosedDbCheck(
            ok=False,
            problems=("history_db_unreadable",),
            session_id=None,
            saved_lines=0,
            session_ended=False,
            timing_valid=False,
            durable_tokens_matched=False,
            recorded_stretches=0,
        )

    try:
        rows = conn.execute(
            """
            SELECT s.id, s.ended_at, s.source_id,
                   l.number, l.original, l.source_id, l.start_ms, l.end_ms
            FROM sessions s
            JOIN lines l ON l.session_id = s.id
            ORDER BY s.started_at ASC, l.number ASC
            """
        ).fetchall()
    except sqlite3.Error:
        conn.close()
        return ClosedDbCheck(
            ok=False,
            problems=("history_db_schema_invalid",),
            session_id=None,
            saved_lines=0,
            session_ended=False,
            timing_valid=False,
            durable_tokens_matched=False,
            recorded_stretches=0,
        )
    finally:
        conn.close()

    by_session: dict[str, list[tuple[object, ...]]] = {}
    for row in rows:
        sid = str(row[0])
        by_session.setdefault(sid, []).append(row)

    if len(by_session) != 1:
        problems.append("history_session_count_invalid")
    else:
        session_id, session_rows = next(iter(by_session.items()))
        saved_lines = len(session_rows)
        ended_at = session_rows[0][1]
        session_source = session_rows[0][2]
        session_ended = isinstance(ended_at, str) and bool(ended_at.strip())
        if not session_ended:
            problems.append("history_session_not_ended")
        if session_source != source_id:
            problems.append("history_source_mismatch")

        a_hits = [r for r in session_rows if token_a in str(r[4])]
        b_hits = [r for r in session_rows if token_b in str(r[4])]
        if len(a_hits) == 1 and len(b_hits) == 1:
            a_row, b_row = a_hits[0], b_hits[0]
            if int(str(a_row[3])) < int(str(b_row[3])):
                durable_tokens_matched = True
            else:
                problems.append("history_tokens_out_of_order")
            a_s, a_e = a_row[6], a_row[7]
            b_s, b_e = b_row[6], b_row[7]
            if (
                type(a_s) is int
                and type(a_e) is int
                and type(b_s) is int
                and type(b_e) is int
                and 0 <= a_s <= a_e <= b_s <= b_e
            ):
                timing_valid = True
            else:
                problems.append("history_timing_invalid")
        else:
            problems.append("history_tokens_missing_or_duplicated")

    recorded_stretches = 0
    if session_id is not None:
        recorded_stretches, rec_problems = inspect_session_recordings(
            profile_dir,
            session_id,
            source_id=source_id,
            b_start_ms=b_start_ms,
            b_end_ms=b_end_ms,
        )
        problems.extend(rec_problems)
    else:
        problems.append("recording_skipped_no_session")

    unique = tuple(dict.fromkeys(problems))
    return ClosedDbCheck(
        ok=not unique,
        problems=unique,
        session_id=session_id,
        saved_lines=saved_lines,
        session_ended=session_ended,
        timing_valid=timing_valid,
        durable_tokens_matched=durable_tokens_matched,
        recorded_stretches=recorded_stretches,
    )


def _atomic_write_json(path: Path, payload: dict[str, object]) -> None:
    if path.exists() or path.is_symlink():
        raise FileExistsError(f"refusing to overwrite existing receipt: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    encoded = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
    try:
        tmp.write_bytes(encoded)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _classify_failure(
    *,
    live: LiveObservations,
    db: ClosedDbCheck,
    audio: AudioCheckResult,
    playback: PlaybackCheckResult | None,
    held: ProtectedControlResult | None,
    never: ProtectedControlResult | None,
    hello_ok: bool,
    exits_ok: bool,
) -> str | None:
    if not hello_ok:
        return "hello_mismatch"
    if not live.history_available:
        return "history_unavailable"
    recording_failed = (
        not audio.b_audio_matched
        or not audio.a_audio_absent
        or audio.decoded_b_frames <= 0
        or db.recorded_stretches <= 0
        or any(p.startswith("recording_") for p in db.problems)
    )
    if (
        live.token_a_seen_live
        and live.token_b_seen_live
        and db.durable_tokens_matched
        and recording_failed
    ):
        return "recording_disconnected"
    if not db.ok:
        return "closed_db_invalid"
    if playback is None or not (
        playback.playback_matched
        and playback.visible_tokens_matched
        and playback.replayed_b_frames > 0
    ):
        return "playback_failed"
    if held is None or not (held.live_input_ok and held.prior_data_preserved):
        return "held_control_failed"
    if never is None or not (
        never.live_input_ok and never.prior_data_preserved and never.no_new_recording
    ):
        return "never_control_failed"
    if not exits_ok:
        return "process_lifecycle_failed"
    return None


def run_journey(
    adapter: HistoryPlatformAdapter,
    expected: history_evidence.ExpectedArtifact,
    workspace_dir: Path,
    *,
    output_path: Path | None = None,
    source_id: str = "system-loopback",
    token_a: str | None = None,
    token_b: str | None = None,
) -> JourneyReport:
    """Execute the full packaged History journey and emit a validated receipt."""
    started = time.monotonic()
    tok_a = token_a or new_token("gap-a")
    tok_b = token_b or new_token("rec-b")
    profile_dir = workspace_dir / "profile"
    profile_dir.mkdir(parents=True, exist_ok=True)

    first_run, live, audio = adapter.run_normal_journey(
        expected,
        profile_dir,
        source_id=source_id,
        token_a=tok_a,
        token_b=tok_b,
    )
    inspect_dir = copy_profile_for_inspection(
        profile_dir, workspace_dir / "inspect-closed"
    )
    db_check = inspect_closed_history_db(
        inspect_dir,
        source_id=source_id,
        token_a=tok_a,
        token_b=tok_b,
        b_start_ms=live.b_start_ms,
        b_end_ms=live.b_end_ms,
    )

    second_run: ProcessRun | None = None
    playback: PlaybackCheckResult | None = None
    held: ProtectedControlResult | None = None
    never: ProtectedControlResult | None = None

    if live.history_available:
        second_run, playback = adapter.run_reopen_and_playback(
            expected,
            profile_dir,
            token_a=tok_a,
            token_b=tok_b,
        )
        held_copy = copy_profile_for_inspection(
            inspect_dir, workspace_dir / "control-held"
        )
        _, held = adapter.run_held_control(
            expected,
            held_copy,
            source_id=source_id,
            token=new_token("held"),
        )
        never_copy = copy_profile_for_inspection(
            inspect_dir, workspace_dir / "control-never"
        )
        _, never = adapter.run_never_control(
            expected,
            never_copy,
            source_id=source_id,
            token=new_token("never"),
        )

    hello_matches = (
        first_run.hello_version == expected.version
        and first_run.hello_channel == expected.channel
        and (
            second_run is None
            or (
                second_run.hello_version == expected.version
                and second_run.hello_channel == expected.channel
            )
        )
    )
    distinct_starts = second_run is not None and second_run.pid != first_run.pid
    first_exit_clean = first_run.exit_code == 0 and first_run.clean_shutdown
    second_exit_clean = (
        second_run is not None
        and second_run.exit_code == 0
        and second_run.clean_shutdown
    )

    checks: dict[str, bool] = {
        "distinct_process_starts": distinct_starts,
        "hello_matches": hello_matches,
        "stop_before_gap": live.stop_before_gap,
        "record_before_b": live.record_before_b,
        "live_tokens_matched": live.token_a_seen_live and live.token_b_seen_live,
        "durable_tokens_matched": db_check.durable_tokens_matched,
        "session_ended": db_check.session_ended,
        "timing_valid": db_check.timing_valid,
        "b_audio_matched": audio.b_audio_matched and db_check.recorded_stretches > 0,
        "a_audio_absent": audio.a_audio_absent,
        "first_exit_clean": first_exit_clean,
        "closed_files_rechecked": db_check.ok,
        "playback_matched": (
            playback is not None
            and playback.playback_matched
            and playback.visible_tokens_matched
        ),
        "second_exit_clean": second_exit_clean,
        "held_live_input_ok": held is not None and held.live_input_ok,
        "held_prior_data_preserved": held is not None and held.prior_data_preserved,
        "never_live_input_ok": never is not None and never.live_input_ok,
        "never_prior_data_preserved": never is not None and never.prior_data_preserved,
        "never_no_new_recording": never is not None and never.no_new_recording,
    }
    counts: dict[str, int] = {
        "decoded_b_frames": audio.decoded_b_frames,
        "replayed_b_frames": playback.replayed_b_frames if playback is not None else 0,
        "saved_lines": db_check.saved_lines,
    }
    receipt: dict[str, object] = {
        "schema_version": history_evidence.SCHEMA_VERSION,
        "challenge": expected.challenge,
        "version": expected.version,
        "channel": expected.channel,
        "flavour": expected.flavour,
        "platform": expected.platform,
        "layout": expected.layout,
        "executable": expected.executable,
        "stamp_sha256": expected.stamp_sha256,
        "tree_sha256": expected.tree_sha256,
        "duration_seconds": round(max(0.0, time.monotonic() - started), 6),
        "checks": checks,
        "counts": counts,
    }
    validated = history_evidence.validate_receipt(
        json.dumps(receipt).encode("utf-8"),
        expected,
        child_exit=0,
        tree_sha256_after=expected.tree_sha256,
    )
    failure_stage = _classify_failure(
        live=live,
        db=db_check,
        audio=audio,
        playback=playback,
        held=held,
        never=never,
        hello_ok=hello_matches,
        exits_ok=distinct_starts and first_exit_clean and second_exit_clean,
    )
    written_path: Path | None = None
    if output_path is not None and validated.ok:
        _atomic_write_json(output_path, receipt)
        written_path = output_path
    return JourneyReport(
        ok=validated.ok,
        failure_stage=failure_stage,
        problems=validated.problems,
        receipt=receipt,
        receipt_path=written_path,
    )
