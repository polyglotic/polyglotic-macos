"""The sandbox's journeys run the new interface offscreen, with its tests'
fixtures: one application, a neutral cursor and each test's windows
closed after it (`tests/ui_next/conftest.py`)."""

from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from tests.shell import conftest as _shell_fixtures
from tests.ui_next.conftest import (  # noqa: F401 - fixtures, found by name
    close_the_files_windows,
    close_the_tests_windows,
    neutral_cursor_position,
    park_cursor,
    qapp,
    retained_module_windows,
)

shell_templates = _shell_fixtures.shell_templates
shell_environment = _shell_fixtures.shell_environment
share_shell_templates = _shell_fixtures.share_shell_templates


@pytest.fixture(scope="session")
def language_dictionaries(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from tests.sandbox.test_language_rules_journey import dictionaries

    return dictionaries(tmp_path_factory.mktemp("language-dictionaries"))


@pytest.fixture(scope="session")
def _linux_startup(
    tmp_path_factory: pytest.TempPathFactory, shell_environment: dict[str, str]
) -> dict[str, Any]:
    from tests.shell.test_shell_net import record_in_subprocess

    # Apply the template environment inside this session fixture because pytest
    # runs it before module-scoped autouse fixtures like share_shell_templates.
    with pytest.MonkeyPatch.context() as patch:
        for name, value in shell_environment.items():
            patch.setenv(name, value)
        return record_in_subprocess(
            "linux_start_to_quit", tmp_path_factory.mktemp("linux-startup")
        )


@pytest.fixture
def linux_startup(_linux_startup: dict[str, Any]) -> dict[str, Any]:
    # These journeys only inspect the same completed startup, never its profile.
    return deepcopy(_linux_startup)
