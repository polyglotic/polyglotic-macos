"""The opt-in pytest plugin measures manual budgets without judging them."""

from pathlib import Path

import pytest
from tools.pytest_budgets_not_judged import BUDGETS_NOT_JUDGED

pytest_plugins = ("pytester",)

ROOT = Path(__file__).resolve().parents[2]
CORRECTION = "{}::{}".format(
    ROOT / "tests/ui_next/test_moved_characters.py",
    "test_a_one_word_correction_within_0_05_ms",
)
STUDY = "{}::{}".format(
    ROOT / "tests/ui_next/test_study_page.py",
    "test_live_caption_frames_in_study_fit_16_ms",
)
PACE = "{}::{}".format(
    ROOT / "tests/test_pace.py", "test_add_stays_within_the_point_zero_five_ms_budget"
)


def test_plugin_runs_actions_without_enforcing_manual_budgets(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use controlled clocks to force the actions over budget."""
    monkeypatch.delenv(BUDGETS_NOT_JUDGED, raising=False)
    monkeypatch.delenv("CODEX_CI", raising=False)
    monkeypatch.delenv("POLYGLOTIC_SHARED_RUNNER", raising=False)
    pytester.makepyfile(
        slow_clocks="""
        import pytest

        @pytest.hookimpl(tryfirst=True)
        def pytest_runtest_call(item):
            if item.nodeid.endswith(
                "test_a_one_word_correction_within_0_05_ms"
            ):
                ticks = iter(index * 0.000051 for index in range(101))
                item.module.perf_counter = lambda: next(ticks)
            elif item.nodeid.endswith("test_live_caption_frames_in_study_fit_16_ms"):
                ticks = iter(range(2 * item.module.FRAME_COUNT))
                item.module.perf_counter = lambda: next(ticks)
            elif item.nodeid.endswith("test_add_stays_within_the_point_zero_five_ms_budget"):
                ticks = iter((0.0, 1.0))  # 0.1 ms per add
                item.module.perf_counter = lambda: next(ticks)
        """
    )

    functional = pytester.runpytest_subprocess(
        "-q",
        "-p",
        "slow_clocks",
        "-p",
        "tools.pytest_budgets_not_judged",
        CORRECTION,
        PACE,
        STUDY,
    )
    functional.assert_outcomes(passed=3)

    judged = pytester.runpytest_subprocess(
        "-q", "-p", "slow_clocks", CORRECTION, PACE, STUDY
    )
    judged.assert_outcomes(failed=3)
    judged.stdout.fnmatch_lines(
        [
            "*assert statistics.median(times) < 0.05*",
            "*assert elapsed_ms < 0.05*",
            "*assert p95 <= FRAME_MS*",
        ]
    )


def test_plugin_scopes_the_switch_to_timing_cases(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(BUDGETS_NOT_JUDGED, raising=False)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    pytester.makepyfile("""
        import os
        import pytest

        @pytest.mark.timing
        def test_timing():
            assert os.environ.get("POLYGLOTIC_BUDGETS_NOT_JUDGED") == "1"

        def test_ordinary():
            assert "POLYGLOTIC_BUDGETS_NOT_JUDGED" not in os.environ
    """)
    result = pytester.runpytest_subprocess(
        "-o", "markers=timing", "-p", "tools.pytest_budgets_not_judged"
    )
    result.assert_outcomes(passed=2)
