"""The caption windows over full-screen apps and on every Space, on a Mac: the
collection behaviour and the
activation policy as rules, the front watch's calls with stand-ins, and
the window list on a Mac itself. The windows themselves are proven on
GitHub's Mac (`tools.macos_full_screen_checks`): pytest's Qt is offscreen,
where a window has no `NSWindow`."""

import contextlib

import pytest

from polyglotic_desktop.main import os_adapters
from polyglotic_desktop.platform.macos import on_top, window_list
from polyglotic_desktop.platform.macos.on_top import (
    ABOVE,
    CAN_JOIN_ALL_APPLICATIONS,
    CAN_JOIN_ALL_SPACES,
    FULL_SCREEN_AUXILIARY,
    FULL_SCREEN_NONE,
    FULL_SCREEN_PRIMARY,
    IGNORES_CYCLE,
    LEVEL,
    MOVE_TO_ACTIVE_SPACE,
    PARTICIPATES_IN_CYCLE,
    POP_UP_MENU_LEVEL,
    QT_ON_TOP_LEVEL,
    STATIONARY,
    FrontWatch,
    Panel,
    collection_behaviour,
    lifted,
)

WANTED = (
    CAN_JOIN_ALL_SPACES
    | CAN_JOIN_ALL_APPLICATIONS
    | FULL_SCREEN_AUXILIARY
    | STATIONARY
    | IGNORES_CYCLE
)
TRANSIENT = 1 << 3  # NSWindowCollectionBehaviorTransient: not ours to touch


def test_a_caption_window_joins_every_space_and_full_screen_apps() -> None:
    assert collection_behaviour(0) == WANTED


@pytest.mark.parametrize(
    "conflicting",
    [
        MOVE_TO_ACTIVE_SPACE,
        FULL_SCREEN_PRIMARY,
        FULL_SCREEN_NONE,
        PARTICIPATES_IN_CYCLE,
    ],
)
def test_what_conflicts_is_cleared(conflicting: int) -> None:
    """macOS refuses a window that joins every Space and moves to the
    active one; a full-screen primary isn't an auxiliary."""
    assert collection_behaviour(conflicting) == WANTED


def test_what_else_qt_set_is_kept_and_setting_twice_changes_nothing() -> None:
    once = collection_behaviour(TRANSIENT | FULL_SCREEN_PRIMARY)
    assert once == WANTED | TRANSIENT
    assert collection_behaviour(once) == once


def test_the_level_is_above_full_screen_apps() -> None:
    """The screen saver's: the floating (3), status bar (25) and modal
    panel (8, Qt's always-on-top) levels stay below a full-screen app."""
    assert LEVEL == 1000


def test_a_popover_tip_sign_or_menu_goes_above_the_caption_windows() -> None:
    """Qt makes a caption window's settings popover at its window's level
    (the screen saver's), and the caption windows are ordered to the front
    at every caption: at the same level the popover went behind its window. Every
    panel showing at an always-on-top level
    that isn't a caption window, the joined window or the card goes one
    level higher; a dialog and a plain tool window stay where they are."""
    caption, card = Panel(1, 11, LEVEL), Panel(2, 12, LEVEL)
    popover = Panel(3, 13, LEVEL)  # made with its caption window as parent
    sign = Panel(4, 14, QT_ON_TOP_LEVEL)
    menu = Panel(5, 15, POP_UP_MENU_LEVEL)
    dialog, floating = Panel(6, 16, 0), Panel(7, 17, 3)
    already = Panel(8, 18, ABOVE)
    showing = [caption, card, popover, sign, menu, dialog, floating, already]
    assert lifted(showing, {11, 12}) == [3, 4, 5, 8]
    assert ABOVE > LEVEL


def test_put_on_top_orders_the_windows_then_lifts_the_rest_above(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Caption windows are at `LEVEL`, then the card and finally a popover
    are ordered at `ABOVE`. Reasserting the card after a caption click keeps
    its distinct, higher level, and the card is never rediscovered as a panel."""
    done: list[tuple[str, int, int]] = []
    numbers = {101: 11, 102: 12, 103: 13, 104: 14, 105: 15}
    showing = [
        Panel(101, 11, LEVEL),
        Panel(102, 12, LEVEL),
        Panel(103, 13, LEVEL),
        Panel(104, 14, ABOVE),  # the card is handed, so not discovered again
        Panel(105, 15, LEVEL),  # a popover
    ]
    monkeypatch.setattr(on_top, "window_of", lambda view: view + 100)
    monkeypatch.setattr(on_top, "_number", lambda window, _s: numbers[window])
    monkeypatch.setattr(on_top, "panels_showing", lambda: showing)

    def set_(window: int, level: int = LEVEL) -> bool:
        done.append(("set", window, level))
        return False

    monkeypatch.setattr(on_top, "above_everything", set_)
    monkeypatch.setattr(
        on_top.objc,
        "send",
        lambda window, selector, **_k: done.append((selector, window, 0)),
    )
    monkeypatch.setattr(on_top.objc, "pool", contextlib.nullcontext)
    mac = on_top.MacOnTop(accessory=lambda: True)
    mac.put_on_top([1, 2, 3], [4])
    assert done == [
        ("set", 101, LEVEL),
        ("orderFrontRegardless", 101, 0),
        ("set", 102, LEVEL),
        ("orderFrontRegardless", 102, 0),
        ("set", 103, LEVEL),
        ("orderFrontRegardless", 103, 0),
        ("set", 104, ABOVE),  # the card, after every caption window
        ("orderFrontRegardless", 104, 0),
        ("set", 105, ABOVE),  # the popover, after the card
        ("orderFrontRegardless", 105, 0),
    ]
    done.clear()
    done.append(("clicked", 103, 0))  # WindowServer brought a caption forward
    mac.put_on_top([], [4])  # `_card_on_top`: no next caption needed
    assert [d for d in done if d[0] == "set"] == [
        ("set", 104, ABOVE),
        ("set", 105, ABOVE),
    ]
    # Simulate Qt resetting the card level back to QT_ON_TOP_LEVEL on flag change.
    showing[3] = Panel(104, 14, QT_ON_TOP_LEVEL)
    done.clear()
    mac.put_on_top([1, 2, 3], [4])
    assert [d for d in done if d[0] == "set"] == [
        ("set", 101, LEVEL),
        ("set", 102, LEVEL),
        ("set", 103, LEVEL),
        ("set", 104, ABOVE),
        ("set", 105, ABOVE),
    ]


def test_the_watch_calls_and_a_failing_call_never_reaches_macos() -> None:
    """The watch's calls come from macOS's notification centre: an error
    raised into it would end the app."""
    calls: list[str] = []
    FrontWatch(lambda: calls.append("changed"))._heard(0)
    assert calls == ["changed"]

    def fails() -> None:
        raise RuntimeError("no")

    FrontWatch(fails)._heard(0)  # logged, not raised


def test_a_mac_keeps_its_windows_on_top_whenever_asked() -> None:
    """Qt puts a window back at its own level when its flags change, so
    the interface's `keep_on_top` always sets them on a Mac."""
    assert on_top.MacOnTop(accessory=lambda: True).game_in_front()


def test_made_the_app_becomes_an_accessory(caplog: pytest.LogCaptureFixture) -> None:
    asked: list[bool] = []

    def accessory() -> bool:
        asked.append(True)
        return True

    on_top.MacOnTop(accessory=accessory)
    assert asked == [True]
    on_top.MacOnTop(accessory=lambda: False)
    assert "kept the app in the Dock" in caplog.text


def test_the_macs_record_has_its_on_top_and_front_watch() -> None:
    mac = os_adapters("darwin")
    assert mac.on_top is on_top.MacOnTop
    assert mac.foreground_watch is on_top.FrontWatch


def test_the_front_window_is_the_front_apps_first_ordinary_one() -> None:
    listed = [
        window_list.Listed(9, LEVEL, 100, (0, 0, 10, 10)),  # a caption window
        window_list.Listed(8, 25, 200, (0, 0, 10, 10)),  # the menu bar's
        window_list.Listed(7, 0, 300, (0, 0, 10, 10)),  # another app's
        window_list.Listed(6, 0, 200, (0, 0, 10, 10)),
        window_list.Listed(5, 0, 200, (0, 0, 10, 10)),
    ]
    assert window_list.front_window(listed, 200) == 6
    assert window_list.front_window(listed, 100) == 0  # no ordinary window
    assert window_list.front_window([], 200) == 0


@pytest.mark.macos_only
def test_the_window_list_reads_numbers_levels_and_owners() -> None:
    listed = window_list.on_screen()
    assert all(isinstance(w.number, int) and isinstance(w.layer, int) for w in listed)
    assert all(w.pid >= 0 for w in listed)


def test_macos_never_resizes_a_caption_window_itself() -> None:
    qt_made = 2 | 4 | on_top.RESIZABLE  # closable, miniaturizable, resizable: 14
    assert on_top.style_mask(qt_made, panel=True) == 2 | 4 | on_top.NONACTIVATING_PANEL
    assert on_top.style_mask(qt_made, panel=False) == 2 | 4
    once = on_top.style_mask(qt_made | on_top.NONACTIVATING_PANEL, panel=True)
    assert on_top.style_mask(once, panel=True) == once  # set once, left alone after


def test_normal_collection_behaviour_restores_regular_window_participation() -> None:
    floating = on_top.collection_behaviour(on_top.MOVE_TO_ACTIVE_SPACE)
    normal = on_top.normal_collection_behaviour(floating)
    for flag in (
        on_top.CAN_JOIN_ALL_SPACES,
        on_top.CAN_JOIN_ALL_APPLICATIONS,
        on_top.FULL_SCREEN_AUXILIARY,
        on_top.STATIONARY,
        on_top.IGNORES_CYCLE,
    ):
        assert not (normal & flag)
    assert normal & on_top.PARTICIPATES_IN_CYCLE


def test_normal_window_resets_level_and_keeps_hides_on_deactivate_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state: dict[str, int | bool] = {
        "collectionBehavior": on_top.collection_behaviour(0),
        "level": on_top.LEVEL,
        "hidesOnDeactivate": True,
    }
    calls: list[tuple[str, object]] = []

    def fake_send(
        receiver: int, selector: str, *args: object, **kwargs: object
    ) -> object:
        if selector == "collectionBehavior":
            return state["collectionBehavior"]
        if selector == "setCollectionBehavior:":
            state["collectionBehavior"] = args[0]  # type: ignore[assignment]
            calls.append((selector, args[0]))
        elif selector == "level":
            return state["level"]
        elif selector == "setLevel:":
            state["level"] = args[0]  # type: ignore[assignment]
            calls.append((selector, args[0]))
        elif selector == "hidesOnDeactivate":
            return state["hidesOnDeactivate"]
        elif selector == "setHidesOnDeactivate:":
            state["hidesOnDeactivate"] = bool(args[0])
            calls.append((selector, args[0]))
        return None

    monkeypatch.setattr(on_top.objc, "send", fake_send)
    assert on_top.normal_window(42) is True
    assert state["level"] == on_top.NORMAL_LEVEL
    assert state["hidesOnDeactivate"] is False
    assert ("setLevel:", on_top.NORMAL_LEVEL) in calls
    assert ("setHidesOnDeactivate:", False) in calls
    assert on_top.normal_window(42) is False


def test_mac_set_normal_level_discards_handed_window_number(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import nullcontext

    reset: list[int] = []
    monkeypatch.setattr(on_top.objc, "pool", nullcontext)
    monkeypatch.setattr(on_top, "window_of", lambda view: view * 10)
    monkeypatch.setattr(
        on_top,
        "_number",
        lambda window, sel: window + 1 if sel == "windowNumber" else 0,
    )

    def fake_normal(window: int) -> bool:
        reset.append(window)
        return True

    monkeypatch.setattr(on_top, "normal_window", fake_normal)
    mac = on_top.MacOnTop(accessory=lambda: True)
    mac._handed.add(101)
    mac.set_normal_level([10, 0])
    assert reset == [100]
    assert 101 not in mac._handed
