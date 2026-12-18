from __future__ import annotations

import hashlib
import io
import json
from collections import Counter
from collections.abc import Collection, Iterator, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, TypedDict

import pytest
from tests.sqlite_files import disposable_directory
from tools.parity_evidence import (
    AbsentDocument,
    InputError,
    Work,
    check,
    main,
    matrix_rows,
    validate,
)

SHA = "abc123"
# Row 42 follows the seven Settings groups, working search, and shared Word links.
ROW_42_TEST_STATE = "w4_settings"
ROW_42_TEST_CHECKS = {
    "five_accordion_sections_in_order",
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


@pytest.fixture
def evidence_dir() -> Iterator[Path]:
    # Only the CLI and filesystem checks need real paths. The two Settings
    # trees together use fewer than 50 files, including the JSON documents.
    with disposable_directory(expected_bytes=1024**2) as directory:
        yield directory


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


class Evidence(TypedDict):
    rows: dict[str, dict[str, Any]]
    evidence: list[dict[str, Any]]
    artifacts: dict[Path, bytes]


def matrix_text(rows: list[tuple[int, str]]) -> str:
    return (
        "| # | Mock state | Lab state | Unit | Row checks |\n|---|---|---|---|---|\n"
        + "".join(
            f"| {number} | {text} | existing `{state_for(number)}` | actions-1 | behaviour |\n"
            for number, text in rows
        )
    )


def write_matrix(tmp_path: Path, text: str) -> Path:
    matrix = tmp_path / "PARITY.md"
    matrix.write_text(text, encoding="utf-8")
    return matrix


def make_case(
    rows: list[tuple[int, str]] | None = None,
    *,
    initial_states: bool = True,
    skip_state_rows: Collection[int] = (),
    unmapped_rows: Collection[int] = (),
) -> tuple[str, Evidence]:
    rows = rows or [(3, "Save a sentence")]
    index: Evidence = {"rows": {}, "evidence": [], "artifacts": {}}
    for number, text in rows:
        if number in unmapped_rows:
            continue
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
        # Rows with custom or shared states supply their own evidence later.
        captures = []
        if initial_states and number not in skip_state_rows:
            captures = list(state_captures(index, number, state))
            records.extend(captures)
            records.append(make_record(index, number, "behaviour", state=state))
        records.append(
            make_record(index, number, "check", name=f"row_{number}_specific")
        )
        for capture in captures:
            add_judgement(index, number, capture)
    # Callers finish the policy and records before publishing the index.
    return matrix_text(rows), index


def make_record(
    index: Evidence, row: int, kind: str, occurrence: int = 1, /, **extra: object
) -> dict[str, object]:
    suffix = "-".join(
        str(extra.get(key, "")) for key in ("state", "name", "theme", "text_size")
    )
    # The obligation identifies the artifact except in the duplicate test.
    artifacts = index["artifacts"]
    filename = f"{row}-{kind}-{suffix}-{occurrence}.bin"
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
        artifacts[Path(SHA, expected_name)] = expected_payload
        artifacts[Path(SHA, actual_name)] = actual_payload
        payload = json.dumps(
            {
                "expected_path": f"{SHA}/{expected_name}",
                "actual_path": f"{SHA}/{actual_name}",
            }
        ).encode()
    else:
        payload = filename.encode()
    path = Path(SHA, filename)
    assert path not in artifacts
    artifacts[path] = payload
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


def producer_manifest(index: Evidence) -> bytes:
    artifacts = index["artifacts"]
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
        result = json.loads(artifacts[Path(item["path"])])
        for key, role in (("expected_path", "reference"), ("actual_path", "export")):
            relative = str(result[key]).removeprefix(f"{SHA}/")
            files[relative] = {
                "sha256": hashlib.sha256(artifacts[Path(SHA, relative)]).hexdigest(),
                "role": role,
            }
    return json.dumps({"commit": SHA, "files": files}).encode()


def documents(index: Evidence, manifest: bytes) -> dict[Path, bytes]:
    return {
        Path("policy.json"): json.dumps({"rows": index["rows"]}).encode(),
        Path("index.json"): json.dumps({"evidence": index["evidence"]}).encode(),
        Path(SHA, "manifest.json"): manifest,
    }


def case_files(index: Evidence, manifest: bytes | None = None) -> Mapping[Path, bytes]:
    # A saved manifest stays independent when the editable index changes.
    if manifest is None:
        manifest = producer_manifest(index)
    return MappingProxyType(index["artifacts"] | documents(index, manifest))


def check_case(
    matrix: str,
    index: Evidence,
    *,
    manifest: bytes | None = None,
) -> tuple[bool, list[str], Work]:
    inputs = case_files(index, manifest)
    return validate(
        matrix,
        SHA,
        lambda path: inputs[path].decode(),
        inputs.__contains__,
        inputs.__getitem__,
    )


def write_inputs(tmp_path: Path, matrix: str, index: Evidence) -> tuple[Path, Path]:
    # The CLI and traversal tests need the same artifacts as real files.
    directory = tmp_path / "evidence"
    directory.mkdir()
    (directory / SHA).mkdir()
    for path, payload in index["artifacts"].items():
        (directory / path).write_bytes(payload)
    return write_matrix(tmp_path, matrix), directory


def write_case(
    tmp_path: Path, rows: list[tuple[int, str]], *, unmapped_rows: Collection[int] = ()
) -> tuple[Path, Path, Evidence]:
    matrix, index = make_case(rows, unmapped_rows=unmapped_rows)
    return *write_inputs(tmp_path, matrix, index), index


def write_index(directory: Path, index: Evidence) -> None:
    for path, payload in documents(index, producer_manifest(index)).items():
        (directory / path).write_bytes(payload)


def state_captures(
    index: Evidence, row: int, state: str
) -> Iterator[dict[str, object]]:
    for theme in ("light", "dark"):
        for size in ("smallest", "largest"):
            yield make_record(
                index, row, "capture", state=state, theme=theme, text_size=size
            )


def add_judgement(
    index: Evidence,
    row: int,
    capture: dict[str, object],
) -> None:
    variant = {key: capture[key] for key in ("state", "theme", "text_size")}
    records = index["evidence"]
    mock = make_record(index, row, "mock", **variant)
    records.append(mock)
    records.append(
        make_record(
            index,
            row,
            "judgement",
            **variant,
            aspects=["layout", "hierarchy", "words"],
            capture_sha256=capture["sha256"],
            mock_sha256=mock["sha256"],
        )
    )


def add_states(index: Evidence, row: int, *states: str) -> None:
    """Bind and populate states for a row that skipped initial state evidence."""
    binding = index["rows"][str(row)]
    binding["states"] = list(states)
    binding["required_states"] = list(states)
    records = index["evidence"]
    for state in states:
        for capture in state_captures(index, row, state):
            records.append(capture)
            add_judgement(index, row, capture)
        records.append(make_record(index, row, "behaviour", state=state))


def add_reference_timing(
    index: Evidence,
    row: int,
    budget: float,
    measured: float | None,
) -> None:
    index["rows"][str(row)]["timing_budgets_ms"] = [budget]
    records = index["evidence"]
    if measured is not None:
        records.append(
            make_record(
                index,
                row,
                "timing",
                name=str(budget),
                measured_ms=measured,
                machine="reference",
            )
        )
    records.append(make_record(index, row, "reference"))


def add_action_evidence(index: Evidence, row: int, measured: int | None) -> None:
    # Row 124 exercises the saved-marks obligations under a different row number.
    budget, checks = ACTION_TIMINGS[24 if row == 124 else row]
    binding = index["rows"][str(row)]
    binding["checks"].extend(checks)
    binding["required_checks"].extend(checks)
    index["evidence"].extend(
        make_record(index, row, "check", name=name) for name in checks
    )
    add_reference_timing(index, row, budget, measured)


def test_complete_fixture_passes_repeatably_and_hashes_each_file_once(
    evidence_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text, index = make_case([(3, "Save a sentence"), (5, "Another ordinary row")])
    # Include the two files reached through a comparison result in the CLI run.
    index["rows"]["5"]["byte_comparison"] = True
    index["evidence"].append(make_record(index, 5, "byte_comparison"))
    matrix, evidence = write_inputs(evidence_dir, text, index)
    write_index(evidence, index)
    first = check(matrix, evidence, SHA)
    second = check(matrix, evidence, SHA)

    assert first[0] is True
    assert first[1] == second[1]
    assert first[2].index_passes == 1
    assert first[2].hash_reads == len(index["artifacts"])
    assert first[2].evidence_traversals == 1
    assert first[1][-1].startswith(
        "work: index_passes=1 evidence_traversals=1 hash_reads="
    )

    arguments = ["--matrix", str(matrix), "--evidence", str(evidence), "--commit", SHA]
    assert main(arguments) == 0
    first_stdout = capsys.readouterr().out
    assert first_stdout == "\n".join(first[1]) + "\n"
    assert main(arguments) == 0
    assert capsys.readouterr().out == first_stdout


@pytest.mark.parametrize("row", [24, 124])
@pytest.mark.parametrize(
    ("measured", "complete"), [(16, True), (17, False), (-1, False)]
)
def test_saved_marks_state_requires_pictures_checks_and_16_ms_at_any_row(
    row: int, measured: int, complete: bool
) -> None:
    matrix, index = make_case([(row, "Saved marks and stepping")], initial_states=False)
    add_states(index, row, "w4_session_saved_marks")
    add_action_evidence(index, row, measured)
    index["rows"][str(row)]["timing_machine"] = "reference"

    result, messages, _ = check_case(matrix, index)

    assert result is complete, messages


@pytest.mark.parametrize(
    ("plant", "reason"),
    [
        ("foreign", "foreign producer SHA"),
        ("parent_path", "artifact path is not under producer SHA"),
        ("missing_variant", "missing capture dark largest"),
        ("failed_interaction", "failed behaviour"),
        ("missing_check", "missing check row_3_specific"),
        ("missing_judge_aspect", "missing bound visual judgement"),
        ("unmapped_state", "unmapped state"),
        ("conflict", "conflicting duplicate"),
        ("reused_artifact", "producer manifest provenance mismatch"),
    ],
)
def test_planted_failures_name_row_and_reason(plant: str, reason: str) -> None:
    matrix, index = make_case()
    records: list[dict[str, object]] = index["evidence"]
    target = records[0]
    if plant == "foreign":
        target["producer_sha"] = "foreign"
    elif plant == "parent_path":
        target["path"] = f"{SHA}/../policy.json"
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

    complete, messages, _ = check_case(matrix, index)

    assert complete is False
    assert any("row 3" in line and reason in line for line in messages)


@pytest.mark.parametrize("reason", ["stale hash", "missing artifact"])
def test_planted_file_failures_name_row_and_reason(
    evidence_dir: Path, reason: str
) -> None:
    # Exercise the file lookup and digest against the bytes on disk.
    matrix, evidence, index = write_case(evidence_dir, [(3, "Save a sentence")])
    target = index["evidence"][0]
    if reason == "stale hash":
        target["sha256"] = "0" * 64
    else:
        target["path"] = f"{SHA}/gone.png"
    write_index(evidence, index)

    complete, messages, _ = check(matrix, evidence, SHA)

    assert not complete
    assert any("row 3" in line and reason in line for line in messages)


def test_timing_byte_comparison_and_reference_are_independent() -> None:
    matrix, index = make_case()
    binding = index["rows"]["3"]
    binding.update({"timing": True, "byte_comparison": True})

    complete, messages, _ = check_case(matrix, index)

    assert not complete
    assert any("missing timing" in message for message in messages)
    assert any("missing reference" in message for message in messages)
    assert any("missing verified byte_comparison" in message for message in messages)


def test_explicit_multi_state_and_shared_state_bindings_keep_row_checks() -> None:
    matrix, index = make_case(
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
    complete, messages, _ = check_case(matrix, index)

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


def test_anki_only_row_can_require_check_and_bytes_without_a_picture() -> None:
    matrix, index = make_case([(106, "Anki export bytes")], initial_states=False)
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
    records: list[dict[str, object]] = index["evidence"]
    comparison = "1" * 64
    records.append(
        make_record(
            index,
            106,
            "byte_comparison",
            expected_sha256=comparison,
            actual_sha256=comparison,
        )
    )
    records.append(make_record(index, 106, "check", name="anki_export"))
    records.append(make_record(index, 106, "check", name="anki_byte_comparison"))

    complete, messages, _ = check_case(matrix, index)

    assert complete, messages


def test_new_or_renamed_matrix_row_is_due_automatically() -> None:
    matrix, index = make_case()
    matrix += (
        "| 111 | A newly added row | existing `state_111` | actions-1 | behaviour |\n"
    )
    assert "row 111: missing mapping" in check_case(matrix, index)[1]

    matrix = matrix.replace("Save a sentence", "Renamed sentence action")
    assert (
        "row 3: mapping does not match all canonical cells"
        in check_case(matrix, index)[1]
    )


def test_empty_directory_lists_each_missing_row(evidence_dir: Path) -> None:
    matrix = write_matrix(evidence_dir, matrix_text([(3, "Save"), (50, "Delete")]))
    empty = evidence_dir / "empty"
    empty.mkdir()

    complete, messages, work = check(matrix, empty, SHA)

    assert not complete
    assert "row 3: missing mapping" in messages
    assert "row 50: missing mapping" in messages
    assert work.index_passes == 1


def test_cli_rejects_an_index_without_its_owner_policy(
    evidence_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A present but empty index still requires policy.json alongside it.
    matrix = write_matrix(evidence_dir, matrix_text([(3, "Save")]))
    (evidence_dir / "index.json").write_text("{}", encoding="utf-8")

    with pytest.raises(SystemExit) as error:
        main(
            ["--matrix", str(matrix), "--evidence", str(evidence_dir), "--commit", SHA]
        )

    assert error.value.code == 2
    assert "cannot read owner policy: policy.json is missing" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("document", "diagnostic"),
    [
        ("index.json", "cannot read evidence index"),
        ("policy.json", "cannot read owner policy"),
    ],
)
def test_cli_rejects_a_document_removed_after_discovery(
    document: str,
    diagnostic: str,
    evidence_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # With both documents initially absent a retired row would pass.
    matrix = write_matrix(evidence_dir, matrix_text([(43, "Retired")]))
    target = evidence_dir / document
    target.write_text('{"rows": {}}', encoding="utf-8")
    real_open = io.open

    def remove_before_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        if file == target:
            target.unlink()
        return real_open(file, *args, **kwargs)

    # Trigger the real read error only after the adapter's existence check.
    with monkeypatch.context() as patch, pytest.raises(SystemExit) as error:
        patch.setattr(io, "open", remove_before_open)
        main(
            ["--matrix", str(matrix), "--evidence", str(evidence_dir), "--commit", SHA]
        )

    assert error.value.code == 2
    stderr = capsys.readouterr().err
    assert diagnostic in stderr
    assert document in stderr
    assert not target.exists()


@pytest.mark.parametrize("row", [3, 43])
@pytest.mark.parametrize(
    ("document", "diagnostic"),
    [
        ("index.json", "cannot read evidence index"),
        ("policy.json", "cannot read owner policy"),
    ],
)
def test_disappearing_document_is_an_input_error_even_for_retired_rows(
    row: int, document: str, diagnostic: str
) -> None:
    # A document seen during discovery can disappear before the read.
    def read_text(path: Path) -> str:
        if path.name == document:
            raise FileNotFoundError(f"{document} vanished")
        raise AbsentDocument(path)

    artifacts: dict[Path, bytes] = {}
    with pytest.raises(InputError) as error:
        validate(
            matrix_text([(row, "Requirement")]),
            SHA,
            read_text,
            artifacts.__contains__,
            artifacts.__getitem__,
        )
    assert str(error.value) == f"{diagnostic}: {document} vanished"


def test_matrix_must_be_nonempty_and_well_formed() -> None:
    with pytest.raises(InputError, match="no numbered"):
        matrix_rows("# no rows\n")
    matrix = (
        "| 3 | one | lab | unit | checks |\n| 3 | duplicate | lab | unit | checks |\n"
    )
    with pytest.raises(InputError, match="duplicate row 3"):
        matrix_rows(matrix)


def test_exact_canonical_five_column_row_parses() -> None:
    matrix = (
        "| 3 | Watching: a saved line | existing `w3_sentence_saved` | actions-1 | "
        "The bookmark is filled and stays shown without hover. |\n"
    )

    assert list(matrix_rows(matrix)) == [3]


def test_two_passing_records_for_one_obligation_conflict() -> None:
    matrix, index = make_case()
    original = index["evidence"][0]
    duplicate = make_record(
        index,
        3,
        "capture",
        2,  # A second artifact for the same obligation.
        state="w3_sentence_saved",
        theme="light",
        text_size="smallest",
    )
    assert duplicate["sha256"] != original["sha256"]
    index["evidence"].append(duplicate)

    complete, messages, _ = check_case(matrix, index)

    assert not complete
    assert any(
        "row 3" in line and "conflicting duplicate capture" in line for line in messages
    )


def test_settings_obligations_are_owned_by_the_checker() -> None:
    # Row 52 retains its existing behaviour.
    matrix, index = make_case([(52, "Settings as today")])

    messages = check_case(matrix, index)[1]

    assert "row 52: owner mapping must mark as-today reference" in messages
    assert "row 52: as-today mapping missing 844 reference" in messages
    assert "row 52: as-today mapping missing exceptions" in messages


def add_settings_evidence(index: Evidence, state: str, checks: Collection[str]) -> None:
    add_states(index, 42, state)
    binding = index["rows"]["42"]
    # The Settings policy stays sorted even when evidence arrives in set order.
    ordered = sorted(checks)
    binding["checks"].extend(ordered)
    binding["required_checks"].extend(ordered)
    index["evidence"].extend(
        make_record(index, 42, "check", name=name) for name in checks
    )
    add_reference_timing(index, 42, 37.5, 37.5)


@pytest.mark.parametrize(
    ("removed", "reason"),
    [
        ("capture_dark_smallest", "missing capture dark smallest"),
        ("capture_dark_largest", "missing capture dark largest"),
        ("capture_light_smallest", "missing capture light smallest"),
        ("capture_light_largest", "missing capture light largest"),
        ("state", "settings require state w4_settings"),
        (
            "five_accordion_sections_in_order",
            "missing release check five_accordion_sections_in_order",
        ),
        ("working_search_field", "missing release check working_search_field"),
        ("no_preset_band", "missing release check no_preset_band"),
        ("no_more_list", "missing release check no_more_list"),
        ("timing", "missing passing timing 37.5 ms measurement"),
    ],
)
def test_row_42_each_owner_obligation_is_independently_required(
    removed: str, reason: str
) -> None:
    matrix, index = make_case([(42, "Seven-group Settings")], initial_states=False)
    state = "w4_settings_first" if removed == "state" else ROW_42_TEST_STATE
    add_settings_evidence(index, state, ROW_42_TEST_CHECKS)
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

    complete, messages, _ = check_case(matrix, index)

    assert not complete
    assert any(reason in message for message in messages)


def settings_case(tmp_path: Path, state: str) -> tuple[Path, Path]:
    """Row 42 bound to ``state`` with the four current Settings checks, 37.5 ms
    timing."""
    tmp_path.mkdir()
    text, index = make_case([(42, "Seven-group Settings")], initial_states=False)
    add_settings_evidence(index, state, sorted(ROW_42_TEST_CHECKS))
    matrix, evidence = write_inputs(tmp_path, text, index)
    write_index(evidence, index)
    return matrix, evidence


def test_row_42_reads_the_nine_rows_state_and_its_four_checks(
    evidence_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The current Settings scene has seven groups and working search.
    # Keep the removed controls absent and the 37.5 ms first-show requirement.
    matrix, evidence = settings_case(evidence_dir / "seven", ROW_42_TEST_STATE)
    arguments = ["--matrix", str(matrix), "--evidence", str(evidence), "--commit", SHA]

    assert main(arguments) == 0, capsys.readouterr().out
    assert "row 42" not in capsys.readouterr().out

    matrix, evidence = settings_case(evidence_dir / "old", "w4_settings_first")
    arguments = ["--matrix", str(matrix), "--evidence", str(evidence), "--commit", SHA]

    assert main(arguments) == 1
    assert "row 42: settings require state w4_settings" in (
        capsys.readouterr().out.splitlines()
    )


@pytest.mark.parametrize(("measured", "complete"), [(30, True), (31, False)])
def test_row_4_owner_policy_and_30_ms_boundary(measured: int, complete: bool) -> None:
    matrix, index = make_case([(4, "Undo an unsaved line")])
    add_action_evidence(index, 4, measured)

    result, messages, _ = check_case(matrix, index)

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
    field: str, value: object
) -> None:
    matrix, index = make_case()
    judgement = next(r for r in index["evidence"] if r["kind"] == "judgement")
    manifest = producer_manifest(index)
    judgement[field] = value
    messages = check_case(matrix, index, manifest=manifest)[1]

    assert any("producer manifest provenance mismatch" in line for line in messages)


def test_row_50_does_not_invent_an_844_obligation() -> None:
    matrix, index = make_case([(50, "Delete sessions")], initial_states=False)
    add_states(
        index,
        50,
        "w4_settings_sessions_delete",
        "w4_settings_sessions_deleted",
    )

    complete, messages, _ = check_case(matrix, index)

    assert complete, messages
    assert not any("844" in message for message in messages)


@pytest.mark.parametrize("foreign_first", [False, True])
def test_shared_state_must_be_declared_by_owner_and_behaviour_is_row_scoped(
    foreign_first: bool,
) -> None:
    matrix, index = make_case([(12, "Owner end card"), (86, "Shared end card")])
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
    messages = check_case(matrix, index)[1]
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
    manifest = producer_manifest(index)
    foreign = dict(owner_behaviour, row=86)
    if foreign_first:
        records.insert(0, foreign)
    else:
        records.append(foreign)
    messages = check_case(matrix, index, manifest=manifest)[1]
    assert (
        "row 86 state w1_side_review_end: artifact reused for distinct evidence"
        in messages
    )
    assert "row 86 state w1_side_review_end: missing behaviour" in messages


@pytest.mark.parametrize(("measured", "complete"), [(30, True), (31, False)])
def test_row_6_state_checks_and_owner_declared_30_ms_budget(
    measured: int, complete: bool
) -> None:
    matrix, index = make_case([(6, "Saved side")])
    add_action_evidence(index, 6, measured)

    result, messages, _ = check_case(matrix, index)

    assert result is complete, messages


def test_row_6_rejects_missing_timing() -> None:
    matrix, index = make_case([(6, "Saved side")])
    add_action_evidence(index, 6, measured=None)

    assert any(
        "missing passing timing 30 ms" in line for line in check_case(matrix, index)[1]
    )


@pytest.mark.parametrize(("measured", "complete"), [(50, True), (51, False)])
def test_row_11_state_check_and_50_ms_budget(measured: int, complete: bool) -> None:
    matrix, index = make_case([(11, "Show the line")])
    add_action_evidence(index, 11, measured)

    result, messages, _ = check_case(matrix, index)

    assert result is complete, messages


def test_row_102_cannot_jointly_invent_row_33_state() -> None:
    matrix, index = make_case(
        [(33, "Edited sentence"), (102, "Shared edited sentence")]
    )
    for row in (33, 102):
        binding = index["rows"][str(row)]
        binding["states"] = ["invented"]
        binding["required_states"] = ["invented"]
    index["rows"]["102"]["state_sources"] = {"invented": 33}

    messages = check_case(matrix, index)[1]

    assert "row 33: release mapping has stale or incomplete states" in messages
    assert "row 102: states must reuse row 33 evidence" in messages


def test_owner_can_declare_a_budget_for_an_unlisted_row() -> None:
    matrix, index = make_case([(7, "Owner timing")])
    add_reference_timing(index, 7, 25, 25)
    index["rows"]["7"]["timing_machine"] = "reference"

    complete, messages, _ = check_case(matrix, index)

    assert complete, messages


def test_retention_state_cannot_disable_picture_evidence() -> None:
    matrix, index = make_case([(47, "Retention")])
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

    messages = check_case(matrix, index)[1]

    assert "row 47: release state must be pictured" in messages


def add_retention_evidence(
    index: Evidence,
    *,
    warm: int = 16,
    cold: int = 50,
    warm_machine: str | None = None,
    dropped: str | None = None,
) -> None:
    add_states(index, 47, "w4_settings_sessions")
    checks = [name for name in ROW_47_TEST_CHECKS if name != dropped]
    binding = index["rows"]["47"]
    binding["checks"].extend(checks)
    binding["required_checks"].extend(checks)
    binding["timing_budgets_ms"] = [16, 50]
    records = index["evidence"]
    records.extend(make_record(index, 47, "check", name=name) for name in checks)
    machine = {} if warm_machine is None else {"machine": warm_machine}
    records.append(
        make_record(index, 47, "timing", name="16", measured_ms=warm, **machine)
    )
    records.append(make_record(index, 47, "timing", name="50", measured_ms=cold))
    records.append(make_record(index, 47, "reference"))


@pytest.mark.parametrize(
    ("warm", "cold", "reason"),
    [(17, 50, "16 ms measurement"), (16, 51, "50 ms measurement")],
)
def test_retention_measurements_must_meet_budgets(
    warm: int, cold: int, reason: str
) -> None:
    matrix, index = make_case([(47, "Retention")], initial_states=False)
    add_retention_evidence(index, warm=warm, cold=cold)

    assert any(reason in message for message in check_case(matrix, index)[1])


def test_retention_measurement_requires_gpubox_provenance() -> None:
    matrix, index = make_case([(47, "Retention")], initial_states=False)
    add_retention_evidence(index, warm_machine="developer-laptop")

    assert any(
        "16 ms measurement" in message for message in check_case(matrix, index)[1]
    )


@pytest.mark.parametrize("dropped", [None, "one_ask_before_quitting", "no_calls_line"])
def test_row_47_needs_one_ask_and_no_calls_line(dropped: str | None) -> None:
    # Row 47 covers Keep sessions with exactly one 'Ask before
    # quitting', the Calls line dropped; 16/50 ms gpubox timing kept.
    matrix, index = make_case([(47, "Keep sessions")], initial_states=False)
    add_retention_evidence(index, dropped=dropped)

    complete, messages, _ = check_case(matrix, index)

    if dropped is None:
        assert complete, messages
    else:
        assert not complete
        assert f"row 47: missing release check {dropped}" in messages


def test_swapping_shared_behaviour_paths_and_hashes_breaks_manifest_provenance() -> (
    None
):
    matrix, index = make_case([(12, "Owner"), (86, "Reference")], skip_state_rows={86})
    state = "w1_side_review_end"
    index["rows"]["86"].update(
        {"states": [state], "required_states": [state], "state_sources": {state: 12}}
    )
    records = index["evidence"]
    records.append(make_record(index, 86, "behaviour", state=state))
    manifest = producer_manifest(index)
    behaviours = [r for r in records if r["kind"] == "behaviour"]
    first, second = behaviours
    first["path"], second["path"] = second["path"], first["path"]
    first["sha256"], second["sha256"] = second["sha256"], first["sha256"]
    messages = check_case(matrix, index, manifest=manifest)[1]
    assert (
        sum("producer manifest provenance mismatch" in line for line in messages) == 2
    )


@pytest.mark.parametrize(
    ("unavailable", "replace_with_directory"),
    [("expected_path", False), ("actual_path", True)],
)
def test_shared_comparison_requires_regular_files_on_every_use(
    evidence_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    unavailable: str,
    replace_with_directory: bool,
) -> None:
    text, index = make_case(
        [(5, "First export"), (7, "Second export")], initial_states=False
    )
    for row in (5, 7):
        index["rows"][str(row)].update(
            states=[],
            required_states=[],
            no_states_reason="Export only",
            byte_comparison=True,
        )

    # Each row owns its result, but both results point to the same two files.
    first = make_record(index, 5, "byte_comparison")
    second = dict(first, row=7, path=f"{SHA}/second.bin")
    shared = index["artifacts"][Path(str(first["path"]))]
    index["artifacts"][Path(str(second["path"]))] = shared
    index["evidence"].extend([first, second])
    matrix, directory = write_inputs(evidence_dir, text, index)
    write_index(directory, index)
    complete, messages, baseline = check(matrix, directory, SHA)
    assert complete, messages
    assert baseline.hash_reads == len(index["artifacts"])

    target = directory / json.loads(shared)[unavailable]
    second_result = directory / str(second["path"])
    real_open = io.open
    reads: Counter[Path] = Counter()

    def change_between_rows(
        file: Any, mode: str = "r", *args: Any, **kwargs: Any
    ) -> Any:
        # The result is first hashed as bytes and later parsed as text.
        if file == second_result and mode == "r":
            target.unlink()
            if replace_with_directory:
                target.mkdir()
        if mode == "rb" and isinstance(file, Path) and file.is_relative_to(directory):
            reads[file] += 1
        return real_open(file, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(io, "open", change_between_rows)
        complete, messages, work = check(matrix, directory, SHA)

    assert not complete
    assert messages[1:-1] == ["row 7 state -: missing verified byte_comparison"]
    assert reads == Counter(directory / path for path in index["artifacts"])
    assert work == baseline


@pytest.mark.parametrize("field", ["expected_path", "actual_path"])
@pytest.mark.parametrize("invalid", ["", "."])
def test_comparison_rejects_empty_artifact_paths(field: str, invalid: str) -> None:
    matrix, index = make_case([(5, "Export")])
    index["rows"]["5"]["byte_comparison"] = True
    comparison = make_record(index, 5, "byte_comparison")
    index["evidence"].append(comparison)
    path = Path(str(comparison["path"]))
    result = json.loads(index["artifacts"][path])
    result[field] = invalid
    changed = json.dumps(result).encode()
    # Keep the producer hash valid so the checker inspects the malformed path.
    manifest = json.loads(producer_manifest(index))
    index["artifacts"][path] = changed
    comparison["sha256"] = hashlib.sha256(changed).hexdigest()
    manifest["files"][path.name]["sha256"] = comparison["sha256"]

    complete, messages, _ = check_case(
        matrix, index, manifest=json.dumps(manifest).encode()
    )

    assert not complete
    assert messages[1:-1] == ["row 5 state -: missing verified byte_comparison"]


def test_anki_comparison_requires_matching_byte_hashes() -> None:
    matrix, index = make_case([(106, "Anki export bytes")], initial_states=False)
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
        make_record(index, 106, "check", name="anki_export"),
        make_record(index, 106, "check", name="anki_byte_comparison"),
        make_record(
            index,
            106,
            "byte_comparison",
            expected_bytes="expected export",
            actual_bytes="changed export",
            expected_sha256="1" * 64,
            actual_sha256="1" * 64,
        ),
    ]

    assert any(
        "row 106 state -: missing verified byte_comparison" in message
        for message in check_case(matrix, index)[1]
    )


def test_anki_reference_cannot_be_substituted_as_export() -> None:
    matrix, index = make_case([(106, "Anki export bytes")], initial_states=False)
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
    comparison = make_record(index, 106, "byte_comparison")
    result_path = Path(str(comparison["path"]))
    payload = json.loads(index["artifacts"][result_path])
    payload["actual_path"] = payload["expected_path"]
    changed = json.dumps(payload).encode()
    index["artifacts"][result_path] = changed
    comparison["sha256"] = hashlib.sha256(changed).hexdigest()
    index["evidence"] = [
        make_record(index, 106, "check", name="anki_export"),
        make_record(index, 106, "check", name="anki_byte_comparison"),
        comparison,
    ]

    assert any(
        "missing verified byte_comparison" in line
        for line in check_case(matrix, index)[1]
    )


def test_110_rows_still_make_one_evidence_traversal_and_one_hash_per_file() -> None:
    custom_states = {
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
    }
    shared_states = {86: 12, 102: 33, 109: 107, 110: 108}
    text, index = make_case(
        [(number, f"Requirement {number}") for number in range(1, 111)],
        skip_state_rows={42, 47, 106, *custom_states, *shared_states},
    )
    bindings = index["rows"]
    records: list[dict[str, object]] = index["evidence"]
    add_action_evidence(index, 4, 30)
    add_action_evidence(index, 6, 30)
    add_action_evidence(index, 11, 50)
    for row, states in custom_states.items():
        add_states(index, row, *states)
    for row in (52, 56, 59):
        bindings[str(row)].update(
            {
                "as_today": True,
                "reference_844": True,
                "exceptions": ["owner-documented exception set"],
            }
        )
        records.append(make_record(index, row, "reference", name="844"))

    add_settings_evidence(index, ROW_42_TEST_STATE, sorted(ROW_42_TEST_CHECKS))
    add_action_evidence(index, 24, 16)

    for row, source in shared_states.items():
        state = state_for(source)
        bindings[str(row)].update(
            {
                "states": [state],
                "required_states": [state],
                "state_sources": {state: source},
                "pictured": True,
            }
        )
        records.append(make_record(index, row, "behaviour", state=state))
    for row in (109, 110):
        bindings[str(row)].update(
            {
                "replacement": True,
                "replacement_source": "Decision #274",
                "checks": [f"row_{row}_specific", "no_special_dialog"],
                "required_checks": [f"row_{row}_specific", "no_special_dialog"],
            }
        )
        records.append(make_record(index, row, "check", name="no_special_dialog"))

    add_retention_evidence(index)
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
        item for item in records if item["row"] != 106 or item["kind"] != "check"
    ]
    records.extend(
        [
            make_record(index, 106, "check", name="anki_export"),
            make_record(index, 106, "check", name="anki_byte_comparison"),
            make_record(
                index,
                106,
                "byte_comparison",
                expected_sha256="1" * 64,
                actual_sha256="1" * 64,
            ),
        ]
    )
    inputs = case_files(index)
    manifest = json.loads(inputs[Path(SHA, "manifest.json")])
    expected_reads = Counter(Path(SHA, name) for name in manifest["files"])

    def run() -> tuple[list[str], Work]:
        # The checker also parses timing and comparison JSON as text. Count
        # the binary reads used for hashing independently of those parses.
        reads: Counter[Path] = Counter()

        def read_artifact(path: Path) -> bytes:
            reads[path] += 1
            return inputs[path]

        complete, messages, work = validate(
            text,
            SHA,
            lambda path: inputs[path].decode(),
            inputs.__contains__,
            read_artifact,
        )
        assert complete, messages
        assert messages[0] == "rows 110; incomplete/failed 0"
        assert reads == expected_reads
        assert work == Work(
            index_passes=1, evidence_traversals=1, hash_reads=len(expected_reads)
        )
        return messages, work

    first = run()
    assert run() == first


def test_cli_returns_nonzero_with_short_summary(
    evidence_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    matrix = write_matrix(evidence_dir, matrix_text([(3, "Save a sentence")]))
    empty = evidence_dir / "empty"
    empty.mkdir()

    assert (
        main(["--matrix", str(matrix), "--evidence", str(empty), "--commit", SHA]) == 1
    )
    output = capsys.readouterr().out
    assert "rows 1; incomplete/failed 1" in output
    assert "row 3: missing mapping" in output
