"""Keep the stalled scan's hard deadline away from parallel Linux batches."""

import pytest
from tests.shared_runner import shared_runner


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    # Only tools.linux_ci passes --ci-batch. Put this case in its serial
    # lane before -m selection and the timing-file handoff. It remains a
    # functional deadline everywhere else, including on shared hosts.
    if not config.getoption("ci_batch", default=None) or shared_runner():
        return
    for item in items:
        if item.nodeid == (
            "tests/shell/test_shell_net.py::"
            "test_tray_quit_with_a_stalled_scan_drains_capture_before_the_deadline"
        ):
            item.add_marker("timing")
