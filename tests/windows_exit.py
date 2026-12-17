"""Exit Windows test runs with pytest's status after session cleanup, before Qt
teardown can crash the interpreter."""

from __future__ import annotations

import sys

import pytest

SESSION = pytest.StashKey[pytest.Session]()


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session: pytest.Session) -> None:
    """The session kept, to read its status once it's final (a `pytest.exit`
    during the session's finish still changes it)."""
    session.config.stash[SESSION] = session


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config: pytest.Config) -> None:
    session = config.stash.get(SESSION, None)
    if sys.platform != "win32" or session is None:
        return  # elsewhere, or a run that never got that far: as pytest ends it
    for stream in (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__):
        try:
            if stream is not None:
                stream.flush()
        except (OSError, ValueError):
            pass  # closed by a test: nothing of the run's own is waiting there
    from polyglotic_desktop.adapters.run_health import hard_exit

    hard_exit(int(session.exitstatus))
