"""Three listening helpers nothing called stay deleted (polyglotic-hq 2181):
"Looks wrong?"'s `same_line` and `flag_outcome` left with its interface
(decision 0131), and a hidden window's timer runs on `tick`, never
`next_due`. Plain Python, no Qt."""

from polyglotic_desktop.core.listening import recheck
from polyglotic_desktop.core.listening.hidden import HiddenWindows


def test_dead_listening_helpers_stay_deleted() -> None:
    for name in ("flag_outcome", "same_line", "_joined"):
        assert not hasattr(recheck, name), f"recheck.{name} is back"
    assert not hasattr(HiddenWindows, "next_due"), "HiddenWindows.next_due is back"
