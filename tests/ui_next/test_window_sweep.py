"""Run the shared window lifetime probe with this test root's autouse sweep."""

from collections.abc import Callable

from tests.window_sweep_probe import window_sweep_probe

__all__ = ["window_sweep_probe"]


def test_the_sweep_only_closes_windows_the_test_created(
    window_sweep_probe: Callable[[], None],
) -> None:
    window_sweep_probe()
