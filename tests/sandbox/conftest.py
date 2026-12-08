"""The sandbox's journeys run the new interface offscreen, with its tests'
fixtures: one application, a neutral cursor and each test's windows
closed after it (`tests/ui_next/conftest.py`)."""

from tests.ui_next.conftest import (  # noqa: F401 - fixtures, found by name
    close_the_files_windows,
    close_the_tests_windows,
    neutral_cursor_position,
    park_cursor,
    qapp,
    retained_module_windows,
)
