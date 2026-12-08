"""The release Linux route measures the correction without judging it."""

from pathlib import Path

import pytest
from tools.pytest_budgets_not_judged import BUDGETS_NOT_JUDGED

pytest_plugins = ("pytester",)

ROOT = Path(__file__).resolve().parents[2]
CORRECTION = "{}::{}".format(
    ROOT / "tests/ui_next/test_moved_characters.py",
    "test_a_one_word_correction_within_0_05_ms",
)


def test_release_functional_mode_runs_correction_without_enforcing_its_budget(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Release mode runs a deterministically over-budget correction."""
    monkeypatch.delenv(BUDGETS_NOT_JUDGED, raising=False)
    monkeypatch.delenv("CODEX_CI", raising=False)
    monkeypatch.delenv("POLYGLOTIC_SHARED_RUNNER", raising=False)
    pytester.makepyfile(
        correction_clock="""
        import pytest

        @pytest.hookimpl(tryfirst=True)
        def pytest_runtest_call(item):
            if item.nodeid.endswith(
                "test_a_one_word_correction_within_0_05_ms"
            ):
                ticks = iter(index * 0.000051 for index in range(101))
                item.module.perf_counter = lambda: next(ticks)
        """
    )

    functional = pytester.runpytest_subprocess(
        "-q",
        "-p",
        "correction_clock",
        "-p",
        "tools.pytest_budgets_not_judged",
        CORRECTION,
    )
    functional.assert_outcomes(passed=1)

    judged = pytester.runpytest_subprocess("-q", "-p", "correction_clock", CORRECTION)
    judged.assert_outcomes(failed=1)
    judged.stdout.fnmatch_lines(["*assert statistics.median(times) < 0.05*"])
