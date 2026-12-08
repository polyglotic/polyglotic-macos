"""A shared cloud machine skips what it can't judge (`tests/shared_runner.py`,
polyglotic-hq 1784): run through the repo's own collection hook
(`tests/conftest.py`'s `pytest_collection_modifyitems`), in a child pytest."""

import pytest

pytest_plugins = ("pytester",)

SAMPLE = """
import pytest

@pytest.mark.timing
def test_within_a_frame():
    pass

@pytest.mark.internet
def test_reaches_a_real_host():
    pass

def test_plain():
    pass
"""

REAL_HOOK = """
from tests.conftest import pytest_collection_modifyitems  # the repo's own

def pytest_configure(config):
    config.addinivalue_line("markers", "timing: wall-clock")
    config.addinivalue_line("markers", "internet: a real host")
"""


@pytest.fixture
def child(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> pytest.Pytester:
    """A child run of `SAMPLE` through the repo's hook, with neither
    variable set (each test sets what it needs)."""
    monkeypatch.delenv("POLYGLOTIC_SHARED_RUNNER", raising=False)
    monkeypatch.delenv("CODEX_CI", raising=False)
    pytester.makeconftest(REAL_HOOK)
    pytester.makepyfile(test_sample=SAMPLE)
    return pytester


def test_a_timing_test_is_skipped_on_a_shared_runner(
    child: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("POLYGLOTIC_SHARED_RUNNER", "1")
    result = child.runpytest("-rs")
    result.assert_outcomes(passed=1, skipped=2)
    result.stdout.fnmatch_lines(
        [
            (
                "SKIPPED*wall-clock timing runs on the performance lanes;"
                " POLYGLOTIC_SHARED_RUNNER is set"
            ),
            "SKIPPED*needs the Internet; POLYGLOTIC_SHARED_RUNNER is set (offline)",
        ],
        consecutive=False,
    )


@pytest.mark.parametrize("value", [None, "0", ""])
def test_a_timing_test_runs_when_no_shared_runner_is_named(
    child: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    """Unset, or set to anything but 1: every test runs, as on the train,
    the UI lab, main's runs and the public copy."""
    if value is not None:
        monkeypatch.setenv("POLYGLOTIC_SHARED_RUNNER", value)
    result = child.runpytest()
    result.assert_outcomes(passed=3)


def test_codex_ci_still_skips_timing_and_internet(
    child: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CODEX_CI", "1")
    result = child.runpytest("-rs")
    result.assert_outcomes(passed=1, skipped=2)
    result.stdout.fnmatch_lines(
        [
            "SKIPPED*wall-clock timing runs on the performance lanes; CODEX_CI is set",
            "SKIPPED*needs the Internet; CODEX_CI is set (offline)",
        ],
        consecutive=False,
    )
