"""A test that turns faulthandler off leaves it on for the tests after it
(`tests/faulthandler_kept.py`)."""

import faulthandler
from pathlib import Path

import pytest
from tests import faulthandler_kept

pytest_plugins = ("pytester",)


def test_faulthandler_is_on_again_after_a_test_turns_it_off(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        test_sample="""
        import faulthandler
        import io
        import tempfile

        def test_a_crash_trace_started_and_stopped():
            with tempfile.TemporaryFile("w+") as trace:
                faulthandler.enable(trace, all_threads=True)
                faulthandler.disable()  # as CrashTrace.stop does

        def test_the_next_test_still_has_a_trace():
            assert faulthandler.is_enabled()
        """
    )
    result = pytester.runpytest("-p", "tests.faulthandler_kept")
    result.assert_outcomes(passed=2)


def test_a_session_keeps_its_native_crash_trace_in_build(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        test_sample="""
        import faulthandler
        from tests import faulthandler_kept

        def test_the_trace_is_kept_open():
            assert faulthandler.is_enabled()
            assert faulthandler_kept.TRACE is not None
            faulthandler.dump_traceback(file=faulthandler_kept.TRACE)
        """
    )
    outer = faulthandler_kept.TRACE
    assert outer is not None
    result = pytester.runpytest("-p", "tests.faulthandler_kept")
    result.assert_outcomes(passed=1)
    # Later watchdogs need the outer session's descriptor even after pytester exits.
    assert faulthandler_kept.TRACE is outer
    assert not outer.closed
    assert faulthandler.is_enabled()
    assert "test_the_trace_is_kept_open" in pytester.path.joinpath(
        "build/faulthandler.log"
    ).read_text(encoding="utf-8")


def test_a_crash_after_a_test_re_pointed_faulthandler_is_in_the_sessions_trace(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app's crash trace leaves faulthandler on, pointed at its own file;
    the next test's native crash must still land in build/faulthandler.log."""
    pytester.makepyfile(
        test_sample="""
        import faulthandler

        KEPT = []

        def test_one_re_points_faulthandler(tmp_path):
            other = (tmp_path / "crash.log").open("w", encoding="utf-8")
            KEPT.append(other)
            faulthandler.enable(other, all_threads=True)  # as CrashTrace.start

        def test_two_crashes_natively():
            faulthandler._sigsegv()
        """
    )
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", str(root))  # `tests` for the child pytest
    result = pytester.runpytest_subprocess("-p", "tests.faulthandler_kept")
    assert result.ret != 0
    trace = pytester.path.joinpath("build/faulthandler.log").read_text(
        encoding="utf-8", errors="replace"
    )
    assert "test_two_crashes_natively" in trace
