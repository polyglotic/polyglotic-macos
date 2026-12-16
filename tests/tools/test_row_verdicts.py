"""Per-row verdicts on one SHA (1802): `tools.row_verdicts` joins the
`@pytest.mark.row(N)` marks in a `tests/` tree with JUnit reports from one
commit, and (given 1206's evidence) the picture half, into one verdict per
row. Each test drives `main(argv)` on a tmp tree and synthetic reports and
reads only stdout, stderr and the exit code."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from xml.sax.saxutils import quoteattr

import pytest
from tests.tools.test_parity_evidence import SHA as EVIDENCE_SHA
from tests.tools.test_parity_evidence import write_case, write_index

from tools import row_verdicts

ROOT = Path(__file__).resolve().parents[2]
SHA = "abc123"

# (classname, name, outcome) with outcome passed, failed, error or skipped.
Case = tuple[str, str, str]


def write_tests(tmp_path: Path, files: dict[str, str]) -> Path:
    tests = tmp_path / "tests"
    for name, source in files.items():
        path = tests / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source), encoding="utf-8")
    return tests


def write_junit(path: Path, cases: list[Case], suite: str = SHA) -> Path:
    body = []
    for classname, name, outcome in cases:
        inner = {
            "passed": "",
            "failed": '<failure message="assert">x</failure>',
            "error": '<error message="setup">x</error>',
            "skipped": '<skipped type="pytest.skip" message="linux"/>',
        }[outcome]
        body.append(
            f"<testcase classname={quoteattr(classname)} name={quoteattr(name)}"
            f' time="0.01">{inner}</testcase>'
        )
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?><testsuites>'
        f'<testsuite name={quoteattr(suite)} errors="0" failures="0"'
        f' skipped="0" tests="{len(cases)}">'
        + "".join(body)
        + "</testsuite></testsuites>",
        encoding="utf-8",
    )
    return path


def write_rows(
    tmp_path: Path, rows: list[int], withdrawn: dict[str, str] | None = None
) -> Path:
    path = tmp_path / "rows.json"
    path.write_text(
        json.dumps({"rows": rows, "withdrawn": withdrawn or {}}), encoding="utf-8"
    )
    return path


def run(
    capsys: pytest.CaptureFixture[str],
    rows: Path,
    tests: Path,
    reports: list[Path],
    *extra: str,
) -> tuple[int, str, str]:
    code = row_verdicts.main(
        [
            "--rows",
            str(rows),
            "--commit",
            SHA,
            "--junit",
            *map(str, reports),
            "--tests",
            str(tests),
            "--no-head-check",
            *extra,
        ]
    )
    out, err = capsys.readouterr()
    return code, out, err


def row_line(out: str, row: int) -> str:
    lines = [line for line in out.splitlines() if line.startswith(f"row {row}: ")]
    assert len(lines) == 1, out
    return lines[0]


def node_ids(line: str) -> dict[str, str]:
    """`row N: VERDICT | status node | status node` -> {node: status}."""
    parts = [part.split(" ", 1) for part in line.split(" | ")[1:]]
    return {node: status for status, node in parts}


TWO_ROW_5 = """
    import pytest

    @pytest.mark.row(5)
    def test_one():
        pass

    @pytest.mark.row(5)
    def test_two():
        pass
"""


def test_a_row_passes_only_when_every_marked_test_passed_on_the_same_sha(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tests = write_tests(tmp_path, {"test_a.py": TWO_ROW_5})
    rows = write_rows(tmp_path, [5])
    mixed = write_junit(
        tmp_path / "mixed.xml",
        [
            ("tests.test_a", "test_one", "passed"),
            ("tests.test_a", "test_two", "failed"),
        ],
    )

    code, out, _ = run(capsys, rows, tests, [mixed])

    line = row_line(out, 5)
    assert line.startswith("row 5: FAIL")
    assert node_ids(line) == {
        "tests/test_a.py::test_one": "passed",
        "tests/test_a.py::test_two": "failed",
    }
    assert code == 1

    only_one = write_junit(
        tmp_path / "one.xml", [("tests.test_a", "test_one", "passed")]
    )
    code, out, _ = run(capsys, rows, tests, [only_one])
    assert not row_line(out, 5).startswith("row 5: PASS")
    assert code == 1

    both = write_junit(
        tmp_path / "both.xml",
        [
            ("tests.test_a", "test_one", "passed"),
            ("tests.test_a", "test_two", "passed"),
        ],
    )
    code, out, _ = run(capsys, rows, tests, [both])
    line = row_line(out, 5)
    assert line.startswith("row 5: PASS")
    assert set(node_ids(line)) == {
        "tests/test_a.py::test_one",
        "tests/test_a.py::test_two",
    }
    assert code == 0


def test_a_skipped_marked_test_never_makes_a_row_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tests = write_tests(tmp_path, {"test_a.py": TWO_ROW_5})
    report = write_junit(
        tmp_path / "linux.xml",
        [
            ("tests.test_a", "test_one", "passed"),
            ("tests.test_a", "test_two", "skipped"),
        ],
    )

    code, out, _ = run(capsys, write_rows(tmp_path, [5]), tests, [report])

    line = row_line(out, 5)
    assert line.startswith("row 5: NO-EVIDENCE")
    assert node_ids(line)["tests/test_a.py::test_two"] == "skipped"
    assert code == 1


def test_a_marked_test_absent_from_every_report_is_no_evidence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tests = write_tests(tmp_path, {"test_a.py": TWO_ROW_5})
    first = write_junit(tmp_path / "1.xml", [("tests.test_a", "test_one", "passed")])
    second = write_junit(tmp_path / "2.xml", [("tests.test_a", "test_one", "passed")])

    code, out, _ = run(capsys, write_rows(tmp_path, [5, 6]), tests, [first, second])

    line = row_line(out, 5)
    assert line.startswith("row 5: NO-EVIDENCE")
    assert node_ids(line)["tests/test_a.py::test_two"] == "absent"
    assert row_line(out, 6).startswith("row 6: NO-EVIDENCE")
    assert code == 1


def test_junit_from_another_sha_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tests = write_tests(tmp_path, {"test_a.py": TWO_ROW_5})
    good = write_junit(
        tmp_path / "good.xml",
        [
            ("tests.test_a", "test_one", "passed"),
            ("tests.test_a", "test_two", "passed"),
        ],
    )
    stale = write_junit(
        tmp_path / "stale.xml",
        [
            ("tests.test_a", "test_one", "passed"),
            ("tests.test_a", "test_two", "passed"),
        ],
        suite="def456",
    )

    code, out, err = run(capsys, write_rows(tmp_path, [5]), tests, [good, stale])

    assert code == 2
    assert "stale.xml" in err
    assert "def456" in err
    assert "row 5:" not in out


def test_a_failure_in_any_report_beats_a_pass_in_another(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tests = write_tests(tmp_path, {"test_a.py": TWO_ROW_5})
    rows = write_rows(tmp_path, [5])
    passing = write_junit(
        tmp_path / "pass.xml",
        [
            ("tests.test_a", "test_one", "passed"),
            ("tests.test_a", "test_two", "passed"),
        ],
    )
    failing = write_junit(
        tmp_path / "fail.xml",
        [("tests.test_a", "test_one", "passed"), ("tests.test_a", "test_two", "error")],
    )

    for order in ([passing, failing], [failing, passing]):
        code, out, _ = run(capsys, rows, tests, order)
        line = row_line(out, 5)
        assert line.startswith("row 5: FAIL"), order
        assert node_ids(line)["tests/test_a.py::test_two"] == "failed"
        assert code == 1


def test_skipped_here_and_passed_on_the_reference_report_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tests = write_tests(
        tmp_path,
        {
            "test_a.py": """
                import pytest

                @pytest.mark.row(114)
                @pytest.mark.timing
                def test_timing():
                    pass
            """
        },
    )
    rows = write_rows(tmp_path, [114])
    linux = write_junit(
        tmp_path / "linux.xml", [("tests.test_a", "test_timing", "skipped")]
    )
    reference = write_junit(
        tmp_path / "reference.xml", [("tests.test_a", "test_timing", "passed")]
    )

    for order in ([linux, reference], [reference, linux]):
        code, out, _ = run(capsys, rows, tests, order)
        assert (
            row_line(out, 114) == "row 114: PASS | passed tests/test_a.py::test_timing"
        )
        assert code == 0


def test_module_class_and_parametrized_row_marks_are_joined(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tests = write_tests(
        tmp_path,
        {
            "test_module.py": """
                import pytest

                pytestmark = pytest.mark.row(7)

                def test_m():
                    pass

                def helper():
                    pass
            """,
            "ui/test_listed.py": """
                import pytest

                pytestmark = [pytest.mark.row(8), pytest.mark.timing]

                class TestListed:
                    def test_l(self):
                        pass
            """,
            "test_class.py": """
                import pytest

                @pytest.mark.row(9)
                class TestMarked:
                    def test_one(self):
                        pass

                    def test_two(self):
                        pass

                def test_unmarked():
                    pass
            """,
            "test_param.py": """
                import pytest

                @pytest.mark.parametrize("x", [1, 2])
                @pytest.mark.row(10)
                def test_p(x):
                    pass
            """,
        },
    )
    report = write_junit(
        tmp_path / "all.xml",
        [
            ("tests.test_module", "test_m", "passed"),
            ("tests.ui.test_listed.TestListed", "test_l", "passed"),
            ("tests.test_class.TestMarked", "test_one", "passed"),
            ("tests.test_class.TestMarked", "test_two", "passed"),
            ("tests.test_class", "test_unmarked", "failed"),
            ("tests.test_param", "test_p[1]", "passed"),
            ("tests.test_param", "test_p[2]", "passed"),
        ],
    )

    code, out, _ = run(capsys, write_rows(tmp_path, [7, 8, 9, 10]), tests, [report])

    assert node_ids(row_line(out, 7)) == {"tests/test_module.py::test_m": "passed"}
    assert node_ids(row_line(out, 8)) == {
        "tests/ui/test_listed.py::TestListed::test_l": "passed"
    }
    assert node_ids(row_line(out, 9)) == {
        "tests/test_class.py::TestMarked::test_one": "passed",
        "tests/test_class.py::TestMarked::test_two": "passed",
    }
    assert node_ids(row_line(out, 10)) == {
        "tests/test_param.py::test_p[1]": "passed",
        "tests/test_param.py::test_p[2]": "passed",
    }
    for row in (7, 8, 9, 10):
        assert row_line(out, row).startswith(f"row {row}: PASS")
    assert code == 0


def test_every_row_prints_once_and_withdrawn_rows_say_withdrawn(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tests = write_tests(
        tmp_path,
        {
            "test_a.py": """
                import pytest

                @pytest.mark.row(1)
                def test_one():
                    pass

                @pytest.mark.row(1)
                @pytest.mark.row(3)
                def test_shared():
                    pass
            """
        },
    )
    rows = write_rows(tmp_path, [1, 2, 3, 4], {"2": "DECISIONS #999 (test)"})
    report = write_junit(
        tmp_path / "r.xml",
        [
            ("tests.test_a", "test_one", "passed"),
            ("tests.test_a", "test_shared", "failed"),
        ],
    )

    code, out, _ = run(capsys, rows, tests, [report])

    lines = out.splitlines()
    assert [line.split(":")[0] for line in lines[:-1]] == [
        "row 1",
        "row 2",
        "row 3",
        "row 4",
    ]
    assert lines[1] == "row 2: WITHDRAWN | DECISIONS #999 (test)"
    assert lines[0].startswith("row 1: FAIL")
    assert lines[2].startswith("row 3: FAIL")
    assert lines[3] == "row 4: NO-EVIDENCE | no marked test"
    assert lines[-1] == "4 rows: PASS 0, FAIL 2, NO-EVIDENCE 1, WITHDRAWN 1, RETIRED 0"
    assert code == 1


def test_a_mark_for_an_unknown_row_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tests = write_tests(
        tmp_path,
        {
            "test_a.py": """
                import pytest

                class TestStray:
                    @pytest.mark.row(999)
                    def test_stray(self):
                        pass
            """
        },
    )
    report = write_junit(
        tmp_path / "r.xml", [("tests.test_a.TestStray", "test_stray", "passed")]
    )

    code, out, err = run(capsys, write_rows(tmp_path, [1]), tests, [report])

    assert code == 2
    assert "tests/test_a.py::TestStray::test_stray" in err
    assert "999" in err
    assert out == ""


def test_the_committed_row_list_is_1_to_120_once_each() -> None:
    data = json.loads((ROOT / "tools/parity_rows_0_2_0.json").read_text("utf-8"))

    assert data["rows"] == list(range(1, 121))
    assert data["withdrawn"] == {}


def test_row_114_marks_in_this_checkout_are_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Old line-player controls still run as historical tests. Row evidence uses the current reader and app.
    report = write_junit(tmp_path / "empty.xml", [])

    code, out, err = run(
        capsys, ROOT / "tools/parity_rows_0_2_0.json", ROOT / "tests", [report]
    )

    assert err == ""
    assert node_ids(row_line(out, 114)) == dict.fromkeys(
        (
            (
                "tests/test_history_playback.py::"
                "test_playing_a_line_emits_its_own_stretch_and_never_the_neighbours"
            ),
            (
                "tests/test_history_playback.py::"
                "test_no_block_is_written_after_stop_returns[read]"
            ),
            (
                "tests/test_history_playback.py::"
                "test_no_block_is_written_after_stop_returns[write]"
            ),
            "tests/test_transcript_player.py::test_reading_an_opus_file_from_an_offset",
            (
                "tests/ui_next/test_history_page.py::"
                "test_reopened_session_plays_and_seeks_across_a_gap[legacy]"
            ),
            (
                "tests/ui_next/test_history_page.py::"
                "test_reopened_session_plays_and_seeks_across_a_gap[late-start]"
            ),
            (
                "tests/shell/test_record_pause_resume.py::"
                "test_record_button_pause_and_resume_reopen_one_session_with_a_playable_gap"
            ),
        ),
        "absent",
    )
    assert out.splitlines()[-1].startswith("120 rows: ")
    assert code == 1


def test_a_row_with_passing_tests_but_missing_pictures_is_not_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    matrix, evidence, index = write_case(
        tmp_path, [(3, "Save a sentence"), (5, "Another ordinary row")]
    )
    index["evidence"] = [
        record
        for record in index["evidence"]
        if not (record["row"] == 5 and record["kind"] == "capture")
    ]
    write_index(evidence, index)
    tests = write_tests(
        tmp_path,
        {
            "test_a.py": """
                import pytest

                @pytest.mark.row(3)
                def test_three():
                    pass

                @pytest.mark.row(5)
                def test_five():
                    pass
            """
        },
    )
    report = write_junit(
        tmp_path / "r.xml",
        [
            ("tests.test_a", "test_three", "passed"),
            ("tests.test_a", "test_five", "passed"),
        ],
        suite=EVIDENCE_SHA,
    )
    assert EVIDENCE_SHA == SHA  # one commit for both halves

    code, out, _ = run(
        capsys,
        write_rows(tmp_path, [3, 5]),
        tests,
        [report],
        "--matrix",
        str(matrix),
        "--evidence",
        str(evidence),
    )

    assert row_line(out, 3).startswith("row 3: PASS")
    five = row_line(out, 5)
    assert five.startswith("row 5: NO-EVIDENCE")
    assert "pictures: row 5 state state_5: missing capture" in five
    assert code == 1


def test_a_checkout_at_another_sha_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "checkout"
    tests = write_tests(repo, {"test_a.py": TWO_ROW_5})
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git[:3], "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "t"], check=True)
    head = subprocess.run(
        [*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    rows = write_rows(tmp_path, [5])

    def scan(commit: str) -> tuple[int, str, str]:
        report = write_junit(
            tmp_path / "r.xml",
            [
                ("tests.test_a", "test_one", "passed"),
                ("tests.test_a", "test_two", "passed"),
            ],
            suite=commit,
        )
        code = row_verdicts.main(
            ["--rows", str(rows), "--commit", commit, "--junit", str(report)]
            + ["--tests", str(tests)]
        )
        out, err = capsys.readouterr()
        return code, out, err

    code, out, err = scan(SHA)
    assert code == 2
    assert head in err
    assert out == ""

    code, out, _ = scan(head)
    assert row_line(out, 5).startswith("row 5: PASS")
    assert code == 0


def test_retired_rows_are_reported_retired_never_pass_or_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Crosswalk 1787 (signed 2026-12-04) retired Settings rows 43, 46 and 58:
    # no evidence is owed, and a passing marked test cannot make one PASS.
    retired = (43, 46, 58)
    matrix, evidence, index = write_case(
        tmp_path,
        [(3, "Save a sentence"), *((row, f"Retired row {row}") for row in retired)],
    )
    for row in retired:
        del index["rows"][str(row)]
    index["evidence"] = [r for r in index["evidence"] if r["row"] not in retired]
    write_index(evidence, index)
    tests = write_tests(
        tmp_path,
        {
            "test_a.py": """
                import pytest

                @pytest.mark.row(3)
                def test_three():
                    pass

                @pytest.mark.row(58)
                def test_old_presets():
                    pass
            """
        },
    )
    report = write_junit(
        tmp_path / "r.xml",
        [
            ("tests.test_a", "test_three", "passed"),
            ("tests.test_a", "test_old_presets", "passed"),
        ],
        suite=EVIDENCE_SHA,
    )
    rows = write_rows(tmp_path, [3, *retired])
    pictures = ["--matrix", str(matrix), "--evidence", str(evidence)]

    for extra in ([], pictures):
        code, out, _ = run(capsys, rows, tests, [report], *extra)

        assert row_line(out, 3).startswith("row 3: PASS")
        for row in retired:
            verdict, *details = row_line(out, row).split(" | ")
            assert verdict == f"row {row}: RETIRED", details
            assert len(details) == 1 and "crosswalk 1787" in details[0], details
        assert out.splitlines()[-1] == (
            "4 rows: PASS 1, FAIL 0, NO-EVIDENCE 0, WITHDRAWN 0, RETIRED 3"
        )
        assert code == 0

    # A retired row still mapped as an as-today requirement is a contradiction.
    index["rows"]["46"] = {"as_today": True, "reference_844": True}
    write_index(evidence, index)

    code, out, _ = run(capsys, rows, tests, [report], *pictures)

    forty_six = row_line(out, 46)
    assert forty_six.startswith("row 46: FAIL")
    assert forty_six.endswith(
        "pictures: row 46: retired, but still mapped as an as-today requirement"
    )
    assert code == 1


def test_rows_60_to_63_are_active_and_pass_when_marked_tests_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Settings search is live (DECISIONS #353, #2088): rows 60-63 are active
    # and PASS when their marked tests pass, while 43, 46, 58 remain RETIRED.
    from tools import parity_evidence

    for row in (60, 61, 62, 63):
        assert row not in parity_evidence.RETIRED_ROWS
    assert "nine rows are the page" not in parity_evidence.RETIRED_ROWS[46]
    assert "preset menu" not in parity_evidence.RETIRED_ROWS[58]

    tests = write_tests(
        tmp_path,
        {
            "test_search.py": """
                import pytest

                @pytest.mark.row(60)
                def test_search_results():
                    pass

                @pytest.mark.row(61)
                def test_search_aliases():
                    pass

                @pytest.mark.row(62)
                def test_search_elsewhere():
                    pass

                @pytest.mark.row(63)
                def test_search_empty():
                    pass
            """
        },
    )
    report = write_junit(
        tmp_path / "r.xml",
        [
            ("tests.test_search", "test_search_results", "passed"),
            ("tests.test_search", "test_search_aliases", "passed"),
            ("tests.test_search", "test_search_elsewhere", "passed"),
            ("tests.test_search", "test_search_empty", "passed"),
        ],
    )
    committed = ROOT / "tools" / "parity_rows_0_2_0.json"

    code, out, _ = run(capsys, committed, tests, [report])

    for row in (60, 61, 62, 63):
        assert row_line(out, row).startswith(f"row {row}: PASS | "), row_line(out, row)
    for row in (43, 46, 58):
        verdict, *details = row_line(out, row).split(" | ")
        assert verdict == f"row {row}: RETIRED", details
        assert len(details) == 1 and "crosswalk 1787" in details[0], details
    assert code == 1  # the other rows have no evidence in this tmp tree


def test_retired_rows_never_mask_active_row_marks_in_tests() -> None:
    """RETIRED_ROWS must never mask any active @pytest.mark.row(N) test in tests/,
    and search rows 60-63 must be active in parity_rows_0_2_0.json and marked."""
    from tools import parity_evidence

    rows, _withdrawn = row_verdicts.load_rows(ROOT / "tools/parity_rows_0_2_0.json")
    marked = row_verdicts.scan(ROOT / "tests")
    masked = sorted(set(marked) & set(parity_evidence.RETIRED_ROWS))
    assert not masked, [
        (row, parity_evidence.RETIRED_ROWS[row], [t.node_id for t in marked[row]])
        for row in masked
    ]
    search_rows = {60, 61, 62, 63}
    assert search_rows <= set(rows)
    assert search_rows.isdisjoint(parity_evidence.RETIRED_ROWS)
    assert search_rows <= set(marked), sorted(search_rows - set(marked))


# Lab states crosswalk 1787 (signed 2026-12-04) replaced for rows 55 and 60-63;
# row 66's live UI lab states remain under the `w4_learning_pack_` family (2954).
REPLACED_STATES = {
    "w4_settings_links",
    "w4_settings_readings",
    "w4_learning",
    "w4_learning_several",
    "w4_learning_built_in_recorded",
}
REPLACED_PREFIXES = ("w4_languages_pack_", "w4_settings_search")


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in _strings(k) + _strings(v)]
    if isinstance(value, list | tuple | set | frozenset):
        return [s for item in value for s in _strings(item)]
    return []


def test_no_constant_names_a_state_the_signed_crosswalk_replaced() -> None:
    from tools.ui_lab import pages

    from tools import parity_evidence

    named = [
        (f"{module.__name__}.{name}", text)
        for module in (parity_evidence, row_verdicts)
        for name, value in vars(module).items()
        if name.isupper()
        for text in _strings(value)
    ]
    stale = [
        (where, text)
        for where, text in named
        if text in REPLACED_STATES or text.startswith(REPLACED_PREFIXES)
    ]
    assert not stale, stale
    # The check must see the constants that hold states at all, and row 66's
    # pack states must match what the UI lab actually registers.
    assert ("tools.parity_evidence.RELEASE_STATES", "w4_learning_pack_offer") in named
    registered = {state.name.removeprefix("ui_next.") for state in pages.STATES}
    assert set(parity_evidence.RELEASE_STATES[66]) <= registered


def test_a_parametrized_case_missing_from_every_report_is_not_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Reports from a -k-filtered or sharded run hold only some cases; the
    cases a row owes come from collecting --tests, not from those reports."""
    tests = write_tests(
        tmp_path,
        {
            "test_p.py": """
                import pytest

                @pytest.mark.row(5)
                @pytest.mark.parametrize("n", [1, 2])
                def test_p(n):
                    assert n == 1
            """
        },
    )
    report = write_junit(tmp_path / "j.xml", [("tests.test_p", "test_p[1]", "passed")])

    code, out, _ = run(capsys, write_rows(tmp_path, [5]), tests, [report])

    line = row_line(out, 5)
    assert line.startswith("row 5: NO-EVIDENCE"), line
    assert node_ids(line) == {
        "tests/test_p.py::test_p[1]": "passed",
        "tests/test_p.py::test_p[2]": "absent",
    }
    assert code == 1


def test_collect_only_ignores_real_profile_mtime_bump_while_normal_run_fails(
    tmp_path: Path,
) -> None:
    """`--collect-only` (used by `tools.row_verdicts`) runs zero tests and must
    not fail if a live Polyglotic app writes to a real profile folder during
    collection, while normal runs (`collectonly=False`) still enforce RULES #30."""
    real_home = tmp_path / "learner"
    live_folder = real_home / ".local" / "share" / "Polyglotic-Preview Data"
    live_folder.mkdir(parents=True)
    probe = live_folder / "history.db-wal"
    initial_bytes = b"pre-existing-wal-frame"
    probe.write_bytes(initial_bytes)
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / "touch_real_profile_plugin.py").write_text(
        textwrap.dedent(
            """
            import os
            from pathlib import Path

            def pytest_collection_finish(session):
                target = Path(os.environ["POLYGLOTIC_COLLECT_PROBE"])
                st = target.stat()
                os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 60_000_000_000))
            """
        ),
        encoding="utf-8",
    )

    def invoke(probe_path: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        existing_pythonpath = env.get("PYTHONPATH")
        env.update(
            HOME=str(real_home),
            USERPROFILE=str(real_home),
            APPDATA=str(real_home / "AppData" / "Roaming"),
            LOCALAPPDATA=str(real_home / "AppData" / "Local"),
            POLYGLOTIC_TIMING_RECORD=str(tmp_path / "timings"),
            POLYGLOTIC_COLLECT_PROBE=str(probe_path),
            PYTHONPATH=(
                f"{plugin_dir}{os.pathsep}{existing_pythonpath}"
                if existing_pythonpath
                else str(plugin_dir)
            ),
        )
        env.pop("PYTEST_ADDOPTS", None)
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "-p",
                "touch_real_profile_plugin",
                *extra,
                "tests/tools/test_row_verdicts.py::test_the_committed_row_list_is_1_to_120_once_each",
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    expected_entries = [probe.name]

    mtime_before_collect = probe.stat().st_mtime_ns
    collected = invoke(probe, "--collect-only")
    collect_said = collected.stdout + collected.stderr
    assert probe.is_file(), collect_said
    assert sorted(p.name for p in live_folder.iterdir()) == expected_entries
    assert probe.read_bytes() == initial_bytes
    assert probe.stat().st_mtime_ns > mtime_before_collect, collect_said
    assert collected.returncode == 0, collect_said
    assert "RULES #30" not in collect_said

    mtime_before_run = probe.stat().st_mtime_ns
    executed = invoke(probe)
    run_said = executed.stdout + executed.stderr
    assert probe.is_file(), run_said
    assert sorted(p.name for p in live_folder.iterdir()) == expected_entries
    assert probe.read_bytes() == initial_bytes
    assert probe.stat().st_mtime_ns > mtime_before_run, run_said
    assert "1 passed" in run_said, run_said
    assert executed.returncode == pytest.ExitCode.TESTS_FAILED, run_said
    assert "RULES #30" in run_said
    assert str(live_folder) in run_said
