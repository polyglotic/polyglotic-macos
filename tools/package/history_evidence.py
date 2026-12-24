"""Strict receipt contract for packaged History survival evidence.

Standard-library only so packaging and promotion parents can bind a fresh
external verification run to immutable staged bytes, reject malformed,
stale, or incomplete results, and emit sanitized summaries with no raw
paths, payloads, audio, tokens, or identities.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import secrets
import stat
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
CHALLENGE_BYTES = 32
RECEIPT_MAX_BYTES = 256_000
DEFAULT_TIMEOUT_SECONDS = 300.0
STAMP_RELPATH = "polyglotic_desktop/release.json"

REQUIRED_CHECKS: frozenset[str] = frozenset(
    {
        "distinct_process_starts",
        "hello_matches",
        "stop_before_gap",
        "record_before_b",
        "live_tokens_matched",
        "durable_tokens_matched",
        "session_ended",
        "timing_valid",
        "b_audio_matched",
        "a_audio_absent",
        "first_exit_clean",
        "closed_files_rechecked",
        "playback_matched",
        "second_exit_clean",
        "held_live_input_ok",
        "held_prior_data_preserved",
        "never_live_input_ok",
        "never_prior_data_preserved",
        "never_no_new_recording",
    }
)

REQUIRED_COUNTS: frozenset[str] = frozenset(
    {"decoded_b_frames", "replayed_b_frames", "saved_lines"}
)

_BINDING_FIELDS: tuple[str, ...] = (
    "challenge",
    "version",
    "channel",
    "flavour",
    "platform",
    "layout",
    "executable",
    "stamp_sha256",
    "tree_sha256",
)

_ALLOWED_TOP_FIELDS: frozenset[str] = frozenset(
    {"schema_version", *_BINDING_FIELDS, "checks", "counts", "duration_seconds"}
)


@dataclass(frozen=True, slots=True)
class ExpectedArtifact:
    """Binding facts owned by the build or promotion parent."""

    version: str
    channel: str
    flavour: str
    platform: str
    layout: str
    executable: str
    stamp_sha256: str
    tree_sha256: str
    challenge: str


@dataclass(frozen=True, slots=True)
class EvidenceResult:
    """Sanitized outcome suitable for summary JSON and exit decisions."""

    problems: tuple[str, ...]
    summary: dict[str, object]

    @property
    def ok(self) -> bool:
        return not self.problems


def new_challenge() -> str:
    """Return a fresh random challenge hex string for one invocation."""
    return secrets.token_hex(CHALLENGE_BYTES)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = value
    return out


def _reject_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token}")


def _strict_loads(raw: bytes) -> dict[str, Any]:
    if len(raw) > RECEIPT_MAX_BYTES:
        raise ValueError("receipt exceeds size limit")
    text = raw.decode("utf-8")
    parsed = json.loads(
        text,
        object_pairs_hook=_unique_object,
        parse_constant=_reject_constant,
    )
    if not isinstance(parsed, dict):
        raise TypeError("receipt root must be an object")
    return parsed


def _is_strict_int(value: object) -> bool:
    return type(value) is int


def _is_finite_nonneg_number(value: object) -> bool:
    if type(value) is bool or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and value >= 0


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def _update_record(digest: Any, parts: Sequence[str]) -> None:
    for part in parts:
        encoded = part.encode("utf-8")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)


def digest_tree(root: Path) -> str:
    """Compute an ordered SHA-256 digest of a staged directory tree.

    Includes relative POSIX paths, entry types, permission modes, regular
    file byte hashes/sizes, and internal symlink targets. Rejects root
    symlinks, escaping symlinks, and special filesystem entries.
    """
    if root.is_symlink() or not root.is_dir():
        raise ValueError("history_invalid_artifact")
    resolved_root = root.resolve()
    entries: list[tuple[str, str, Path]] = []
    for current_dir, dir_names, file_names in os.walk(root, followlinks=False):
        current = Path(current_dir)
        dir_names.sort()
        file_names.sort()
        for name in dir_names:
            path = current / name
            rel = path.relative_to(root).as_posix()
            kind = "l" if path.is_symlink() else "d"
            entries.append((rel, kind, path))
        for name in file_names:
            path = current / name
            rel = path.relative_to(root).as_posix()
            st = path.lstat()
            if stat.S_ISLNK(st.st_mode):
                kind = "l"
            elif stat.S_ISREG(st.st_mode):
                kind = "f"
            else:
                raise ValueError("history_special_entry")
            entries.append((rel, kind, path))

    entries.sort(key=lambda item: item[0])
    digest = hashlib.sha256()
    _update_record(digest, ("tree-v1",))
    for rel, kind, path in entries:
        st = path.lstat()
        mode = f"{stat.S_IMODE(st.st_mode):04o}"
        if kind == "d":
            _update_record(digest, ("d", rel, mode))
        elif kind == "l":
            target = os.readlink(path)
            if os.path.isabs(target):
                raise ValueError("history_unsafe_link")
            resolved_target = (path.parent / target).resolve(strict=False)
            if (
                resolved_target != resolved_root
                and resolved_root not in resolved_target.parents
            ):
                raise ValueError("history_unsafe_link")
            _update_record(digest, ("l", rel, mode, target))
        else:
            file_hash, file_size = _sha256_file(path)
            _update_record(digest, ("f", rel, mode, str(file_size), file_hash))
    return digest.hexdigest()


def read_embedded_stamp(folder: Path, code_dir: str) -> tuple[dict[str, object], str]:
    """Read and hash the embedded release stamp inside a staged app folder."""
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("history_invalid_artifact")
    resolved_root = folder.resolve()
    stamp_path = folder / code_dir / STAMP_RELPATH
    if stamp_path.is_symlink() or not stamp_path.is_file():
        raise ValueError("history_missing_stamp")
    if resolved_root not in stamp_path.resolve().parents:
        raise ValueError("history_unsafe_link")
    raw = stamp_path.read_bytes()
    try:
        parsed = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
        if not isinstance(parsed, dict):
            raise TypeError("stamp root must be an object")
    except (UnicodeDecodeError, ValueError, TypeError) as exc:
        raise ValueError("history_invalid_stamp") from exc
    version = parsed.get("version")
    channel = parsed.get("channel")
    flavour = parsed.get("flavour", "release")
    if (
        not isinstance(version, str)
        or not version
        or not isinstance(channel, str)
        or not channel
        or not isinstance(flavour, str)
        or not flavour
    ):
        raise ValueError("history_invalid_stamp")
    return parsed, hashlib.sha256(raw).hexdigest()


def expected_artifact(
    folder: Path,
    *,
    code_dir: str,
    executable: str,
    layout: str,
    platform: str,
    version: str,
    channel: str,
    flavour: str,
    challenge: str,
) -> ExpectedArtifact:
    """Bind expected identity and staged tree digest before running the probe."""
    stamp_fields, stamp_sha256 = read_embedded_stamp(folder, code_dir)
    actual_flavour = stamp_fields.get("flavour", "release")
    if (
        stamp_fields.get("version") != version
        or stamp_fields.get("channel") != channel
        or actual_flavour != flavour
    ):
        raise ValueError("history_stamp_mismatch")
    exe_path = folder / executable
    if exe_path.is_symlink() or not exe_path.is_file():
        raise ValueError("history_missing_executable")
    if folder.resolve() not in exe_path.resolve().parents:
        raise ValueError("history_unsafe_link")
    tree_sha256 = digest_tree(folder)
    return ExpectedArtifact(
        version=version,
        channel=channel,
        flavour=flavour,
        platform=platform,
        layout=layout,
        executable=executable,
        stamp_sha256=stamp_sha256,
        tree_sha256=tree_sha256,
        challenge=challenge,
    )


def _sanitized_summary(
    problems: tuple[str, ...],
    expected: ExpectedArtifact,
    *,
    counts: dict[str, int] | None = None,
    duration_seconds: float | None = None,
) -> dict[str, object]:
    summary: dict[str, object] = {
        "status": "passed" if not problems else "failed",
        "schema_version": SCHEMA_VERSION,
        "challenge": expected.challenge,
        "stamp_sha256": expected.stamp_sha256,
        "tree_sha256": expected.tree_sha256,
        "problems": list(problems),
    }
    if counts is not None:
        summary["counts"] = dict(counts)
    if duration_seconds is not None:
        summary["duration_seconds"] = duration_seconds
    return summary


def _fail(expected: ExpectedArtifact, *codes: str) -> EvidenceResult:
    unique = tuple(dict.fromkeys(codes))
    return EvidenceResult(unique, _sanitized_summary(unique, expected))


def validate_receipt(
    raw: bytes,
    expected: ExpectedArtifact,
    *,
    child_exit: int | None = 0,
    tree_sha256_after: str | None = None,
    timed_out: bool = False,
) -> EvidenceResult:
    """Validate raw receipt JSON bytes against parent-owned expectations."""
    problems: list[str] = []
    if timed_out:
        problems.append("history_timeout")
    if child_exit is None or type(child_exit) is not int or child_exit != 0:
        problems.append("history_child_failed")
    if tree_sha256_after is not None and tree_sha256_after != expected.tree_sha256:
        problems.append("history_artifact_changed")
    if problems:
        return _fail(expected, *problems)

    try:
        data = _strict_loads(raw)
    except (UnicodeDecodeError, ValueError, TypeError):
        return _fail(expected, "history_malformed_receipt")

    if set(data.keys()) != _ALLOWED_TOP_FIELDS:
        return _fail(expected, "history_unexpected_fields")

    schema = data["schema_version"]
    if not _is_strict_int(schema) or schema != SCHEMA_VERSION:
        problems.append("history_schema_mismatch")

    for field in _BINDING_FIELDS:
        actual = data[field]
        want = getattr(expected, field)
        if type(actual) is not str or actual != want:
            problems.append(f"history_{field}_mismatch")

    duration = data["duration_seconds"]
    if not _is_finite_nonneg_number(duration):
        problems.append("history_invalid_duration")

    checks = data["checks"]
    if not isinstance(checks, dict) or set(checks.keys()) != REQUIRED_CHECKS:
        problems.append("history_missing_checks")
    else:
        for name in sorted(REQUIRED_CHECKS):
            if checks[name] is not True:
                problems.append(f"history_check_failed:{name}")

    counts_raw = data["counts"]
    clean_counts: dict[str, int] | None = None
    if not isinstance(counts_raw, dict) or set(counts_raw.keys()) != REQUIRED_COUNTS:
        problems.append("history_missing_counts")
    else:
        clean_counts = {}
        for name in sorted(REQUIRED_COUNTS):
            val = counts_raw[name]
            if not _is_strict_int(val) or val <= 0:
                problems.append(f"history_invalid_count:{name}")
            else:
                clean_counts[name] = val

    unique = tuple(dict.fromkeys(problems))
    return EvidenceResult(
        unique,
        _sanitized_summary(
            unique,
            expected,
            counts=clean_counts if not unique else None,
            duration_seconds=float(duration) if not unique else None,
        ),
    )


def validate_receipt_file(
    path: Path | None,
    expected: ExpectedArtifact,
    *,
    child_exit: int | None = 0,
    tree_sha256_after: str | None = None,
    timed_out: bool = False,
) -> EvidenceResult:
    """Read and validate a receipt file, failing closed when absent or invalid."""
    if timed_out:
        return _fail(expected, "history_timeout")
    if child_exit is None or type(child_exit) is not int or child_exit != 0:
        return _fail(expected, "history_child_failed")
    if tree_sha256_after is not None and tree_sha256_after != expected.tree_sha256:
        return _fail(expected, "history_artifact_changed")
    if path is None or path.is_symlink() or not path.is_file():
        return _fail(expected, "history_missing_receipt")
    try:
        raw = path.read_bytes()
    except OSError:
        return _fail(expected, "history_missing_receipt")
    return validate_receipt(
        raw,
        expected,
        child_exit=child_exit,
        tree_sha256_after=tree_sha256_after,
        timed_out=timed_out,
    )


def run_probe(
    driver: Sequence[str],
    expected: ExpectedArtifact,
    output_path: Path,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    tree_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> EvidenceResult:
    """Execute the external driver and validate its fresh single-output receipt."""
    if output_path.exists() or output_path.is_symlink():
        return _fail(expected, "history_stale_output")
    try:
        completed = subprocess.run(
            list(driver),
            check=False,
            capture_output=True,
            timeout=timeout_seconds,
            env=dict(env) if env is not None else None,
        )
    except subprocess.TimeoutExpired:
        return _fail(expected, "history_timeout")
    except OSError:
        return _fail(expected, "history_driver_unavailable")

    tree_after: str | None = None
    if tree_root is not None:
        try:
            tree_after = digest_tree(tree_root)
        except (OSError, ValueError):
            return _fail(expected, "history_artifact_changed")

    return validate_receipt_file(
        output_path,
        expected,
        child_exit=completed.returncode,
        tree_sha256_after=tree_after,
    )
