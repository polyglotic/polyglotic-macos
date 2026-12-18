"""Check release-parity evidence at one commit.

The evidence directory contains an owner-maintained ``policy.json`` and a
producer-maintained ``index.json``.  Policy binds a matrix row number to all
four canonical cells, required states and checks, and whether states are
``pictured``. Optional requirements are
``timing`` and ``byte_comparison``. A changed row cannot silently inherit an
old mapping. Every artifact must also occur in ``COMMIT/manifest.json`` with
that producer commit and its content hash.

``evidence`` is a list of records with ``kind``, ``row``, ``commit``, ``result``
and an artifact ``path`` plus ``sha256``.  State evidence also has ``state``;
captures have ``theme`` (light/dark) and ``text_size`` (smallest/largest), and
visual judgements have ``aspects`` containing layout, hierarchy and words.
Kinds are capture, mock, judgement, behaviour, check, timing, reference and
byte_comparison.  Behaviour/check evidence is deliberately row-scoped even
when two rows share a capture.  Replacements may be documented with a
``replacement_source`` string, but do not relax the other requirements.
Manifest entries contain the hash and every producing record semantic field.
Timing artifacts are JSON results containing ``measured_ms`` and ``machine``;
byte-comparison artifacts name two files whose bytes are compared here.

Runnable assembly example (all commands exist in this checkout)::

    QT_QPA_PLATFORM=offscreen uv run python -m tools.ui_lab --out build/ui-lab --only w3_sentence_saved
    mkdir -p build/parity-evidence/$(git rev-parse HEAD)
    printf '{"rows":{}}\n' > build/parity-evidence/policy.json
    printf '{"evidence":[]}\n' > build/parity-evidence/index.json
    printf '{"commit":"%s","files":{}}\n' "$(git rev-parse HEAD)" > build/parity-evidence/$(git rev-parse HEAD)/manifest.json
    uv run python -m tools.parity_evidence --matrix PARITY.md --evidence build/parity-evidence --commit $(git rev-parse HEAD)

Deleting the judgement or behaviour record demonstrates the corresponding
diagnostic; passing another checkout's SHA to ``--commit`` demonstrates the
foreign-SHA/stale-manifest rejection.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

INDEX_PATH = Path("index.json")
POLICY_PATH = Path("policy.json")
KINDS = {
    "capture",
    "mock",
    "judgement",
    "behaviour",
    "check",
    "timing",
    "reference",
    "byte_comparison",
}
VARIANTS = {
    (theme, size) for theme in ("light", "dark") for size in ("smallest", "largest")
}
ROW_RE = re.compile(r"^\s*\|\s*(\d+)\s*\|")
RELEASE_STATES = {
    3: ["w3_sentence_saved"],
    6: ["w1_side_saved"],
    11: ["w1_side_show_line"],
    12: ["w1_side_review_end"],
    24: ["w4_session_saved_marks"],
    33: ["w4_words_sentence_edited"],
    50: ["w4_settings_sessions_delete", "w4_settings_sessions_deleted"],
    66: [
        "w4_learning_pack_offer",
        "w4_learning_pack_downloading",
        "w4_learning_pack_failed",
        "w4_learning_pack_installed",
        "w4_learning_pack_none_yet",
        "w4_learning_pack_unchecked",
        "w4_learning_pack_recorded",
    ],
    107: ["w1_end_kept"],
    108: ["w1_end_not_kept"],
}
SHARED_STATE_ROWS = {86: 12, 102: 33, 109: 107, 110: 108}
# Keep the retained Settings crosswalk bindings. Row 42 follows the seven
# Settings groups, working search, and global Word links (#2088).
# The other revised rows carry their own requirements below or in the owner policy.
# Retired rows do not map to an active requirement.
AS_TODAY_ROWS = {52, 56, 59}
RETIRED_ROWS = {
    43: "retired by crosswalk 1787 (2026-12-04): 1680 deletes settings_marks.py,"
    " PresetLine and PresetsPanel; a choice saves when made",
    46: "retired by crosswalk 1787 (2026-12-04): Settings uses seven groups and"
    " search; there is no separate More list",
    58: "retired from Settings by crosswalk 1787:"
    " presets and non-Instant timing modes were removed (caption"
    " window controls live in each caption window's settings popover and the"
    " Caption contrast row), Listening goes to Home's Sound card, Dictation"
    " goes to Keyboard shortcuts",
}
RELEASE_CHECKS = {
    47: ["retention_controls", "one_ask_before_quitting", "no_calls_line"],
    106: ["anki_export", "anki_byte_comparison"],
    109: ["no_special_dialog"],
    110: ["no_special_dialog"],
}
RETENTION_STATE = "w4_settings_sessions"
ROW_42_STATE = "w4_settings"
ROW_42_CHECKS = {
    "five_accordion_sections_in_order",
    "working_search_field",
    "no_preset_band",
    "no_more_list",
}
ROW_4_STATE = "w1_line_unsaved_undo"
ROW_4_CHECKS = {"second_press_removal", "undo_restoration"}
ROW_6_CHECKS = {"zero_px_movement", "drawing_within_budget"}
ROW_11_CHECKS = {"show_line"}
SAVED_MARKS_STATE = "w4_session_saved_marks"
SAVED_MARKS_CHECKS = {"marks_right_edge", "bracket_stepping"}
TIMING_POLICY = {
    4: {"30": (30.0, "reference")},
    6: {"30": (30.0, "reference")},
    11: {"50": (50.0, "reference")},
    24: {"16": (16.0, "reference")},
    42: {"37.5": (37.5, "reference")},
    47: {"16": (16.0, "gpubox"), "50": (50.0, "gpubox")},
}
MANIFEST_FIELDS = (
    "row",
    "kind",
    "state",
    "name",
    "theme",
    "text_size",
    "result",
    "aspects",
    "capture_sha256",
    "mock_sha256",
)


class InputError(ValueError):
    """The matrix or evidence index is unusable."""


class AbsentDocument(Exception):
    """An optional document was absent at discovery, before any read attempt."""


@dataclass
class Work:
    index_passes: int = 0
    evidence_traversals: int = 0
    hash_reads: int = 0


def matrix_rows(text: str) -> dict[int, str]:
    rows: dict[int, str] = {}
    for line in text.splitlines():
        match = ROW_RE.match(line)
        if not match:
            continue
        number = int(match.group(1))
        cells = _matrix_cells(line)
        if len(cells) != 4 or any(not cell for cell in cells):
            raise InputError(
                f"matrix row {number} must have a number and four non-empty canonical cells"
            )
        if number in rows:
            raise InputError(f"matrix has duplicate row {number}")
        rows[number] = line
    if not rows:
        raise InputError("matrix has no numbered Markdown table rows")
    return rows


def _matrix_cells(line: str) -> list[str]:
    """Return the four canonical cells: mock, lab, unit and row checks."""
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    return cells[1:]


def _object(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise InputError(f"{where} must be an object")
    return value


def load_index(
    read_text: Callable[[Path], str], work: Work
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    work.index_passes += 1
    try:
        raw = json.loads(read_text(INDEX_PATH))
    except AbsentDocument:
        has_index = False
        evidence = []
    except (OSError, json.JSONDecodeError) as exc:
        raise InputError(f"cannot read evidence index: {exc}") from exc
    else:
        has_index = True
        evidence = _object(raw, "index").get("evidence", [])
    if not isinstance(evidence, list):
        raise InputError("index evidence must be a list")
    try:
        policy = _object(json.loads(read_text(POLICY_PATH)), "policy")
        rows = _object(policy.get("rows"), "policy rows")
    except AbsentDocument as exc:
        if not has_index:
            return {}, evidence
        raise InputError("cannot read owner policy: policy.json is missing") from exc
    except (OSError, json.JSONDecodeError, InputError) as exc:
        raise InputError(f"cannot read owner policy: {exc}") from exc
    return rows, evidence


def check(matrix: Path, directory: Path, commit: str) -> tuple[bool, list[str], Work]:
    try:
        text = matrix.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"cannot read matrix: {exc}") from exc

    def read_text(relative: Path) -> str:
        path = directory / relative
        # The two optional documents use Path.exists() semantics even when
        # the root is a regular file or a link cannot be resolved.
        if relative in (INDEX_PATH, POLICY_PATH) and not path.exists():
            raise AbsentDocument(path)
        return path.read_text(encoding="utf-8")

    return validate(
        text,
        commit,
        read_text,
        lambda relative: (directory / relative).is_file(),
        lambda relative: (directory / relative).read_bytes(),
    )


def validate(
    matrix: str,
    commit: str,
    read_text: Callable[[Path], str],
    is_file: Callable[[Path], bool],
    read_bytes: Callable[[Path], bytes],
) -> tuple[bool, list[str], Work]:
    """Validate relative evidence paths and hash each distinct artifact once.

    Only initial absence of the index or policy raises AbsentDocument.
    Once found, a document must be readable even if every row is retired.
    Each use requires a regular file, including when rows share an artifact.
    """
    rows = matrix_rows(matrix)
    work = Work()
    bindings, evidence = load_index(read_text, work)
    messages: list[str] = []
    hashes: dict[Path, str] = {}

    def digest(path: Path) -> str | None:
        # A shared export can disappear between comparisons. Cache only its digest.
        if not is_file(path):
            return None
        if path not in hashes:
            hashes[path] = hashlib.sha256(read_bytes(path)).hexdigest()
            work.hash_reads += 1
        return hashes[path]

    artifact_uses: dict[Path, tuple[Any, ...]] = {}
    producer_files: dict[str, dict[str, Any]] | None = None
    evidence_index: dict[tuple[int, str | None, str], list[dict[str, Any]]] = (
        defaultdict(list)
    )
    seen: dict[tuple[Any, ...], tuple[bool, object, object]] = {}
    work.evidence_traversals += 1
    # Policy, not supplied evidence, declares states. A referencing row must resolve its
    # state from that declaration; it cannot make a state valid by naming it too.
    owner_states: dict[int, set[str]] = defaultdict(set)
    for row_key, candidate in bindings.items():
        if not isinstance(candidate, dict) or not str(row_key).isdigit():
            continue
        row_number = int(row_key)
        if row_number in SHARED_STATE_ROWS:
            continue
        for state_name in candidate.get("states", []):
            if isinstance(state_name, str):
                owner_states[row_number].add(state_name)

    for pos, record in enumerate(evidence, 1):
        if not isinstance(record, dict):
            messages.append(f"index evidence {pos}: must be an object")
            continue
        kind = record.get("kind")
        row = record.get("row")
        state = record.get("state")
        if kind not in KINDS or not isinstance(row, int):
            messages.append(f"index evidence {pos}: invalid kind or row")
            continue
        if state is not None and state not in owner_states.get(row, set()):
            # Behaviour is intentionally recorded against the referencing row,
            # but its state still comes from the declared owner.
            source = SHARED_STATE_ROWS.get(row)
            shared_behaviour = kind == "behaviour" and state in owner_states.get(
                source or -1, set()
            )
            if shared_behaviour:
                pass
            else:
                messages.append(f"row {row} state {state}: unmapped state")
                continue
        result = record.get("result") == "pass"
        key = (
            row,
            state,
            kind,
            record.get("name"),
            record.get("theme"),
            record.get("text_size"),
        )
        signature = (result, record.get("path"), record.get("sha256"))
        if key in seen:
            messages.append(
                f"row {row} state {state or '-'}: conflicting duplicate {kind}"
            )
            continue
        seen[key] = signature
        if record.get("producer_sha") != commit:
            messages.append(
                f"row {row} state {state or '-'}: {kind} has foreign producer SHA"
            )
            continue
        relative = record.get("path")
        expected = record.get("sha256")
        if not isinstance(relative, str) or not isinstance(expected, str):
            messages.append(
                f"row {row} state {state or '-'}: {kind} has no artifact/hash"
            )
            continue
        artifact_name = _manifest_name(relative, commit)
        if artifact_name is None:
            messages.append(
                f"row {row} state {state or '-'}: artifact path is not under producer SHA"
            )
            continue
        artifact = Path(relative)
        use = (
            kind,
            state,
            record.get("theme"),
            record.get("text_size"),
            row
            if kind in {"behaviour", "check", "timing", "byte_comparison"}
            else None,
            record.get("name"),
        )
        if producer_files is None:
            manifest_path = Path(commit) / "manifest.json"
            try:
                manifest = _object(
                    json.loads(read_text(manifest_path)),
                    "producer manifest",
                )
                files = manifest.get("files")
                if manifest.get("commit") != commit or not isinstance(files, dict):
                    raise InputError("producer manifest has wrong commit or files")
                if not all(
                    isinstance(key, str)
                    and isinstance(value, dict)
                    and isinstance(value.get("sha256"), str)
                    for key, value in files.items()
                ):
                    raise InputError(
                        "producer manifest files must contain provenance objects"
                    )
                producer_files = files
            except (OSError, json.JSONDecodeError, InputError) as exc:
                messages.append(f"producer manifest {commit}: {exc}")
                producer_files = {}
        manifest_entry = producer_files.get(artifact_name)
        if not manifest_entry or manifest_entry.get("sha256") != expected:
            messages.append(
                f"row {row} state {state or '-'}: artifact absent or stale in producer manifest"
            )
            continue
        if any(
            manifest_entry.get(field) != record.get(field) for field in MANIFEST_FIELDS
        ):
            if manifest_entry.get("row") != row:
                messages.append(
                    f"row {row} state {state or '-'}: artifact reused for distinct evidence"
                )
            messages.append(
                f"row {row} state {state or '-'}: producer manifest provenance mismatch"
            )
            continue
        previous_use = artifact_uses.setdefault(artifact, use)
        if previous_use != use:
            messages.append(
                f"row {row} state {state or '-'}: artifact reused for distinct evidence"
            )
            continue
        actual_hash = digest(artifact)
        if actual_hash is None:
            messages.append(
                f"row {row} state {state or '-'}: missing artifact {relative}"
            )
            continue
        if actual_hash != expected:
            messages.append(
                f"row {row} state {state or '-'}: stale hash for {relative}"
            )
            continue
        if not result:
            messages.append(
                f"row {row} state {state or '-'}: failed {kind}{_named(record)}"
            )
        evidence_index[(record["row"], record.get("state"), record["kind"])].append(
            record
        )

    for row, text in rows.items():
        binding = bindings.get(str(row))
        if row in RETIRED_ROWS:
            # A retired row is neither missing nor passing; it only must not
            # come back as an as-today requirement.
            mapped = isinstance(binding, dict) and (
                binding.get("as_today") or binding.get("reference_844")
            )
            if row in AS_TODAY_ROWS or mapped:
                messages.append(
                    f"row {row}: retired, but still mapped as an as-today requirement"
                )
            continue
        if not isinstance(binding, dict):
            messages.append(f"row {row}: missing mapping")
            continue
        cells = binding.get("matrix_cells")
        if cells != _matrix_cells(text):
            messages.append(f"row {row}: mapping does not match all canonical cells")
            continue
        states = binding.get("states")
        checks = binding.get("checks")
        if not isinstance(binding.get("binding_source"), str):
            messages.append(f"row {row}: mapping has no binding_source")
        if not isinstance(states, list) or not all(
            isinstance(s, str) and s for s in states
        ):
            messages.append(f"row {row}: states must be a list of names")
            continue
        if not isinstance(checks, list) or not all(
            isinstance(c, str) and c for c in checks
        ):
            messages.append(f"row {row}: checks must be a list of names")
            continue
        if not states and not binding.get("no_states_reason"):
            messages.append(f"row {row}: empty states require no_states_reason")
        if not checks:
            messages.append(f"row {row}: checks must not be empty")
        required_states = binding.get("required_states")
        if required_states != states:
            messages.append(f"row {row}: required states are stale or incomplete")
        if row in RELEASE_STATES and states != RELEASE_STATES[row]:
            messages.append(
                f"row {row}: release mapping has stale or incomplete states"
            )
        if row in SHARED_STATE_ROWS and (
            not states
            or any(
                binding.get("state_sources", {}).get(state) != SHARED_STATE_ROWS[row]
                for state in states
            )
            or set(states)
            != set(
                RELEASE_STATES.get(
                    SHARED_STATE_ROWS[row],
                    sorted(owner_states.get(SHARED_STATE_ROWS[row], set())),
                )
            )
        ):
            messages.append(
                f"row {row}: states must reuse row {SHARED_STATE_ROWS[row]} evidence"
            )
        required_checks = binding.get("required_checks")
        if required_checks != checks:
            messages.append(f"row {row}: required checks are stale or incomplete")
        for required in RELEASE_CHECKS.get(row, []):
            if required not in checks:
                messages.append(f"row {row}: missing release check {required}")
        if row in (109, 110) and binding.get("replacement_source") != "Decision #274":
            messages.append(f"row {row}: replacement must cite Decision #274")
        if row in AS_TODAY_ROWS:
            if binding.get("as_today") is not True:
                messages.append(
                    f"row {row}: owner mapping must mark as-today reference"
                )
            if binding.get("reference_844") is not True:
                messages.append(f"row {row}: as-today mapping missing 844 reference")
            if not binding.get("exceptions"):
                messages.append(f"row {row}: as-today mapping missing exceptions")
        elif binding.get("as_today") or binding.get("reference_844"):
            messages.append(f"row {row}: unexpected as-today/844 requirement")
        if row == 47:
            if states != [RETENTION_STATE]:
                messages.append(
                    f"row 47: retention settings require state {RETENTION_STATE}"
                )
            if binding.get("timing_budgets_ms") != [16, 50]:
                messages.append("row 47: retention settings require 16/50 ms budgets")
        # Follow the explicitly bound state, not just its current row number, so a
        # renumbered/new canonical row cannot shed its pictures or measurement.
        if states == [SAVED_MARKS_STATE]:
            if binding.get("pictured") is not True:
                messages.append(f"row {row}: saved marks state must be pictured")
            for required in sorted(SAVED_MARKS_CHECKS):
                if required not in checks:
                    messages.append(f"row {row}: missing release check {required}")
            if binding.get("timing_budgets_ms") != [16]:
                messages.append(f"row {row}: saved marks require 16 ms budget")
        if row == 42:
            if states != [ROW_42_STATE]:
                messages.append(f"row 42: settings require state {ROW_42_STATE}")
            for required in sorted(ROW_42_CHECKS):
                if required not in checks:
                    messages.append(f"row 42: missing release check {required}")
            if binding.get("timing_budgets_ms") != [37.5]:
                messages.append("row 42: settings require 37.5 ms first-show budget")
        if row == 4:
            if states != [ROW_4_STATE]:
                messages.append(f"row 4: Undo requires state {ROW_4_STATE}")
            for required in sorted(ROW_4_CHECKS):
                if required not in checks:
                    messages.append(f"row 4: missing release check {required}")
            if binding.get("timing_budgets_ms") != [30]:
                messages.append("row 4: Undo requires 30 ms budget")
        if row == 6:
            if states != RELEASE_STATES[6]:
                messages.append("row 6: saved side requires state w1_side_saved")
            for required in sorted(ROW_6_CHECKS):
                if required not in checks:
                    messages.append(f"row 6: missing release check {required}")
            if binding.get("timing_budgets_ms") != [30]:
                messages.append("row 6: saved side requires 30 ms budget")
        if row == 11:
            if states != RELEASE_STATES[11]:
                messages.append("row 11: show line requires state w1_side_show_line")
            for required in sorted(ROW_11_CHECKS):
                if required not in checks:
                    messages.append(f"row 11: missing release check {required}")
            if binding.get("timing_budgets_ms") != [50]:
                messages.append("row 11: show line requires 50 ms budget")
        if binding.get("replacement") and not binding.get("replacement_source"):
            messages.append(f"row {row}: replacement has no source")
        for state in states:
            configured_source = binding.get("state_sources", {}).get(state, row)
            source_row = SHARED_STATE_ROWS.get(row, configured_source)
            if not isinstance(source_row, int):
                messages.append(f"row {row} state {state}: invalid evidence source row")
                continue
            if row in SHARED_STATE_ROWS and state not in owner_states.get(
                source_row, set()
            ):
                messages.append(
                    f"row {row} state {state}: not declared by owner row {source_row}"
                )
                continue
            pictured = binding.get("pictured")
            if (
                row in {*RELEASE_STATES, *SHARED_STATE_ROWS, 4, 42, 47}
                and pictured is not True
            ):
                messages.append(f"row {row}: release state must be pictured")
            if pictured is True:
                for theme, size in sorted(VARIANTS):
                    _require(
                        messages,
                        evidence_index,
                        source_row,
                        state,
                        "capture",
                        theme=theme,
                        text_size=size,
                    )
                    mocks = _matching(
                        evidence_index,
                        source_row,
                        state,
                        "mock",
                        theme=theme,
                        text_size=size,
                    )
                    if not any(m.get("result") == "pass" for m in mocks):
                        messages.append(
                            f"row {row} state {state}: missing mock {theme} {size}"
                        )
                    captures = _matching(
                        evidence_index,
                        source_row,
                        state,
                        "capture",
                        theme=theme,
                        text_size=size,
                    )
                    judges = _matching(
                        evidence_index,
                        source_row,
                        state,
                        "judgement",
                        theme=theme,
                        text_size=size,
                    )
                    if not any(
                        set(j.get("aspects", [])) >= {"layout", "hierarchy", "words"}
                        and captures
                        and mocks
                        and j.get("capture_sha256") == captures[0].get("sha256")
                        and j.get("mock_sha256") == mocks[0].get("sha256")
                        and j.get("result") == "pass"
                        for j in judges
                    ):
                        messages.append(
                            f"row {row} state {state} {theme}/{size}: missing bound visual judgement (layout, hierarchy, words)"
                        )
            _require(messages, evidence_index, row, state, "behaviour")
        for name in checks:
            _require(messages, evidence_index, row, None, "check", name=name)
        if binding.get("reference_844") is True:
            _require(messages, evidence_index, row, None, "reference", name="844")
        if (
            binding.get("timing")
            or binding.get("timing_budgets_ms")
            or row in TIMING_POLICY
        ):
            budgets = binding.get("timing_budgets_ms", [])
            if budgets:
                for budget in budgets:
                    matches = _matching(
                        evidence_index, row, None, "timing", name=str(budget)
                    )
                    configured_machine = binding.get("timing_machine")
                    policy = TIMING_POLICY.get(row, {}).get(str(budget))
                    if policy is None and isinstance(configured_machine, str):
                        numeric_budget = (
                            float(budget)
                            if isinstance(budget, (int, float))
                            and not isinstance(budget, bool)
                            else None
                        )
                        if numeric_budget is not None:
                            policy = (numeric_budget, configured_machine)
                    if not any(
                        _valid_timing(read_text, record, policy) for record in matches
                    ):
                        messages.append(
                            f"row {row} state -: missing passing timing {budget} ms measurement"
                        )
            else:
                _require(messages, evidence_index, row, None, "timing")
            _require(messages, evidence_index, row, None, "reference")
        if binding.get("byte_comparison") or row == 106:
            comparisons = _matching(evidence_index, row, None, "byte_comparison")
            if not any(
                _valid_byte_comparison(
                    read_text, record, commit, producer_files or {}, digest
                )
                for record in comparisons
            ):
                messages.append(f"row {row} state -: missing verified byte_comparison")
    summary = [f"rows {len(rows)}; incomplete/failed {len(messages)}", *messages]
    summary.append(
        f"work: index_passes={work.index_passes} evidence_traversals={work.evidence_traversals} hash_reads={work.hash_reads}"
    )
    return not messages, summary, work


def _manifest_name(relative: str, commit: str) -> str | None:
    path = PurePosixPath(relative)
    if (
        path.is_absolute()
        or ".." in path.parts
        or not path.parts
        or path.parts[0] != commit
    ):
        return None
    return "/".join(path.parts[1:])


def _artifact_json(
    read_text: Callable[[Path], str], record: dict[str, Any]
) -> dict[str, Any] | None:
    try:
        value = json.loads(read_text(Path(record["path"])))
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _valid_timing(
    read_text: Callable[[Path], str],
    record: dict[str, Any],
    policy: tuple[float, str] | None,
) -> bool:
    result = _artifact_json(read_text, record)
    if record.get("result") != "pass" or result is None or policy is None:
        return False
    limit, machine = policy
    measured = result.get("measured_ms")
    return (
        isinstance(measured, (int, float))
        and not isinstance(measured, bool)
        and measured >= 0
        and measured <= limit
        and result.get("machine") == machine
    )


def _valid_byte_comparison(
    read_text: Callable[[Path], str],
    record: dict[str, Any],
    commit: str,
    producer_files: dict[str, dict[str, Any]],
    digest: Callable[[Path], str | None],
) -> bool:
    result = _artifact_json(read_text, record)
    if record.get("result") != "pass" or result is None:
        return False
    expected = result.get("expected_path")
    actual = result.get("actual_path")
    if (
        not isinstance(expected, str)
        or not isinstance(actual, str)
        or expected == actual
    ):
        return False
    digests: list[str] = []
    for relative in (expected, actual):
        name = _manifest_name(relative, commit)
        if name is None:
            return False
        manifest_entry = producer_files.get(name)
        if not manifest_entry:
            return False
        required_role = "reference" if relative == expected else "export"
        if manifest_entry.get("role") != required_role:
            return False
        actual_hash = digest(Path(relative))
        if actual_hash is None or actual_hash != manifest_entry.get("sha256"):
            return False
        digests.append(actual_hash)
    return digests[0] == digests[1]


def _named(record: dict[str, Any]) -> str:
    return f" {record['name']}" if record.get("name") else ""


def _matching(
    records: dict[tuple[int, str | None, str], list[dict[str, Any]]],
    row: int,
    state: str | None,
    kind: str,
    **fields: Any,
) -> list[dict[str, Any]]:
    return [
        record
        for record in records.get((row, state, kind), [])
        if all(record.get(key) == value for key, value in fields.items())
    ]


def _require(
    messages: list[str],
    records: dict[tuple[int, str | None, str], list[dict[str, Any]]],
    row: int,
    state: str | None,
    kind: str,
    **fields: Any,
) -> None:
    matches = _matching(records, row, state, kind, **fields)
    if not any(record.get("result") == "pass" for record in matches):
        detail = " ".join(str(value) for value in fields.values())
        messages.append(
            f"row {row} state {state or '-'}: missing {kind}{(' ' + detail) if detail else ''}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--matrix", required=True, type=Path)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args(argv)
    try:
        complete, lines, _ = check(args.matrix, args.evidence, args.commit)
    except InputError as exc:
        parser.error(str(exc))
    print("\n".join(lines))
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
