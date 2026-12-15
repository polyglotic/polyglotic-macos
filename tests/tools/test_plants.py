"""Plant receipts exercise the command exactly as an agent invokes it."""

from __future__ import annotations

import os
import py_compile
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

TOOL = Path(__file__).parents[2] / "tools" / "plants.py"

TIMEOUT_SECONDS = 5 if sys.platform == "linux" else 30
"""Linux has room for the control to start pytest within five seconds. Keep
the longer allowance elsewhere: on Windows, a two-second deadline timed out
the control itself before any plant ran (desktop #1541)."""

SLOW_PLANT_SECONDS = 20 * TIMEOUT_SECONDS
"""How long the slow plant's test sleeps: far past `TIMEOUT_SECONDS`, so
that plant always times out however quickly pytest starts."""


def _project(tmp_path: Path, *, value: str = "return 1") -> tuple[Path, bytes]:
    module = tmp_path / "example.py"
    module.write_text(f"def value():\n    {value}\n", encoding="utf-8")
    original = module.read_bytes()
    (tmp_path / "test_example.py").write_text(
        "from example import value\n\ndef test_value():\n    assert value() == 1\n",
        encoding="utf-8",
    )
    return module, original


def _run(tmp_path: Path, toml: str, *options: str) -> subprocess.CompletedProcess[str]:
    config = tmp_path / "PLANTS.toml"
    config.write_text(textwrap.dedent(toml), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(TOOL), str(config), *options],
        cwd=tmp_path,
        # Each control and plant launches pytest for a standalone example.
        # It needs no project plugins, and loading them costs every launch.
        env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        text=True,
        capture_output=True,
        check=False,
    )


def test_a_plant_that_breaks_the_code_is_red_with_its_first_failing_line(
    tmp_path: Path,
) -> None:
    module, original = _project(tmp_path)
    result = _run(
        tmp_path,
        """
        [[plant]]
        name = "wrong value"
        file = "example.py"
        find = "return 1"
        replace = "return 2"
        tests = ["test_example.py::test_value"]
        """,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| wrong value | example.py |" in result.stdout
    assert "test_example.py:4: assert 2 == 1 | red |" in result.stdout
    assert module.read_bytes() == original


def test_a_plant_its_tests_miss_is_green_and_fails_the_run(tmp_path: Path) -> None:
    module, original = _project(tmp_path)
    result = _run(
        tmp_path,
        """
        [[plant]]
        name = "uncovered addition"
        file = "example.py"
        find = "return 1"
        replace = "return 1 + 0"
        tests = ["test_example.py::test_value"]
        """,
    )
    assert result.returncode == 1
    assert "| 0 | — | GREEN (plant missed) |" in result.stdout
    assert module.read_bytes() == original


def test_the_file_is_restored_after_every_plant_even_on_timeout(
    tmp_path: Path,
) -> None:
    module, module_original = _project(tmp_path)
    test_file = tmp_path / "test_example.py"
    test_original = test_file.read_bytes()
    result = _run(
        tmp_path,
        f"""
        [[plant]]
        name = "wrong value"
        file = "example.py"
        find = "return 1"
        replace = "return 2"
        tests = ["test_example.py::test_value"]

        [[plant]]
        name = "slow test"
        file = "test_example.py"
        find = "    assert value() == 1"
        replace = "    import time; time.sleep({SLOW_PLANT_SECONDS})\\n    assert value() == 1"
        tests = ["test_example.py::test_value"]
        """,
        "--timeout",
        str(TIMEOUT_SECONDS),
    )
    assert "control timed out" not in result.stdout, result.stdout
    assert result.returncode == 2
    assert "| slow test | test_example.py |" in result.stdout
    assert "| timeout | — | timeout |" in result.stdout
    assert module.read_bytes() == module_original
    assert test_file.read_bytes() == test_original


def test_a_missing_or_repeated_find_text_is_an_error_not_a_pass(
    tmp_path: Path,
) -> None:
    module, _original = _project(tmp_path)
    module.write_text(
        module.read_text(encoding="utf-8") + "ONE = 1\n", encoding="utf-8"
    )
    original = module.read_bytes()
    result = _run(
        tmp_path,
        """
        [[plant]]
        name = "missing"
        file = "example.py"
        find = "return 9"
        replace = "return 8"
        tests = ["test_example.py::test_value"]

        [[plant]]
        name = "repeated"
        file = "example.py"
        find = "1"
        replace = "2"
        tests = ["test_example.py::test_value"]
        """,
    )
    assert result.returncode == 2
    assert result.stdout.count("| error |\n") == 2
    assert "find text occurs 0 times" in result.stdout
    assert "find text occurs 2 times" in result.stdout
    assert module.read_bytes() == original


def test_a_red_control_stops_before_any_plant(tmp_path: Path) -> None:
    module, original = _project(tmp_path, value="return 2")
    result = _run(
        tmp_path,
        """
        [[plant]]
        name = "would alter file"
        file = "example.py"
        find = "return 2"
        replace = "return 1"
        tests = ["test_example.py::test_value"]
        """,
    )
    assert result.returncode == 2
    assert "control failed; no plants were applied" in result.stdout
    assert "test_example.py:4: assert 2 == 1" in result.stdout
    assert "| would alter file |" not in result.stdout
    assert module.read_bytes() == original


def test_a_plant_that_collects_no_tests_reports_an_error(tmp_path: Path) -> None:
    module, original = _project(tmp_path)
    result = _run(
        tmp_path,
        """
        [[plant]]
        name = "hide test"
        file = "test_example.py"
        find = "def test_value"
        replace = "def hidden_value"
        tests = ["test_example.py"]
        """,
    )
    assert result.returncode == 2
    assert "| 5 | no tests ran" in result.stdout
    assert "| error |" in result.stdout
    assert module.read_bytes() == original


def test_a_same_length_plant_reads_source_even_with_existing_bytecode(
    tmp_path: Path,
) -> None:
    module, original = _project(tmp_path)
    py_compile.compile(
        str(module),
        cfile=str(
            module.parent
            / "__pycache__"
            / f"example.{sys.implementation.cache_tag}.pyc"
        ),
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
    )
    result = _run(
        tmp_path,
        """
        [[plant]]
        name = "same length"
        file = "example.py"
        find = "return 1"
        replace = "return 2"
        tests = ["test_example.py::test_value"]
        """,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "test_example.py:4: assert 2 == 1 | red |" in result.stdout
    assert module.read_bytes() == original


def test_a_plant_file_must_stay_inside_its_checkout(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    module, _original = _project(checkout)
    sibling = tmp_path / "outside.py"
    sibling.write_text("VALUE = 1\n", encoding="utf-8")
    link = checkout / "linked.py"

    def assert_rejected(unsafe_file: str) -> None:
        before = sibling.read_bytes()
        result = _run(
            checkout,
            f"""\
            [[plant]]
            name = "escape"
            file = '{unsafe_file}'
            find = "1"
            replace = "2"
            tests = ["test_example.py::test_value"]
            """,
        )
        assert result.returncode == 2
        assert "plant file must stay inside the checkout" in result.stdout
        assert sibling.read_bytes() == before
        assert module.read_text(encoding="utf-8").endswith("return 1\n")

    assert_rejected(sibling.as_posix())
    assert_rejected("../outside.py")
    try:
        link.symlink_to(sibling)
    except OSError:
        pytest.skip("symlinks not permitted here")
    assert_rejected("linked.py")
