from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterator
from pathlib import Path
from typing import Any

import pytest
from tools.parity_evidence import InputError, check, main, matrix_rows

SHA = "abc123"
# Row 42 follows the seven Settings groups, working search, and shared Word links.
ROW_42_TEST_STATE = "w4_settings"
ROW_42_TEST_CHECKS = {
    "seven_groups_in_order",
    "working_search_field",
    "no_preset_band",
    "no_more_list",
}
ROW_47_TEST_CHECKS = ["retention_controls", "one_ask_before_quitting", "no_calls_line"]
ACTION_TIMINGS = {
    4: (30, ("second_press_removal", "undo_restoration")),
    6: (30, ("zero_px_movement", "drawing_within_budget")),
    11: (50, ("show_line",)),
    24: (16, ("marks_right_edge", "bracket_stepping")),
}


def state_for(number: int) -> str:
    if number == 3:
        return "w3_sentence_saved"
    if number == 4:
        return "w1_line_unsaved_undo"
    if number == 6:
        return "w1_side_saved"
    if number == 11:
        return "w1_side_show_line"
    if number == 12:
        return "w1_side_review_end"
    if number in (24, 124):
        return "w4_session_saved_marks"
    if number == 33:
        return "w4_words_sentence_edited"
    if number == 107:
        return "w1_end_kept"
    if number == 108:
        return "w1_end_not_kept"
    return f"state_{number}"


def write_matrix(tmp_path: Path, rows: list[tuple[int, str]]) -> Path:
    matrix = tmp_path / "PARITY.md"
    matrix.write_text(
        "| # | Mock state | Lab state | Unit | Row checks |\n|---|---|---|---|---|\n"
        + "".join(
            f"| {number} | {text} | existing `{state_for(number)}` | actions-1 | behaviour |\n"
            for number, text in rows
        ),
        encoding="utf-8",
    )
    return matrix


def write_case(
    tmp_path: Path,
    rows: list[tuple[int, str]] | None = None,
    *,
    initial_states: bool = True,
) -> tuple[Path, Path, dict[str, Any]]:
    rows = rows or [(3, "Save a sentence")]
    matrix = write_matrix(tmp_path, rows)
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / SHA).mkdir()
    index: dict[str, Any] = {"rows": {}, "evidence": []}
    for number, text in rows:
        state = state_for(number)
        index["rows"][str(number)] = {
            "matrix_cells": [text, f"existing `{state}`", "actions-1", "behaviour"],
            "states": [state],
            "required_states": [state],
            "pictured": True,
            "checks": [f"row_{number}_specific"],
            "required_checks": [f"row_{number}_specific"],
            "binding_source": "test owner mapping",
        }
        records = index["evidence"]
        # Settings and retention cases supply their own pictures and behaviour.
        # Keep the initial captures together since filenames encode creation order.
        captures = []
        if initial_states:
            captures = list(state_captures(evidence, number, state))
            records.extend(captures)
            records.append(make_record(evidence, number, "behaviour", state=state))
        records.append(
            make_record(evidence, number, "check", name=f"row_{number}_specific")
        )
        for capture in captures:
            add_judgement(evidence, records, number, capture)
    # Callers finish the policy and records before publishing the index.
    return matrix, evidence, index


def make_record(
    directory: Path, row: int, kind: str, **extra: object
) -> dict[str, object]:
    suffix = "-".join(
        str(extra.get(key, "")) for key in ("state", "name", "theme", "text_size")
    )
    filename = f"{row}-{kind}-{suffix}-{len(list((directory / SHA).iterdir()))}.bin"
    if kind == "timing":
        payload = json.dumps(
            {
                "measured_ms": extra.get("measured_ms"),
                "machine": extra.get("machine", "gpubox"),
            }
        ).encode()
    elif kind == "byte_comparison":
        expected_name = f"expected-{filename}"
        actual_name = f"actual-{filename}"
        expected_payload = str(extra.get("expected_bytes", "same")).encode()
        actual_payload = str(extra.get("actual_bytes", "same")).encode()
        (directory / SHA / expected_name).write_bytes(expected_payload)
        (directory / SHA / actual_name).write_bytes(actual_payload)
        payload = json.dumps(
            {
                "expected_path": f"{SHA}/{expected_name}",
                "actual_path": f"{SHA}/{actual_name}",
            }
        ).encode()
    else:
        payload = filename.encode()
    (directory / SHA / filename).write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    return {
        "row": row,
        "kind": kind,
        "producer_sha": SHA,
        "result": "pass",
        "path": f"{SHA}/{filename}",
        "sha256": digest,
        **extra,
    }


def write_index(directory: Path, index: dict[str, Any]) -> None:
    (directory / "policy.json").write_text(
        json.dumps({"rows": index["rows"]}), encoding="utf-8"
    )
    (directory / "index.json").write_text(
        json.dumps({"evidence": index["evidence"]}), encoding="utf-8"
    )
    files = {
        str(item["path"]).removeprefix(f"{SHA}/"): {
            "sha256": item["sha256"],
            **{
                field: item.get(field)
                for field in (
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
            },
        }
        for item in index["evidence"]
        if str(item.get("path", "")).startswith(f"{SHA}/")
    }
    for item in index["evidence"]:
        if item.get("kind") != "byte_comparison":
            continue
        result = json.loads((directory / str(item["path"])).read_text(encoding="utf-8"))
        for key, role in (("expected_path", "reference"), ("actual_path", "export")):
            relative = str(result[key]).removeprefix(f"{SHA}/")
            files[relative] = {
                "sha256": hashlib.sha256(
                    (directory / SHA / relative).read_bytes()
                ).hexdigest(),
                "role": role,
            }
    (directory / SHA / "manifest.json").write_text(
        json.dumps({"commit": SHA, "files": files}), encoding="utf-8"
    )


def state_captures(
    directory: Path, row: int, state: str
) -> Iterator[dict[str, object]]:
    for theme in ("light", "dark"):
        for size in ("smallest", "largest"):
            yield make_record(
                directory, row, "capture", state=state, theme=theme, text_size=size
            )


def add_judgement(
    directory: Path,
    records: list[dict[str, object]],
    row: int,
    capture: dict[str, object],
) -> None:
    variant = {key: capture[key] for key in ("state", "theme", "text_size")}
    mock = make_record(directory, row, "mock", **variant)
    records.append(mock)
    records.append(
        make_record(
            directory,
            row,
            "judgement",
            **variant,
            aspects=["layout", "hierarchy", "words"],
            capture_sha256=capture["sha256"],
            mock_sha256=mock["sha256"],
        )
    )


def replace_states(
    directory: Path, index: dict[str, Any], row: int, *states: str
) -> None:
    """Replace the initial state evidence, preserving other rows and row checks."""
    binding = index["rows"][str(row)]
    binding["states"] = list(states)
    binding["required_states"] = list(states)
    records = index["evidence"]
    old_state = state_for(row)
    records[:] = [
        item
        for item in records
        if not (item["row"] == row and item.get("state") == old_state)
    ]
    for state in states:
        for capture in state_captures(directory, row, state):
            records.append(capture)
            add_judgement(directory, records, row, capture)
        records.append(make_record(directory, row, "behaviour", state=state))


def add_reference_timing(
    directory: Path,
    index: dict[str, Any],
    row: int,
    budget: float,
    measured: float | None,
) -> None:
    index["rows"][str(row)]["timing_budgets_ms"] = [budget]
    records = index["evidence"]
    if measured is not None:
        records.append(
            make_record(
                directory,
                row,
                "timing",
                name=str(budget),
                measured_ms=measured,
                machine="reference",
            )
        )
    records.append(make_record(directory, row, "reference"))


def add_action_evidence(
    directory: Path, index: dict[str, Any], row: int, measured: int | None
) -> None:
    # Row 124 exercises the saved-marks obligations under a different row number.
    budget, checks = ACTION_TIMINGS[24 if row == 124 else row]
    binding = index["rows"][str(row)]
    binding["checks"].extend(checks)
    binding["required_checks"].extend(checks)
    index["evidence"].extend(
        make_record(directory, row, "check", name=name) for name in checks
    )
    add_reference_timing(directory, index, row, budget, measured)


def test_complete_fixture_passes_repeatably_and_hashes_each_file_once(
    tmp_path: Path,
) -> None:
    matrix, evidence, index = write_case(
        tmp_path, [(3, "Save a sentence"), (5, "Another ordinary row")]
    )

    write_index(evidence, index)
    first = check(matrix, evidence, SHA)
    second = check(matrix, evidence, SHA)

    assert first[0] is True
    assert first[1] == second[1]
    assert first[2].index_passes == 1
    assert first[2].hash_reads == len(
        json.loads((evidence / "index.json").read_text())["evidence"]
    )
    assert first[2].evidence_traversals == 1
    assert first[1][-1].startswith(
        "work: index_passes=1 evidence_traversals=1 hash_reads="
    )


@pytest.mark.parametrize("row", [24, 124])
@pytest.mark.parametrize(
    ("measured", "complete"), [(16, True), (17, False), (-1, False)]
)
def test_saved_marks_state_requires_pictures_checks_and_16_ms_at_any_row(
    tmp_path: Path, row: int, measured: int, complete: bool
) -> None:
    matrix, evidence, index = write_case(tmp_path, [(row, "Saved marks and stepping")])
    replace_states(evidence, index, row, "w4_session_saved_marks")
    add_action_evidence(evidence, index, row, measured)
    index["rows"][str(row)]["timing_machine"] = "reference"
    write_index(evidence, index)

    result, messages, _ = check(matrix, evidence, SHA)

    assert result is complete, messages


@pytest.mark.parametrize(
    ("plant", "reason"),
    [
        ("foreign", "foreign producer SHA"),
        ("missing_variant", "missing capture dark largest"),
        ("failed_interaction", "failed behaviour"),
        ("stale_hash", "stale hash"),
        ("missing_artifact", "missing artifact"),
        ("missing_check", "missing check row_3_specific"),
        ("missing_judge_aspect", "missing bound visual judgement"),
        ("unmapped_state", "unmapped state"),
        ("conflict", "conflicting duplicate"),
        ("reused_artifact", "producer manifest provenance mismatch"),
    ],
)
def test_planted_failures_name_row_and_reason(
    tmp_path: Path, plant: str, reason: str
) -> None:
    matrix, evidence, index = write_case(tmp_path)
    records: list[dict[str, object]] = index["evidence"]
    target = records[0]
    if plant == "foreign":
        target["producer_sha"] = "foreign"
    elif plant == "missing_variant":
        records[:] = [
            r
            for r in records
            if not (
                r["kind"] == "capture"
                and r.get("theme") == "dark"
                and r.get("text_size") == "largest"
            )
        ]
    elif plant == "failed_interaction":
        next(r for r in records if r["kind"] == "behaviour")["result"] = "fail"
    elif plant == "stale_hash":
        target["sha256"] = "0" * 64
    elif plant == "missing_artifact":
        target["path"] = f"{SHA}/gone.png"
    elif plant == "missing_check":
        records[:] = [r for r in records if r["kind"] != "check"]
    elif plant == "missing_judge_aspect":
        next(r for r in records if r["kind"] == "judgement")["aspects"] = [
            "layout",
            "words",
        ]
    elif plant == "unmapped_state":
        target["state"] = "old_historical_golden"
    elif plant == "conflict":
        duplicate = dict(target)
        duplicate["result"] = "fail"
        records.append(duplicate)
    elif plant == "reused_artifact":
        mock = next(r for r in records if r["kind"] == "mock")
        mock["path"] = target["path"]
        mock["sha256"] = target["sha256"]
    write_index(evidence, index)

    complete, messages, _ = check(matrix, evidence, SHA)

    assert complete is False
    assert any("row 3" in line and reason in line for line in messages)


def test_timing_byte_comparison_and_reference_are_independent(tmp_path: Path) -> None:
    matrix, evidence, index = write_case(tmp_path)
    binding = index["rows"]["3"]
    binding.update({"timing": True, "byte_comparison": True})
    write_index(evidence, index)

    complete, messages, _ = check(matrix, evidence, SHA)

    assert not complete
    assert any("missing timing" in message for message in messages)
    assert any("missing reference" in message for message in messages)
    assert any("missing verified byte_comparison" in message for message in messages)


def test_explicit_multi_state_and_shared_state_bindings_keep_row_checks(
    tmp_path: Path,
) -> None:
    matrix, evidence, index = write_case(
        tmp_path,
        [
            (50, "Sessions before and after delete"),
            (66, "Seven dictionary outcomes"),
            (86, "Uses row 12 end card"),
        ],
    )
    bindings = index["rows"]
    bindings["50"]["states"] = [
        "w4_settings_sessions_delete",
        "w4_settings_sessions_deleted",
    ]
    bindings["50"]["required_states"] = bindings["50"]["states"]
    bindings["66"]["states"] = [f"dictionary_{name}" for name in "abcdefg"]
    bindings["66"]["required_states"] = bindings["66"]["states"]
    bindings["86"]["states"] = ["row_12_end_card"]
    bindings["86"]["required_states"] = bindings["86"]["states"]
    # Existing records now use the old explicit names, so each replacement is due.
    write_index(evidence, index)

    complete, messages, _ = check(matrix, evidence, SHA)

    assert not complete
    assert any("row 50 state w4_settings_sessions_delete" in line for line in messages)
    assert any("row 50 state w4_settings_sessions_deleted" in line for line in messages)
    assert any(
        "row 66: release mapping has stale or incomplete states" in line
        for line in messages
    )
    assert len([line for line in messages if "row 66 state dictionary_" in line]) >= 7
    assert any(
        "row 86 state row_12_end_card: not declared by owner row 12" in line
        for line in messages
    )


def test_anki_only_row_can_require_check_and_bytes_without_a_picture(
    tmp_path: Path,
) -> None:
    matrix, evidence, index = write_case(tmp_path, [(106, "Anki export bytes")])
    binding = index["rows"]["106"]
    binding.update(
        {
            "states": [],
            "required_states": [],
            "pictured": False,
            "byte_comparison": True,
            "no_states_reason": "Anki export is test-only",
            "checks": ["anki_export", "anki_byte_comparison"],
            "required_checks": ["anki_export", "anki_byte_comparison"],
        }
    )
    records: list[dict[str, object]] = [
        item for item in index["evidence"] if item["kind"] == "check"
    ]
    index["evidence"] = records
    comparison = "1" * 64
    records.append(
        make_record(
            evidence,
            106,
            "byte_comparison",
            expected_sha256=comparison,
            actual_sha256=comparison,
        )
    )
    records.append(make_record(evidence, 106, "check", name="anki_export"))
    records.append(make_record(evidence, 106, "check", name="anki_byte_comparison"))
    write_index(evidence, index)

    complete, messages, _ = check(matrix, evidence, SHA)

    assert complete, messages


def test_new_or_renamed_matrix_row_is_due_automatically(tmp_path: Path) -> None:
    matrix, evidence, index = write_case(tmp_path)
    write_index(evidence, index)
    matrix.write_text(
        matrix.read_text(encoding="utf-8")
        + "| 111 | A newly added row | existing `state_111` | actions-1 | behaviour |\n",
        encoding="utf-8",
    )

    assert "row 111: missing mapping" in check(matrix, evidence, SHA)[1]

    matrix.write_text(
        matrix.read_text(encoding="utf-8").replace(
            "Save a sentence", "Renamed sentence action"
        ),
        encoding="utf-8",
    )
    assert (
        "row 3: mapping does not match all canonical cells"
        in check(matrix, evidence, SHA)[1]
    )


def test_empty_directory_lists_each_missing_row(tmp_path: Path) -> None:
    matrix = write_matrix(tmp_path, [(3, "Save"), (50, "Delete")])
    empty = tmp_path / "empty"
    empty.mkdir()

    complete, messages, work = check(matrix, empty, SHA)

    assert not complete
    assert "row 3: missing mapping" in messages
    assert "row 50: missing mapping" in messages
    assert work.index_passes == 1


def test_matrix_must_be_nonempty_and_well_formed(tmp_path: Path) -> None:
    matrix = tmp_path / "PARITY.md"
    matrix.write_text("# no rows\n", encoding="utf-8")
    with pytest.raises(InputError, match="no numbered"):
        matrix_rows(matrix)
    matrix.write_text(
        "| 3 | one | lab | unit | checks |\n| 3 | duplicate | lab | unit | checks |\n",
        encoding="utf-8",
    )
    with pytest.raises(InputError, match="duplicate row 3"):
        matrix_rows(matrix)


def test_exact_canonical_five_column_row_parses(tmp_path: Path) -> None:
    matrix = tmp_path / "PARITY.md"
    matrix.write_text(
        "| 3 | Watching: a saved line | existing `w3_sentence_saved` | actions-1 | "
        "The bookmark is filled and stays shown without hover. |\n",
        encoding="utf-8",
    )

    assert list(matrix_rows(matrix)) == [3]


def test_two_passing_records_for_one_obligation_conflict(tmp_path: Path) -> None:
    matrix, evidence, index = write_case(tmp_path)
    original = index["evidence"][0]
    duplicate = make_record(
        evidence,
        3,
        "capture",
        state="w3_sentence_saved",
        theme="light",
        text_size="smallest",
    )
    assert duplicate["sha256"] != original["sha256"]
    index["evidence"].append(duplicate)
    write_index(evidence, index)

    complete, messages, _ = check(matrix, evidence, SHA)

    assert not complete
    assert any(
        "row 3" in line and "conflicting duplicate capture" in line for line in messages
    )


def test_settings_obligations_are_owned_by_the_checker(tmp_path: Path) -> None:
    # Row 52 is one of the rows crosswalk 1787 kept as today.
    matrix, evidence, index = write_case(tmp_path, [(52, "Settings as today")])
    write_index(evidence, index)

    messages = check(matrix, evidence, SHA)[1]

    assert "row 52: owner mapping must mark as-today reference" in messages
    assert "row 52: as-today mapping missing 844 reference" in messages
    assert "row 52: as-today mapping missing exceptions" in messages


def add_settings_evidence(
    directory: Path, index: dict[str, Any], state: str, checks: Collection[str]
) -> None:
    replace_states(directory, index, 42, state)
    binding = index["rows"]["42"]
    # The Settings policy stays sorted even when evidence arrives in set order.
    ordered = sorted(checks)
    binding["checks"].extend(ordered)
    binding["required_checks"].extend(ordered)
    index["evidence"].extend(
        make_record(directory, 42, "check", name=name) for name in checks
    )
    add_reference_timing(directory, index, 42, 37.5, 37.5)


@pytest.mark.parametrize(
    ("removed", "reason"),
    [
        ("capture_dark_smallest", "missing capture dark smallest"),
        ("capture_dark_largest", "missing capture dark largest"),
        ("capture_light_smallest", "missing capture light smallest"),
        ("capture_light_largest", "missing capture light largest"),
        ("state", "settings require state w4_settings"),
        (
            "seven_groups_in_order",
            "missing release check seven_groups_in_order",
        ),
        ("working_search_field", "missing release check working_search_field"),
        ("no_preset_band", "missing release check no_preset_band"),
        ("no_more_list", "missing release check no_more_list"),
        ("timing", "missing passing timing 37.5 ms measurement"),
    ],
)
def test_row_42_each_owner_obligation_is_independently_required(
    tmp_path: Path, removed: str, reason: str
) -> None:
    matrix, evidence, index = write_case(
        tmp_path, [(42, "Seven-group Settings")], initial_states=False
    )
    state = "w4_settings_first" if removed == "state" else ROW_42_TEST_STATE
    add_settings_evidence(evidence, index, state, ROW_42_TEST_CHECKS)
    binding = index["rows"]["42"]
    records = index["evidence"]
    if removed.startswith("capture_"):
        _, removed_theme, removed_size = removed.split("_")
        records[:] = [
            item
            for item in records
            if not (
                item["kind"] == "capture"
                and item.get("theme") == removed_theme
                and item.get("text_size") == removed_size
            )
        ]
    elif removed == "state":
        pass  # bound to the old first-show state above
    elif removed == "timing":
        records[:] = [item for item in records if item["kind"] != "timing"]
    else:
        binding["checks"].remove(removed)
        binding["required_checks"].remove(removed)
    write_index(evidence, index)

    complete, messages, _ = check(matrix, evidence, SHA)

    assert not complete
    assert any(reason in message for message in messages)


def settings_case(tmp_path: Path, state: str) -> tuple[Path, Path]:
    """Row 42 bound to ``state`` with the four current Settings checks, 37.5 ms timing."""
    tmp_path.mkdir()
    matrix, evidence, index = write_case(
        tmp_path, [(42, "Seven-group Settings")], initial_states=False
    )
    add_settings_evidence(evidence, index, state, sorted(ROW_42_TEST_CHECKS))
    write_index(evidence, index)
    return matrix, evidence


def test_row_42_reads_the_nine_rows_state_and_its_four_checks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The current Settings scene has seven groups and working search.
    # Keep the removed controls absent and the 37.5 ms first-show requirement.
    matrix, evidence = settings_case(tmp_path / "seven", ROW_42_TEST_STATE)
    arguments = ["--matrix", str(matrix), "--evidence", str(evidence), "--commit", SHA]

    assert main(arguments) == 0, capsys.readouterr().out
    assert "row 42" not in capsys.readouterr().out

    matrix, evidence = settings_case(tmp_path / "old", "w4_settings_first")
    arguments = ["--matrix", str(matrix), "--evidence", str(evidence), "--commit", SHA]

    assert main(arguments) == 1
    assert "row 42: settings require state w4_settings" in (
        capsys.readouterr().out.splitlines()
    )


@pytest.mark.parametrize(("measured", "complete"), [(30, True), (31, False)])
def test_row_4_owner_policy_and_30_ms_boundary(
    tmp_path: Path, measured: int, complete: bool
) -> None:
    matrix, evidence, index = write_case(tmp_path, [(4, "Undo an unsaved line")])
    add_action_evidence(evidence, index, 4, measured)
    write_index(evidence, index)

    result, messages, _ = check(matrix, evidence, SHA)

    assert result is complete
    if not complete:
        assert any("30 ms measurement" in message for message in messages)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("result", "fail"),
        ("aspects", ["layout", "hierarchy", "words", "invented"]),
        ("capture_sha256", "1" * 64),
        ("mock_sha256", "2" * 64),
    ],
)
def test_manifest_binds_judgement_verdict_aspects_and_hashes(
    tmp_path: Path, field: str, value: object
) -> None:
    matrix, evidence, index = write_case(tmp_path)
    judgement = next(r for r in index["evidence"] if r["kind"] == "judgement")
    write_index(evidence, index)
    judgement[field] = value
    (evidence / "index.json").write_text(
        json.dumps({"evidence": index["evidence"]}), encoding="utf-8"
    )

    messages = check(matrix, evidence, SHA)[1]

    assert any("producer manifest provenance mismatch" in line for line in messages)


def test_row_50_does_not_invent_an_844_obligation(tmp_path: Path) -> None:
    matrix, evidence, index = write_case(tmp_path, [(50, "Delete sessions")])
    replace_states(
        evidence,
        index,
        50,
        "w4_settings_sessions_delete",
        "w4_settings_sessions_deleted",
    )
    write_index(evidence, index)

    complete, messages, _ = check(matrix, evidence, SHA)

    assert complete, messages
    assert not any("844" in message for message in messages)


@pytest.mark.parametrize("foreign_first", [False, True])
def test_shared_state_must_be_declared_by_owner_and_behaviour_is_row_scoped(
    tmp_path: Path, foreign_first: bool
) -> None:
    matrix, evidence, index = write_case(
        tmp_path, [(12, "Owner end card"), (86, "Shared end card")]
    )
    binding = index["rows"]["86"]
    index["rows"]["12"]["states"] = ["invented"]
    index["rows"]["12"]["required_states"] = ["invented"]
    binding.update(
        {
            "states": ["invented"],
            "required_states": ["invented"],
            "state_sources": {"invented": 12},
        }
    )
    write_index(evidence, index)
    messages = check(matrix, evidence, SHA)[1]
    assert "row 12: release mapping has stale or incomplete states" in messages
    assert "row 86: states must reuse row 12 evidence" in messages

    owner_state = "w1_side_review_end"
    index["rows"]["12"]["states"] = [owner_state]
    index["rows"]["12"]["required_states"] = [owner_state]
    binding.update(
        {
            "states": [owner_state],
            "required_states": [owner_state],
            "state_sources": {owner_state: 12},
        }
    )
    records = index["evidence"]
    records[:] = [
        item
        for item in records
        if not (item["row"] == 86 and item.get("state") == "state_86")
    ]
    owner_behaviour = next(
        item for item in records if item["row"] == 12 and item["kind"] == "behaviour"
    )
    write_index(evidence, index)
    foreign = dict(owner_behaviour, row=86)
    if foreign_first:
        records.insert(0, foreign)
    else:
        records.append(foreign)
    (evidence / "index.json").write_text(
        json.dumps({"evidence": records}), encoding="utf-8"
    )

    messages = check(matrix, evidence, SHA)[1]
    assert (
        "row 86 state w1_side_review_end: artifact reused for distinct evidence"
        in messages
    )
    assert "row 86 state w1_side_review_end: missing behaviour" in messages


@pytest.mark.parametrize(("measured", "complete"), [(30, True), (31, False)])
def test_row_6_state_checks_and_owner_declared_30_ms_budget(
    tmp_path: Path, measured: int, complete: bool
) -> None:
    matrix, evidence, index = write_case(tmp_path, [(6, "Saved side")])
    add_action_evidence(evidence, index, 6, measured)
    write_index(evidence, index)

    result, messages, _ = check(matrix, evidence, SHA)

    assert result is complete, messages


def test_row_6_rejects_missing_timing(tmp_path: Path) -> None:
    matrix, evidence, index = write_case(tmp_path, [(6, "Saved side")])
    add_action_evidence(evidence, index, 6, measured=None)
    write_index(evidence, index)

    assert any(
        "missing passing timing 30 ms" in line
        for line in check(matrix, evidence, SHA)[1]
    )


@pytest.mark.parametrize(("measured", "complete"), [(50, True), (51, False)])
def test_row_11_state_check_and_50_ms_budget(
    tmp_path: Path, measured: int, complete: bool
) -> None:
    matrix, evidence, index = write_case(tmp_path, [(11, "Show the line")])
    add_action_evidence(evidence, index, 11, measured)
    write_index(evidence, index)

    result, messages, _ = check(matrix, evidence, SHA)

    assert result is complete, messages


def test_row_102_cannot_jointly_invent_row_33_state(tmp_path: Path) -> None:
    matrix, evidence, index = write_case(
        tmp_path, [(33, "Edited sentence"), (102, "Shared edited sentence")]
    )
    for row in (33, 102):
        binding = index["rows"][str(row)]
        binding["states"] = ["invented"]
        binding["required_states"] = ["invented"]
    index["rows"]["102"]["state_sources"] = {"invented": 33}
    write_index(evidence, index)

    messages = check(matrix, evidence, SHA)[1]

    assert "row 33: release mapping has stale or incomplete states" in messages
    assert "row 102: states must reuse row 33 evidence" in messages


def test_owner_can_declare_a_budget_for_an_unlisted_row(tmp_path: Path) -> None:
    matrix, evidence, index = write_case(tmp_path, [(7, "Owner timing")])
    add_reference_timing(evidence, index, 7, 25, 25)
    index["rows"]["7"]["timing_machine"] = "reference"
    write_index(evidence, index)

    complete, messages, _ = check(matrix, evidence, SHA)

    assert complete, messages


def test_retention_state_cannot_disable_picture_evidence(tmp_path: Path) -> None:
    matrix, evidence, index = write_case(tmp_path, [(47, "Retention")])
    binding = index["rows"]["47"]
    binding.update(
        {
            "states": ["w4_settings_sessions"],
            "required_states": ["w4_settings_sessions"],
            "pictured": False,
            "checks": ["row_47_specific", *ROW_47_TEST_CHECKS],
            "required_checks": ["row_47_specific", *ROW_47_TEST_CHECKS],
            "timing_budgets_ms": [16, 50],
        }
    )
    write_index(evidence, index)

    messages = check(matrix, evidence, SHA)[1]

    assert "row 47: release state must be pictured" in messages


def add_retention_evidence(
    directory: Path,
    index: dict[str, Any],
    *,
    warm: int = 16,
    cold: int = 50,
    warm_machine: str | None = None,
    dropped: str | None = None,
) -> None:
    replace_states(directory, index, 47, "w4_settings_sessions")
    checks = [name for name in ROW_47_TEST_CHECKS if name != dropped]
    binding = index["rows"]["47"]
    binding["checks"].extend(checks)
    binding["required_checks"].extend(checks)
    binding["timing_budgets_ms"] = [16, 50]
    records = index["evidence"]
    records.extend(make_record(directory, 47, "check", name=name) for name in checks)
    machine = {} if warm_machine is None else {"machine": warm_machine}
    records.append(
        make_record(directory, 47, "timing", name="16", measured_ms=warm, **machine)
    )
    records.append(make_record(directory, 47, "timing", name="50", measured_ms=cold))
    records.append(make_record(directory, 47, "reference"))


@pytest.mark.parametrize(
    ("warm", "cold", "reason"),
    [(17, 50, "16 ms measurement"), (16, 51, "50 ms measurement")],
)
def test_retention_measurements_must_meet_budgets(
    tmp_path: Path, warm: int, cold: int, reason: str
) -> None:
    matrix, evidence, index = write_case(
        tmp_path, [(47, "Retention")], initial_states=False
    )
    add_retention_evidence(evidence, index, warm=warm, cold=cold)
    write_index(evidence, index)

    assert any(reason in message for message in check(matrix, evidence, SHA)[1])


def test_retention_measurement_requires_gpubox_provenance(tmp_path: Path) -> None:
    matrix, evidence, index = write_case(
        tmp_path, [(47, "Retention")], initial_states=False
    )
    add_retention_evidence(evidence, index, warm_machine="developer-laptop")
    write_index(evidence, index)

    assert any(
        "16 ms measurement" in message for message in check(matrix, evidence, SHA)[1]
    )


@pytest.mark.parametrize("dropped", [None, "one_ask_before_quitting", "no_calls_line"])
def test_row_47_needs_one_ask_and_no_calls_line(
    tmp_path: Path, dropped: str | None
) -> None:
    # Crosswalk 1787 row 47: the Keep sessions row with exactly one 'Ask before
    # quitting', the Calls line dropped; 16/50 ms gpubox timing kept.
    matrix, evidence, index = write_case(
        tmp_path, [(47, "Keep sessions")], initial_states=False
    )
    add_retention_evidence(evidence, index, dropped=dropped)
    write_index(evidence, index)

    complete, messages, _ = check(matrix, evidence, SHA)

    if dropped is None:
        assert complete, messages
    else:
        assert not complete
        assert f"row 47: missing release check {dropped}" in messages


def test_swapping_shared_behaviour_paths_and_hashes_breaks_manifest_provenance(
    tmp_path: Path,
) -> None:
    matrix, evidence, index = write_case(tmp_path, [(12, "Owner"), (86, "Reference")])
    state = "w1_side_review_end"
    index["rows"]["86"].update(
        {"states": [state], "required_states": [state], "state_sources": {state: 12}}
    )
    records = index["evidence"]
    records[:] = [
        r for r in records if not (r["row"] == 86 and r.get("state") == "state_86")
    ]
    records.append(make_record(evidence, 86, "behaviour", state=state))
    write_index(evidence, index)
    behaviours = [r for r in records if r["kind"] == "behaviour"]
    first, second = behaviours
    first["path"], second["path"] = second["path"], first["path"]
    first["sha256"], second["sha256"] = second["sha256"], first["sha256"]
    # Deliberately update only the editable index, not the producer manifest.
    (evidence / "index.json").write_text(json.dumps(index), encoding="utf-8")

    messages = check(matrix, evidence, SHA)[1]
    assert (
        sum("producer manifest provenance mismatch" in line for line in messages) == 2
    )


def test_anki_comparison_requires_matching_byte_hashes(tmp_path: Path) -> None:
    matrix, evidence, index = write_case(tmp_path, [(106, "Anki export bytes")])
    binding = index["rows"]["106"]
    binding.update(
        {
            "states": [],
            "required_states": [],
            "pictured": False,
            "no_states_reason": "test-only export",
            "checks": ["anki_export", "anki_byte_comparison"],
            "required_checks": ["anki_export", "anki_byte_comparison"],
        }
    )
    index["evidence"] = [
        make_record(evidence, 106, "check", name="anki_export"),
        make_record(evidence, 106, "check", name="anki_byte_comparison"),
        make_record(
            evidence,
            106,
            "byte_comparison",
            expected_bytes="expected export",
            actual_bytes="changed export",
            expected_sha256="1" * 64,
            actual_sha256="1" * 64,
        ),
    ]
    write_index(evidence, index)

    assert any(
        "row 106 state -: missing verified byte_comparison" in message
        for message in check(matrix, evidence, SHA)[1]
    )


def test_anki_reference_cannot_be_substituted_as_export(tmp_path: Path) -> None:
    matrix, evidence, index = write_case(tmp_path, [(106, "Anki export bytes")])
    index["rows"]["106"].update(
        {
            "states": [],
            "required_states": [],
            "pictured": False,
            "no_states_reason": "test-only export",
            "checks": ["anki_export", "anki_byte_comparison"],
            "required_checks": ["anki_export", "anki_byte_comparison"],
        }
    )
    comparison = make_record(evidence, 106, "byte_comparison")
    result_path = evidence / str(comparison["path"])
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    payload["actual_path"] = payload["expected_path"]
    changed = json.dumps(payload).encode()
    result_path.write_bytes(changed)
    comparison["sha256"] = hashlib.sha256(changed).hexdigest()
    index["evidence"] = [
        make_record(evidence, 106, "check", name="anki_export"),
        make_record(evidence, 106, "check", name="anki_byte_comparison"),
        comparison,
    ]
    write_index(evidence, index)

    assert any(
        "missing verified byte_comparison" in line
        for line in check(matrix, evidence, SHA)[1]
    )


def test_110_rows_still_make_one_evidence_traversal_and_one_hash_per_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    matrix, evidence, index = write_case(
        tmp_path, [(number, f"Requirement {number}") for number in range(1, 111)]
    )
    bindings = index["rows"]
    records: list[dict[str, object]] = index["evidence"]
    add_action_evidence(evidence, index, 4, 30)
    add_action_evidence(evidence, index, 6, 30)
    add_action_evidence(evidence, index, 11, 50)
    for row, states in {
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
    }.items():
        replace_states(evidence, index, row, *states)
    for row in (52, 56, 59):
        bindings[str(row)].update(
            {
                "as_today": True,
                "reference_844": True,
                "exceptions": ["owner-documented exception set"],
            }
        )
        records.append(make_record(evidence, row, "reference", name="844"))

    add_settings_evidence(
        evidence, index, ROW_42_TEST_STATE, sorted(ROW_42_TEST_CHECKS)
    )
    add_action_evidence(evidence, index, 24, 16)

    for row, source in {86: 12, 102: 33, 109: 107, 110: 108}.items():
        state = state_for(source)
        bindings[str(row)].update(
            {
                "states": [state],
                "required_states": [state],
                "state_sources": {state: source},
                "pictured": True,
            }
        )
        records[:] = [
            item
            for item in records
            if not (item["row"] == row and item.get("state") == f"state_{row}")
        ]
        records.append(make_record(evidence, row, "behaviour", state=state))
    for row in (109, 110):
        bindings[str(row)].update(
            {
                "replacement": True,
                "replacement_source": "Decision #274",
                "checks": [f"row_{row}_specific", "no_special_dialog"],
                "required_checks": [f"row_{row}_specific", "no_special_dialog"],
            }
        )
        records.append(make_record(evidence, row, "check", name="no_special_dialog"))

    add_retention_evidence(evidence, index)
    bindings["106"].update(
        {
            "states": [],
            "required_states": [],
            "pictured": False,
            "no_states_reason": "Anki export is test-only",
            "checks": ["anki_export", "anki_byte_comparison"],
            "required_checks": ["anki_export", "anki_byte_comparison"],
        }
    )
    records[:] = [
        item
        for item in records
        if not (item["row"] == 106 and item.get("state") == "state_106")
    ]
    records[:] = [
        item for item in records if item["row"] != 106 or item["kind"] != "check"
    ]
    records.extend(
        [
            make_record(evidence, 106, "check", name="anki_export"),
            make_record(evidence, 106, "check", name="anki_byte_comparison"),
            make_record(
                evidence,
                106,
                "byte_comparison",
                expected_sha256="1" * 64,
                actual_sha256="1" * 64,
            ),
        ]
    )
    write_index(evidence, index)

    first = check(matrix, evidence, SHA)
    second = check(matrix, evidence, SHA)
    complete, messages, work = first

    assert complete, messages
    assert first[1] == second[1]
    assert (work.index_passes, work.evidence_traversals, work.hash_reads) == (
        1,
        1,
        len(json.loads((evidence / SHA / "manifest.json").read_text())["files"]),
    )
    arguments = ["--matrix", str(matrix), "--evidence", str(evidence), "--commit", SHA]
    assert main(arguments) == 0
    first_stdout = capsys.readouterr().out
    assert main(arguments) == 0
    assert capsys.readouterr().out == first_stdout


def test_cli_returns_nonzero_with_short_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    matrix = write_matrix(tmp_path, [(3, "Save a sentence")])
    empty = tmp_path / "empty"
    empty.mkdir()

    assert (
        main(["--matrix", str(matrix), "--evidence", str(empty), "--commit", SHA]) == 1
    )
    output = capsys.readouterr().out
    assert "rows 1; incomplete/failed 1" in output
    assert "row 3: missing mapping" in output
