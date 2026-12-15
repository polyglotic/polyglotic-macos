"""The private Linux runner partitions whole files and keeps pytest failures."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tools import ci_batches


def test_the_plan_runs_every_test_file_once_in_pytests_order(tmp_path: Path) -> None:
    files = {
        "tests/test_a.py": "x" * 9000,
        "tests/test_schema_versions.py": "x",
        "tests/tools/test_b.py": "x" * 3000,
        "tests/ui_next/test_c.py": "x" * 6000,
        "tests/ui_next/test_d.py": "x" * 6000,
        "tests/helper.py": "x",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    batches = ci_batches.make_plan(tmp_path, 4)
    assert batches == [
        ["tests/test_a.py"],
        ["tests/tools/test_b.py"],
        ["tests/ui_next/test_c.py"],
        ["tests/ui_next/test_d.py"],
    ]  # Only Windows and macOS fetch tags for the schema test.


def test_small_shell_files_share_the_load_without_splitting_files(
    tmp_path: Path,
) -> None:
    # A size-only cut would put every process-heavy shell case in one batch.
    shell = [f"tests/shell/test_app_{n}.py" for n in range(6)]
    files = ["tests/adapters/test_before.py", *shell, "tests/test_after.py"]
    for name in files:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * (100 if name in shell else 2400))

    batches = ci_batches.make_plan(tmp_path, 5)
    assert [file for batch in batches for file in batch] == files
    assert max(len(set(batch).intersection(shell)) for batch in batches) <= 3


def junit(cases: str) -> bytes:
    return f"<testsuites><testsuite>{cases}</testsuite></testsuites>".encode()


def test_a_failure_or_a_missing_report_is_never_a_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    passing = tmp_path / "junit-0-0.xml"
    passing.write_bytes(
        junit(
            '<testcase file="tests/test_a.py" classname="tests.test_a" name="t" time="2"/>'
        )
    )
    failing = tmp_path / "junit-0.xml"
    failing.write_bytes(junit(
        '<testcase classname="each" name="uv run --no-sync mypy" file="each" time="9">'
        '<failure message="exit 1">src/x.py:1: error: no</failure></testcase>'
    ))  # fmt: skip
    results = ci_batches.read_reports([passing])
    assert ci_batches.report(results, []) == 0
    assert ci_batches.report(results, ["tests 0-1"]) == 1
    results = ci_batches.read_reports([passing, failing])
    assert ci_batches.report(results, []) == 1
    said = capsys.readouterr().out
    assert (
        "FAILED each::uv run --no-sync mypy - exit 1" in said
        and "src/x.py:1: error: no" in said
    )
    assert ci_batches.summary(results, []) == "1 failed, 1 passed"


def test_an_entirely_empty_timing_plan_succeeds_but_errors_and_failures_do_not(
    tmp_path: Path,
) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers = timing: wall clock\n")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_plain.py").write_text("def test_plain(): assert True\n")
    base = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "tools.pytest_empty_ok",
        "--empty-selection-ok",
    ]
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    subprocess.run([*base, "-m", "timing", "tests"], cwd=tmp_path, env=env, check=True)
    (tests / "test_plain.py").write_text("def test_plain(): assert False\n")
    assert (
        subprocess.run([*base, "tests"], cwd=tmp_path, env=env, check=False).returncode
        == 1
    )
    (tests / "test_broken.py").write_text("this is not python\n")
    assert (
        subprocess.run([*base, "tests"], cwd=tmp_path, env=env, check=False).returncode
        == 2
    )
