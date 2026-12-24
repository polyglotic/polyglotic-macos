"""Settings > Hotkeys, the app's hotkeys taken again as they change, and Back to live
from anywhere (decision 0273). Nothing here presses a key on the PC: the key boxes get
Qt's events, and the OS's hotkeys are a fake made with what the app would register."""

import json
import re
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import ClassVar

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QAction, QGuiApplication, QKeyEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTextEdit,
    QWidget,
)
from tests.ui.fakes import Built, FakeAppList, MemorySettingsStore
from tests.ui_next.test_caption_window import window_of
from tests.ui_next.test_lock_says_how_to_unlock import wired  # noqa: F401 - fixture
from tests.ui_next.test_show_in_transcript_rows import hover
from tests.ui_next.test_transcript_window import DISCORD, made_up
from tools.recorded_captions import APP

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
)
from polyglotic_desktop.core.listening.dictation_keys import DictationKey
from polyglotic_desktop.core.listening.hotkeys import (
    DICTATE,
    LIVE_SPACE,
    Hotkey,
    HotkeyScope,
)
from polyglotic_desktop.core.listening.hotkeys import keys as hotkey_keys
from polyglotic_desktop.core.listening.hotkeys import scopes as hotkey_scopes
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main import (
    AppHotkeys,
    LocalHotkeys,
    shortcut_text,
)
from polyglotic_desktop.main.hotkeys import LocalDictationKey, type_in_app
from polyglotic_desktop.os_words import pc_mac_or_linux, pc_or_mac
from polyglotic_desktop.ui.app import DesktopApp, key_sequence
from polyglotic_desktop.ui_next.caption_window import LivePill, live_tip, pill_style
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.hotkeys_card import HotkeysCard
from polyglotic_desktop.ui_next.joined_window import JoinedWindow
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, JoinedChoices
from polyglotic_desktop.ui_next.views.panels import (
    LookView,
)
from polyglotic_desktop.ui_next.views.scroll import Anchor
from polyglotic_desktop.ui_next.views.transcript import TranscriptChoices

LINUX = sys.platform.startswith("linux")
OWN = pc_mac_or_linux("ctrl+alt", "ctrl+win", "ctrl+alt+shift")
"""The app's own hotkeys' modifiers as kept: Shift too on Linux."""
SHOWN = pc_mac_or_linux("Ctrl + Alt + ", "⌃⌘", "Ctrl + Alt + Shift + ")
"""And as Settings writes them."""
TIP = pc_mac_or_linux("Ctrl+Alt+", "⌃⌘", "Ctrl+Alt+Shift+")
"""And as a tip writes them."""
HELD_ALONE = (
    "Hold Ctrl, Alt, Shift or Super with a key, or choose an F key."
    if LINUX
    else "Hold ⌘, ⌥, ⇧ or ⌃ with a key, or choose an F key."
    if sys.platform == "darwin"
    else "Hold Ctrl, Alt, Shift or Win with a key, or choose an F key."
)
"""Refusal for a modifier pressed alone: Super on Linux, symbols on Mac."""


def press(box: object, key: Qt.Key, vk: int, modifiers: Qt.KeyboardModifier) -> None:
    """A key down and up in a box that listens, as Windows hands Qt one."""
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        event = QKeyEvent(kind, key, modifiers, 0, vk, 0)
        QApplication.sendEvent(box, event)  # type: ignore[arg-type]


CTRL_ALT = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier


@pytest.fixture
def card(qapp: QApplication) -> Iterator[HotkeysCard]:
    made = HotkeysCard()
    yield made
    shiboken6.delete(made)


def test_scope_controls_are_deferred_until_hotkeys_are_shown(
    qapp: QApplication,
) -> None:
    """Hidden scope button groups do not tax Settings' first show."""
    made = HotkeysCard()
    assert all(line._scope is None for line in made.lines.values())

    made.show()
    qapp.processEvents()

    assert all(line._scope is not None for line in made.lines.values())
    shiboken6.delete(made)


def test_first_show_uses_the_saved_scope_visibility_and_choice(
    qapp: QApplication,
) -> None:
    """A prompt in a key box cannot override the model's scope visibility."""
    made = HotkeysCard()
    no_key = made.lines["copy"]
    with_key = made.lines["live"]
    made.show_keys(
        {"copy": "", "live": "space"},
        (),
        scopes={"live": HotkeyScope.APP.value},
    )
    no_key.box.setText("Choose a key")

    made.show()
    qapp.processEvents()

    assert not no_key.scope.isVisible()
    assert with_key.scope.isVisible()
    assert with_key.scope.buttons[0].isChecked()
    shiboken6.delete(made)


def test_each_hotkey_is_listed_with_its_key_and_a_way_to_clear_it(
    card: HotkeysCard,
) -> None:
    assert list(card.lines) == [h.value for h in Hotkey]
    assert card.lines["live"].box.text() == "Space"
    assert card.lines["lock"].box.text() == SHOWN + "L"
    assert card.lines["copy"].box.text() == "No key"
    assert not card.lines["copy"].clear.isEnabled()
    assert card.lines["live"].clear.isEnabled()
    assert not card.reset.isEnabled()  # every key its own
    card.show_keys({"copy": "ctrl+alt+c"}, ())
    assert card.lines["copy"].box.text() == pc_or_mac("Ctrl + Alt + C", "⌥⌘C")
    assert card.reset.isEnabled()


def test_a_key_pressed_is_asked_for_and_clear_and_reset_too(card: HotkeysCard) -> None:
    wanted: list[tuple[str, str]] = []
    resets: list[bool] = []
    card.hotkey_wanted.connect(lambda name, key: wanted.append((name, key)))
    card.reset_wanted.connect(lambda: resets.append(True))
    box = card.lines["copy"].box
    box.click()
    assert box.listening
    press(box, Qt.Key.Key_C, 0x43, Qt.KeyboardModifier.NoModifier)
    assert wanted == [("copy", "c")]  # bare letter is valid
    card._pressed("copy", "ctrl+shift+c")
    card.lines["live"].clear.click()
    card.show_keys({"copy": "ctrl+shift+c"}, ())
    card.reset.click()
    assert wanted == [("copy", "c"), ("copy", "ctrl+shift+c"), ("live", "")]
    assert resets == [True]


def test_a_key_that_can_t_be_one_says_why_on_its_own_line(card: HotkeysCard) -> None:
    wanted: list[tuple[str, str]] = []
    card.hotkey_wanted.connect(lambda name, key: wanted.append((name, key)))
    note = card.lines["bigger"].note
    card._pressed("bigger", "right_ctrl")
    assert note.text() == HELD_ALONE
    card._pressed("bigger", f"{OWN}+l")  # Lock's
    assert note.text() == (
        "Lock all caption windows has that key: clear it there, or choose another."
    )
    card.show_keys({}, (), dictation="insert")
    card._pressed("bigger", "insert")  # dictation's
    assert note.text() == "Dictate has that key: clear it there, or choose another."
    assert wanted == []
    # letters, digits, punctuation, Space, arrows, media keys and combos are accepted
    for accepted in (
        "a",
        "7",
        "comma",
        "enter",
        "left",
        "media_play",
        "ctrl+c",
        "alt+b",
        "ctrl+shift+up",
    ):
        card._pressed("bigger", accepted)
    assert wanted == [
        ("bigger", k)
        for k in (
            "a",
            "7",
            "comma",
            "enter",
            "left",
            "media_play",
            "ctrl+c",
            "alt+b",
            "ctrl+shift+up",
        )
    ]
    assert not note.isVisibleTo(card)


def test_a_key_another_program_has_and_one_two_share_are_said(
    card: HotkeysCard,
) -> None:
    card.show_keys(
        {"live": f"{OWN}+p"},
        {"pause"},
        alternatives={"pause": ("ctrl+alt+shift+p", "f9")},
    )
    assert "Another program uses" in card.lines["pause"].note.text()
    assert "won't work here" in card.lines["pause"].note.text()
    assert card.lines["pause"].alt_buttons[0].isVisibleTo(card)
    assert card.lines["pause"].alt_buttons[1].isVisibleTo(card)
    chosen: list[tuple[str, str]] = []
    card.hotkey_wanted.connect(lambda n, k: chosen.append((n, k)))
    card.lines["pause"].alt_buttons[1].click()
    assert chosen == [("pause", "f9")]
    assert card.lines["live"].note.text() == (
        "Pause captions has this key too, and only it works."
    )
    assert card.lines["lock"].note.text() == ""


def test_everywhere_typing_key_warns_and_shared_hook_says_shared_with_alternatives(
    card: HotkeysCard,
) -> None:
    """Everywhere on a typing key shows a plain warning; a Windows low-level hook
    fallback says it shares the keys with another program and offers two free
    alternatives."""
    scope_changes: list[tuple[str, str]] = []
    card.hotkey_scope_wanted.connect(lambda n, s: scope_changes.append((n, s)))
    card.show_keys({"copy": "a"}, ())
    assert card.scopes["copy"] is HotkeyScope.APP
    assert card.lines["copy"].note.text() == ""
    card.lines["copy"].scope.buttons[1].click()
    assert scope_changes == [("copy", "everywhere")]
    card.show_keys(
        {"copy": "a"},
        (),
        scopes={"copy": "everywhere"},
        shared={"lock"},
        alternatives={"lock": ("ctrl+alt+shift+l", "f10")},
    )
    assert "types" in card.lines["copy"].note.text().lower()
    assert "still goes through" in card.lines["copy"].note.text()
    assert "shares it" in card.lines["lock"].note.text()
    assert card.lines["lock"].alt_buttons[0].text().startswith("Use ")
    assert card.lines["lock"].alt_buttons[1].text().startswith("Use ")


def test_unavailable_hotkeys_never_say_another_program_and_explain_cli(
    qapp: QApplication, card: HotkeysCard
) -> None:
    """GNOME Wayland lacks global hotkeys. A missing shortcut there implies no
    conflict with another app."""
    from polyglotic_desktop.platform.linux.hotkeys import NoHotkeys

    held = AppHotkeys(NoHotkeys, lambda _name: None)
    assert held.follow(hotkey_keys({}))
    assert not held.available
    assert set(held.not_working(["lock", "pause", "hide"])) == {"lock", "pause", "hide"}
    assert held.not_working(["live"]) == []  # APP-scoped Space still works

    card.show_keys({}, held.taken, unavailable=not held.available)
    assert card.subtitle is not None
    assert "doesn't allow global hotkeys" in card.subtitle.text()
    assert "polyglotic --lock" in card.subtitle.text()
    for name, line in card.lines.items():
        assert "Another program" not in line.note.text()
        assert line.box.isEnabled()
        if card.keys[name] is not None:
            assert not line.scope.buttons[1].isEnabled()  # Everywhere disabled
            assert line.scope.buttons[0].isEnabled()  # In Polyglotic's windows works
    assert not card.reset.isEnabled()

    # Custom AppImage command is reflected when set
    card.set_command("/home/learner/Applications/Polyglotic.AppImage")
    assert (
        "/home/learner/Applications/Polyglotic.AppImage --lock" in card.subtitle.text()
    )

    # Through SettingsPage too
    page = settings_page()
    try:
        page.show_command("polyglotic")
        page.show_hotkeys({}, held.taken, unavailable=True)
        assert page.hotkeys_card.subtitle is not None
        assert "polyglotic --lock" in page.hotkeys_card.subtitle.text()
        assert page.hotkeys_card.lines["live"].box.isEnabled()
    finally:
        shiboken6.delete(page)


def settings_page() -> SettingsPage:
    return SettingsPage(look=LookView(CaptionLook()))


def test_keyboard_shortcuts_holds_dictation_and_every_key(qapp: QApplication) -> None:
    """Keyboard shortcuts contains dictation, hotkeys, held keys and window keys."""
    page = settings_page()
    try:
        page.show_section("hotkeys")
        page.show()
        QApplication.processEvents()
        row = page.rows["keyboard_shortcuts"]
        layout = row.column
        shown = [
            item.widget() for i in range(layout.count()) if (item := layout.itemAt(i))
        ]
        cards = [
            w for w in shown if w is not None and w not in (row.title, row.subtitle)
        ]
        assert cards[0] is page.dictation_card
        assert [c.objectName() for c in cards[1:]] == [
            "settings.hotkeys_card",
            "settings.hold_keys",
        ]
        assert not page.rows["app_language"].findChildren(HotkeysCard)
        wanted: list[tuple[str, str]] = []
        page.hotkey_wanted.connect(lambda name, key: wanted.append((name, key)))
        page.show_hotkeys({"live": "f9"}, set())
        assert page.hotkeys_card.lines["live"].box.text() == "F9"
        page.hotkeys_card.lines["live"].clear.click()
        assert wanted == [("live", "")]
        # dictation's key named there, while it's on
        page.show_dictation(True, "insert")
        assert page.hold_keys.dictation.text() == "Dictate: hold Insert and speak."
        assert page.hotkeys_card.keys[DICTATE] == DictationKey.parse("insert")
        page.offer_dictation(False)
        assert page.hotkeys_card.keys[DICTATE] is None
        assert page.hotkeys_card.lines["live"].box.text() == "F9"
        page.offer_dictation(True)
        assert page.hotkeys_card.keys[DICTATE] == DictationKey.parse("insert")
        # and dictation can't take a hotkey's key - the one it has now
        page.show_hotkeys({"live": "f9"}, set())
        page._dictation_key_pressed("f9")
        assert page.dictation_key_note.text() == (
            "That's one of Polyglotic's own hotkeys: choose another."
        )
        change = page.hold_keys.findChild(QPushButton, "hotkeys.dictate.change")
        assert change is not None
        change.click()  # dictation's card, in view (the same row)
        assert page.hotkeys_card.isVisible() and page.dictation_card.isVisible()
    finally:
        shiboken6.delete(page)


class FakeHotkeys:
    """The OS's hotkeys: `taken` combinations are another app's; `hooked`
    simulates Windows' WH_KEYBOARD_LL fallback sharing a refused key."""

    made: ClassVar[list["FakeHotkeys"]] = []

    def __init__(
        self,
        bindings: Mapping[str, Callable[[], None]],
        taken: tuple[str, ...] = (),
        *,
        hooked: tuple[str, ...] = (),
        passthrough: frozenset[str] = frozenset(),
    ) -> None:
        self.bindings = dict(bindings)
        self.passthrough = frozenset(passthrough)
        self.taken = [k for k in bindings if k in taken]
        self.hooked = [k for k in self.taken if k in hooked]
        self.started = self.stopped = False
        FakeHotkeys.made.append(self)

    def start(self) -> list[str]:
        self.started = True
        return self.taken

    def stop(self) -> None:
        self.stopped = True


def test_the_app_takes_its_hotkeys_again_when_one_changes() -> None:
    FakeHotkeys.made.clear()
    pressed: list[str] = []
    held = AppHotkeys(
        lambda b, passthrough=frozenset(): FakeHotkeys(
            b, ("ctrl+alt+p", "ctrl+alt+shift+p"), passthrough=passthrough
        ),
        pressed.append,
    )
    dictation = {DICTATE: DictationKey.parse("right_ctrl")}
    assert held.follow(hotkey_keys({}), dictation)
    # FakeHotkeys.made[0] is the active registration; made[1] was the free-alt probe
    first = FakeHotkeys.made[0]
    probe = FakeHotkeys.made[1]
    assert probe.stopped
    assert set(first.bindings) == {
        "ctrl+alt+l",
        "ctrl+alt+p",
        "ctrl+alt+h",
        "ctrl+alt+r",
    }
    assert held.taken == {"pause"}
    assert held.shared == set()
    # Two tested free alternatives, skipping the also-taken ctrl+alt+shift+p
    assert len(held.alternatives["pause"]) == 2
    assert "ctrl+alt+shift+p" not in held.alternatives["pause"]
    assert held.not_working(["lock", "pause", "copy"]) == ["pause", "copy"]
    assert held.local_bound[LIVE_SPACE] == "live"
    assert held.not_working(["live"]) == []
    assert not held.follow(hotkey_keys({}), dictation)  # nothing changed
    before = len(FakeHotkeys.made)
    assert held.follow(hotkey_keys({"live": "f9", "copy": "ctrl+alt+c"}), dictation)
    assert first.stopped
    second = FakeHotkeys.made[before]
    assert {"f9", "ctrl+alt+c"} <= set(second.bindings)
    assert LIVE_SPACE not in held.local_bound
    second.bindings["f9"]()
    assert pressed == ["live"]
    # dictation's key made a hotkey's (a file edited by hand): dictation keeps it
    insert = {DICTATE: DictationKey.parse("insert")}
    before = len(FakeHotkeys.made)
    held.follow(hotkey_keys({"copy": "insert"}), insert)
    assert "insert" not in FakeHotkeys.made[before].bindings
    # while Settings listens for a key, the app's let go - and back after
    held.box_listening = True
    assert held.follow(hotkey_keys({}), dictation)
    assert held.bound == {} and held.local_bound == {}
    held.box_listening = False
    before = len(FakeHotkeys.made)
    assert held.follow(hotkey_keys({}), dictation)
    active = FakeHotkeys.made[before]
    assert not active.stopped
    held.stop()
    assert active.stopped


def test_app_scoped_typing_key_stays_local_and_everywhere_uses_passthrough() -> None:
    """A typing key defaults to APP scope (never handed to global OS hotkeys, so it
    does nothing in other apps); switching its scope to Everywhere passes
    `passthrough` to the OS adapter."""
    FakeHotkeys.made.clear()
    held = AppHotkeys(
        lambda b, passthrough=frozenset(): FakeHotkeys(b, passthrough=passthrough),
        lambda _name: None,
    )
    chosen = hotkey_keys({"copy": "a"})
    held.follow(chosen, scopes=hotkey_scopes(chosen, {}))
    assert "a" not in FakeHotkeys.made[-1].bindings
    assert DictationKey.parse("a") in held.local_bound

    held.follow(chosen, scopes=hotkey_scopes(chosen, {"copy": "everywhere"}))
    assert "a" in FakeHotkeys.made[-1].bindings
    assert "a" in FakeHotkeys.made[-1].passthrough
    assert DictationKey.parse("a") not in held.local_bound


def test_shared_hook_keeps_hotkey_working_and_still_offers_two_alternatives() -> None:
    """When the Windows low-level hook takes over a refused chord, it is in `shared`
    (not `taken`), stays working, and still probes 2 free alts."""
    FakeHotkeys.made.clear()
    held = AppHotkeys(
        lambda b, passthrough=frozenset(): FakeHotkeys(
            b, ("ctrl+alt+p",), hooked=("ctrl+alt+p",), passthrough=passthrough
        ),
        lambda _name: None,
    )
    held.follow(hotkey_keys({}))
    assert held.shared == {"pause"}
    assert held.taken == set()
    assert held.not_working(["pause"]) == []
    assert len(held.alternatives["pause"]) == 2


def test_tray_reports_hotkey_conflicts_without_silent_failure(
    qapp: QApplication,
) -> None:
    """OS hotkey conflicts show in the tray menu, tooltip, and tray notification, and
    clicking the tray item opens Settings > Hotkeys."""

    class FakeTray:
        def __init__(self) -> None:
            self.messages: list[tuple[str, str, int]] = []
            self.tip = ""

        def icon(self) -> object:
            return None

        def setToolTip(self, tip: str) -> None:
            self.tip = tip

        def showMessage(self, title: str, body: str, _icon: object, ms: int) -> None:
            self.messages.append((title, body, ms))

        def hide(self) -> None:
            pass

    desktop = DesktopApp(MemorySettingsStore({}), None, FakeAppList())
    fake_tray = FakeTray()
    desktop.tray = fake_tray  # type: ignore[assignment]
    opened: list[bool] = []
    desktop.hotkeys_settings_wanted.connect(lambda: opened.append(True))
    try:
        desktop.show_hotkey_conflicts(
            {"pause": ("Pause captions", "Ctrl + Alt + P", False)}
        )
        assert desktop.hotkey_conflict.isVisible()
        assert "Ctrl + Alt + P" in desktop.hotkey_conflict.text()
        assert "Ctrl + Alt + P" in fake_tray.tip
        assert len(fake_tray.messages) == 1
        assert "Pause captions" in fake_tray.messages[0][1]
        assert "Ctrl + Alt + P" in fake_tray.messages[0][1]
        # Identical state does not spam another notification.
        desktop.show_hotkey_conflicts(
            {"pause": ("Pause captions", "Ctrl + Alt + P", False)}
        )
        assert len(fake_tray.messages) == 1
        # Clicking the tray item requests Settings > Hotkeys.
        desktop.hotkey_conflict.trigger()
        assert opened == [True]
        # Clearing conflicts hides the tray item.
        desktop.show_hotkey_conflicts({})
        assert not desktop.hotkey_conflict.isVisible()
    finally:
        desktop.close()


def test_local_hotkeys_fire_for_any_app_scoped_key_and_leave_edits_alone(
    qapp: QApplication,
) -> None:
    window = window_of(qapp, captions=25)
    fired: list[str] = []
    local = LocalHotkeys(qapp, fired.append)
    key_a = DictationKey.parse("a")
    key_f9 = DictationKey.parse("f9")
    assert key_a is not None and key_f9 is not None
    local.set_bindings({key_a: "copy", key_f9: "pause"})
    try:
        QTest.keyClick(window, Qt.Key.Key_A)
        QTest.keyClick(window, Qt.Key.Key_F9)
        assert fired == ["copy", "pause"]

        line = QLineEdit(window)
        line.show()
        line.setFocus()
        QTest.keyClick(line, Qt.Key.Key_A)
        assert line.text() == "a"
        assert fired == ["copy", "pause"]  # typing key left alone in QLineEdit
        QTest.keyClick(line, Qt.Key.Key_F9)
        assert fired == ["copy", "pause", "pause"]  # non-typing key still fires

        for read_only in (QLineEdit(window), QPlainTextEdit(window), QTextEdit(window)):
            read_only.setReadOnly(True)
            read_only.show()
            read_only.setFocus()
            QTest.keyClick(read_only, Qt.Key.Key_A)
        assert fired == ["copy", "pause", "pause", "copy", "copy", "copy"]
    finally:
        qapp.removeEventFilter(local)
        local.deleteLater()
        window.close()


def test_local_dictation_key_holds_releases_and_cancels_in_app(
    qapp: QApplication,
) -> None:
    window = window_of(qapp, captions=25)
    outside = QLineEdit()
    inside = QLineEdit(window)
    inside.show()
    inside.setFocus()
    key = DictationKey.parse("a")
    assert key is not None
    events: list[str] = []
    local = LocalDictationKey(
        qapp,
        key,
        lambda: events.append("down"),
        lambda: events.append("up"),
        lambda: events.append("cancel"),
    )
    assert local.start()
    try:
        QTest.keyClick(outside, Qt.Key.Key_A)
        assert outside.text() == "a"
        assert events == []

        QTest.keyPress(inside, Qt.Key.Key_A)
        assert events == ["down"]
        repeat = QKeyEvent(
            QEvent.Type.KeyRelease,
            Qt.Key.Key_A,
            Qt.KeyboardModifier.NoModifier,
            "a",
            True,
        )
        QApplication.sendEvent(inside, repeat)
        assert events == ["down"]
        QTest.keyRelease(inside, Qt.Key.Key_A)
        assert events == ["down", "up"]
        assert inside.text() == ""
        assert type_in_app("a cat")
        assert inside.text() == "a cat"
        assert events == ["down", "up"]

        QTest.keyPress(inside, Qt.Key.Key_A)
        QApplication.sendEvent(window, QEvent(QEvent.Type.WindowDeactivate))
        assert events == ["down", "up", "down", "cancel", "up"]
        QTest.keyRelease(outside, Qt.Key.Key_A)
        assert events == ["down", "up", "down", "cancel", "up"]
    finally:
        local.stop()
        outside.close()
        window.close()


def test_a_hotkey_s_key_is_shown_on_its_command_as_the_os_writes_it(
    qapp: QApplication,
) -> None:
    desktop = DesktopApp(MemorySettingsStore({}), None, FakeAppList())
    try:
        desktop.set_hotkeys(hotkey_keys({"live": "shift+f9", "lock": ""}))
        assert desktop.go_live.shortcut().toString() == "Shift+F9"
        assert desktop.lock_windows.shortcut().isEmpty()
        assert key_sequence(DictationKey.parse("ctrl+win+page_up")).toString() == (
            "Meta+Ctrl+PgUp"
        )
        assert key_sequence(DictationKey.parse("right_ctrl")).isEmpty()
    finally:
        desktop.close()


def test_back_to_live_from_anywhere_and_its_tip_names_the_key(
    qapp: QApplication,
    wired: tuple[DesktopApp, CaptionWindows],  # noqa: F811
) -> None:
    """The hotkey does what each window's Back to live does, in every
    window; the pill's tip names it as it is now."""
    desktop, windows = wired
    (window,) = windows.windows.values()
    assert window.pill.toolTip() == live_tip("Space")
    desktop.set_hotkeys(hotkey_keys({"live": "f9"}))
    assert window.pill.toolTip() == "Back to the newest captions (F9)"
    for number in range(15):
        desktop.feed.apply(
            CaptionUpdate(
                CaptionId(f"live-key-{number}"),
                APP,
                CaptionKind.FINISHED,
                (Clause(f"Caption {number}"),),
            )
        )
    window.canvas.scroll_by(400)
    window._refresh()
    assert window.pill.text() == "Back to live"
    assert window.pill.keycap.text() == "F9" and window.pill.keycap.isVisible()
    desktop.set_hotkeys(hotkey_keys({"live": ""}))
    assert window.pill.toolTip() == "Back to the newest captions"
    assert window.pill.text() == "Back to live"
    assert window.pill.keycap.isHidden()
    window.view.scroll.anchor = Anchor(1, 0.0)  # still scrolled back, reading
    assert not window.view.scroll.following
    desktop.go_live.trigger()
    assert window.view.scroll.following


def test_text_size_and_copying_from_anywhere(
    qapp: QApplication,
    wired: tuple[DesktopApp, CaptionWindows],  # noqa: F811
) -> None:
    desktop, windows = wired
    (window,) = windows.windows.values()
    size = window.size_readout(0, 1.0)
    desktop.text_bigger.trigger()
    assert window.size_readout(0, 1.0) > size
    desktop.text_smaller.trigger()
    assert window.size_readout(0, 1.0) == size
    clipboard = QGuiApplication.clipboard()
    clipboard.setText("before")
    desktop.copy_caption.trigger()  # nothing captioned yet: left alone
    assert clipboard.text() == "before"
    desktop.feed.apply(
        CaptionUpdate(CaptionId("c1"), APP, CaptionKind.FINISHED, (Clause("明天见"),))
    )
    desktop.copy_caption.trigger()
    assert clipboard.text() == "明天见"
    assert window.notice.text() == "Copied the newest caption"


def test_a_window_opened_later_has_back_to_live_s_key_too(qapp: QApplication) -> None:
    window = window_of(qapp)
    try:
        window.set_live_keys("Ctrl+Alt+J")
        assert window.pill.toolTip() == "Back to the newest captions (Ctrl+Alt+J)"
    finally:
        window.close()


@pytest.mark.skipif(sys.platform != "darwin", reason="Qt's NativeText follows macOS")
def test_back_to_live_uses_the_mac_s_native_key_names(qapp: QApplication) -> None:
    action = QAction()
    action.setShortcut(key_sequence(DictationKey.parse("ctrl+win+l")))
    native = shortcut_text(action)
    window = window_of(qapp)
    try:
        window.set_live_keys(native)
        assert native == "⌃⌘L"
        assert window.pill.keycap.text() == "⌃⌘L"
    finally:
        window.close()


@pytest.mark.parametrize("text_scale", [1.0, 2.0], ids=["100%", "200%"])
def test_back_to_live_keycap_fits_or_drops_at_the_least_width(
    qapp: QApplication, text_scale: float
) -> None:
    style.use_text_scale(text_scale)
    window = window_of(qapp, captions=25)
    try:
        window.canvas.scroll_by(400)
        window._refresh()
        window.resize(window._minimum().width, window.height())
        window.set_live_keys("Space")
        window._layout.place_overlays()
        qapp.processEvents()
        assert window.pill.keycap.isVisible()
        assert window.pill.words.text() == "Back to live"
        assert window.pill.words.width() >= window.pill.words.sizeHint().width()
        # Saved sentences button deliberately makes the caption window's least width
        # wider. Use a binding which still cannot fit there, so this proves that the
        # optional keycap yields to the useful action words rather than pinning the
        # old least width.
        window.set_live_keys(
            "Control+Option+Command+Shift+Page Down, "
            "Control+Option+Command+Shift+Page Down"
        )
        window._layout.place_overlays()
        qapp.processEvents()
        assert window.pill.text() == "Back to live"
        assert window.pill.keycap.isHidden()
        assert window.pill.words.text() == "Back to live"
        assert window.pill.words.width() >= window.pill.words.sizeHint().width()
        assert window.pill.x() >= 0
        assert window.pill.x() + window.pill.width() <= window.width()
    finally:
        window.close()
        style.use_text_scale(1.0)


@pytest.mark.parametrize(
    ("hotkeys_factory", "working"),
    [
        pytest.param(
            lambda bindings: FakeHotkeys(bindings, ("f9",)),
            False,
            id="taken-by-another-app",
        ),
        pytest.param(
            lambda bindings: FakeHotkeys(bindings, ("f9",), hooked=("f9",)),
            True,
            id="shared-by-the-fallback-hook",
        ),
    ],
)
def test_back_to_live_follows_the_real_global_binding_result(
    wired: tuple[DesktopApp, CaptionWindows],  # noqa: F811
    hotkeys_factory: Callable[[Mapping[str, Callable[[], None]]], FakeHotkeys],
    working: bool,
) -> None:
    desktop, windows = wired
    (window,) = windows.windows.values()
    keys = hotkey_keys({"live": "f9"})
    scopes = hotkey_scopes(keys, {"live": "everywhere"})
    held = AppHotkeys(hotkeys_factory, lambda _name: None)
    held.follow(keys, scopes=scopes)
    desktop.set_hotkeys(keys)
    desktop.hotkeys_not_working(held.not_working(desktop.hotkeys))
    assert (window.pill.keycap.text() == "F9") is working


def test_back_to_live_hides_a_key_when_global_keys_are_unavailable(
    wired: tuple[DesktopApp, CaptionWindows],  # noqa: F811
) -> None:
    from polyglotic_desktop.platform.linux.hotkeys import NoHotkeys

    desktop, windows = wired
    (window,) = windows.windows.values()
    keys = hotkey_keys({"live": "f9"})
    scopes = hotkey_scopes(keys, {"live": "everywhere"})
    held = AppHotkeys(NoHotkeys, lambda _name: None)
    held.follow(keys, scopes=scopes)
    assert not held.available
    desktop.set_hotkeys(keys)
    desktop.hotkeys_not_working(held.not_working(desktop.hotkeys))
    assert window.pill.keycap.text() == ""


@pytest.fixture
def default_hotkeys(qapp: QApplication) -> Iterator[DesktopApp]:
    desktop = DesktopApp(MemorySettingsStore({}), None, FakeAppList())
    hotkeys = AppHotkeys(FakeHotkeys, desktop.hotkey_pressed.emit)
    local = LocalHotkeys(qapp, desktop.hotkey_pressed.emit)
    keys = hotkey_keys({})
    hotkeys.follow(keys, scopes=hotkey_scopes(keys, {}))
    local.set_bindings(hotkeys.local_bound)
    desktop.set_hotkeys(keys)
    try:
        yield desktop
    finally:
        qapp.removeEventFilter(local)
        local.deleteLater()
        hotkeys.stop()
        desktop.close()


def test_space_goes_live_but_a_focused_edit_keeps_it(
    qapp: QApplication, default_hotkeys: DesktopApp
) -> None:
    window = window_of(qapp, captions=25)
    calls: list[bool] = []
    default_hotkeys.go_live.triggered.connect(lambda: calls.append(True))
    default_hotkeys.go_live.triggered.connect(window.go_live)
    try:
        window.canvas.scroll_by(400)
        assert not window.view.scroll.following
        QTest.keyClick(window, Qt.Key.Key_Space)
        qapp.processEvents()
        assert calls == [True]
        assert window.view.scroll.following

        window.canvas.scroll_by(400)
        line = QLineEdit(window)
        line.show()
        line.setFocus()
        assert qapp.focusWidget() is line
        QTest.keyClick(line, Qt.Key.Key_Space)
        qapp.processEvents()
        assert line.text() == " "
        assert calls == [True]
        assert not window.view.scroll.following
    finally:
        window.close()


@pytest.mark.parametrize("kind", ["caption", "transcript", "joined"])
def test_space_still_goes_live_after_clicking_back_on_window_text(
    qapp: QApplication, kind: str, default_hotkeys: DesktopApp
) -> None:
    """A click back on displayed text must not turn Space into typing."""
    captions = [window_of(qapp, captions=25)]
    window: QWidget
    text: QWidget
    click_at: QPoint
    if kind == "caption":
        window = captions[0]
        text = window
        click_at = captions[0].canvas.geometry().center()
    elif kind == "transcript":
        window = TranscriptWindow(
            "Discord.exe", made_up(), DISCORD, TranscriptChoices()
        )
        text = window.list
        click_at = text.rect().center()
    else:
        window = JoinedWindow(JoinedChoices())
        window.set_columns(captions)
        text = captions[0]
        click_at = captions[0].canvas.geometry().center()
    away = QLineEdit()
    calls: list[bool] = []
    default_hotkeys.go_live.triggered.connect(lambda: calls.append(True))
    try:
        window.show()
        qapp.processEvents()
        QTest.mouseClick(text, Qt.MouseButton.LeftButton, pos=click_at)
        assert qapp.activeWindow() is window
        assert qapp.focusWidget() is text
        QTest.keyClick(text, Qt.Key.Key_Space)
        qapp.processEvents()
        assert calls == [True]

        away.show()
        away.activateWindow()
        away.setFocus()
        qapp.processEvents()
        assert qapp.focusWidget() is away
        QTest.mouseClick(text, Qt.MouseButton.LeftButton, pos=click_at)
        assert qapp.activeWindow() is window
        assert qapp.focusWidget() is text
        QTest.keyClick(text, Qt.Key.Key_Space)
        qapp.processEvents()
        assert calls == [True, True]
    finally:
        away.close()
        window.close()
        for caption in captions:
            caption.close()


LONGEST_LIVE_WORDS = [
    pytest.param("Revenir au direct · 10 nouveaux", "Revenir au direct", id="fr"),
    pytest.param("К новым субтитрам · 10", "К новым субтитрам", id="ru"),
]
"""Long translated Back to live labels with and without a count."""


def pill_findings(window: QWidget) -> list[str]:
    """The UI lab's own clipped-text, accessible-name and contrast findings
    on Back to live, as the languages run judges them."""
    from tools.ui_lab import checks, lab

    QApplication.processEvents()
    found = checks.inspect(
        "ui_next.test", window, lambda w: lab.photograph(w, False), windows=[window]
    ).findings
    return [
        f"{f.check}: {f.where}: {f.detail}"
        for f in found
        if f.check in ("clipped_text", "accessible_name", "contrast")
        and ("live_pill" in f.where or "back_to_live" in f.where)
    ]


@pytest.mark.parametrize(("full", "short"), LONGEST_LIVE_WORDS)
@pytest.mark.parametrize("least", [False, True], ids=["usual-width", "least-width"])
def test_back_to_live_says_less_rather_than_clip_and_keeps_its_name(
    qapp: QApplication,
    full: str,
    short: str,
    least: bool,
) -> None:
    """Long words with the key never run past the pill: it drops the key,
    then the count, then cuts the words with "…" - and a screen reader and
    the tip still have all of it."""
    window = window_of(qapp, captions=25)
    try:
        window.canvas.scroll_by(400)
        window._refresh()
        if least:
            window.resize(window._minimum().width, window.height())
        window.set_live_keys("Space")
        window._scroll.live_text, window._scroll.live_short = full, short
        window._layout.place_overlays()
        assert not window.pill.isHidden()
        assert pill_findings(window) == []
        assert window.pill.accessibleName() == f"{full} (Space)"
        assert window.pill.x() >= 0
        assert window.pill.x() + window.pill.width() <= window.width()
        if window.pill.words.text() != full or window.pill.keycap.isHidden():
            assert full in window.pill.toolTip()
        # the count changes: so does the name
        window._scroll.live_text, window._scroll.live_short = (
            "Back to live · 3 new",
            "Back to live",
        )
        window._layout.place_overlays()
        assert window.pill.accessibleName() == "Back to live · 3 new (Space)"
        if not least:  # the key shows: its ink is readable on the pill
            assert window.pill.keycap.isVisible()
            assert pill_findings(window) == []
        window.set_live_keys("")
        assert window.pill.accessibleName() == "Back to live · 3 new"
    finally:
        window.close()


@pytest.mark.parametrize(("full", "short"), LONGEST_LIVE_WORDS)
@pytest.mark.parametrize("least", [False, True], ids=["usual-width", "least-width"])
def test_the_transcript_s_back_to_live_says_less_rather_than_clip(
    qapp: QApplication,
    full: str,
    short: str,
    least: bool,
) -> None:
    from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
    from polyglotic_desktop.ui_next.views.transcript import TranscriptChoices

    shown = TranscriptWindow("Discord.exe", made_up(), DISCORD, TranscriptChoices())
    shown.show()
    try:
        shown.list.scroll_by(400)
        shown.refresh()
        if least:
            shown.resize(shown.minimumWidth(), shown.height())
        shown.set_live_keys("Space")
        shown._navigation.live_text, shown._navigation.live_short = full, short
        shown._navigation.place_overlays()
        assert not shown.pill.isHidden()
        assert pill_findings(shown) == []
        assert shown.pill.accessibleName() == f"{full} (Space)"
        assert shown.pill.x() >= 0
        assert shown.pill.x() + shown.pill.width() <= shown.list.width()
        if shown.pill.words.text() != full or shown.pill.keycap.isHidden():
            assert full in shown.pill.toolTip()
    finally:
        shown.close()


def pill_design_findings(window: QWidget) -> list[str]:
    """The UI lab's own type-scale and corner-radius findings on Back to
    live and its keycap, as the gate judges them (`tools.ui_lab.design`)."""
    from tools.ui_lab import design, lab

    QApplication.processEvents()
    found = design.inspect(window, lambda w: lab.photograph(w, False), windows=[window])
    return [
        f"{f.check}: {f.where}: {f.detail}"
        for f in found
        if f.check in ("type_scale", "corner_radius")
        and ("live_pill" in f.where or "back_to_live" in f.where)
    ]


def test_back_to_live_s_keycap_is_on_the_type_and_corner_scales(
    qapp: QApplication,
) -> None:
    """Both windows use the type and radius scales for the keycap."""
    from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
    from polyglotic_desktop.ui_next.views.transcript import TranscriptChoices

    window = window_of(qapp, captions=25)
    shown = TranscriptWindow("Discord.exe", made_up(), DISCORD, TranscriptChoices())
    shown.show()
    try:
        window.canvas.scroll_by(400)
        window._refresh()
        window.set_live_keys("Space")
        window._layout.place_overlays()
        assert window.pill.keycap.isVisible()
        assert pill_design_findings(window) == []
        shown.list.scroll_by(400)
        shown.refresh()
        shown.set_live_keys("Space")
        shown._navigation.place_overlays()
        assert shown.pill.keycap.isVisible()
        assert pill_design_findings(shown) == []
    finally:
        shown.close()
        window.close()


def pill_facts(window: QWidget, pill: LivePill) -> str:
    """Where Back to live stands and what it holds, for a failure's message."""
    labels = [
        f"{label.objectName()} {label.geometry().getRect()} hint {label.sizeHint().height()}"
        for label in (pill.words, pill.keycap)
        if label.isVisibleTo(pill)
    ]
    return (
        f"window {window.width()}x{window.height()}, pill {pill.geometry().getRect()}"
        f" hint {pill.sizeHint().height()}, {'; '.join(labels)}"
    )


@pytest.mark.parametrize("size", ["normal", "largest"])
@pytest.mark.parametrize("least", [False, True], ids=["default-size", "least-size"])
def test_back_to_live_stands_whole_in_the_caption_window(
    qapp: QApplication, size: str, least: bool
) -> None:
    """Scrolled back, Back to live is whole: as tall as its words and key need, tall
    enough for its rounded corners, inside the window and clear of its bottom edge -
    at the default and least sizes, at the app's Normal and Largest text."""
    style.use_app_text_size(size)
    window = window_of(qapp, captions=25)
    try:
        if least:
            least_size = window._minimum()
            window.resize(least_size.width, least_size.height)
        window.set_live_keys("Space")
        window.canvas.scroll_by(400)
        window._refresh()
        qapp.processEvents()
        pill = window.pill
        assert not pill.isHidden()
        facts = pill_facts(window, pill)
        assert window.rect().contains(pill.geometry()), facts
        assert pill.height() >= pill.sizeHint().height(), facts
        assert pill.geometry().bottom() < window.rect().bottom(), facts
        radius = re.search(r"QPushButton \{[^}]*border-radius: (\d+)px", pill_style())
        assert radius is not None
        assert pill.height() >= 2 * int(radius.group(1)), facts  # else drawn square
        shown = [
            label for label in (pill.words, pill.keycap) if label.isVisibleTo(pill)
        ]
        assert pill.keycap in shown or least, facts  # the key shows where there's room
        for label in shown:
            assert pill.rect().contains(label.geometry()), facts
            assert label.height() >= label.sizeHint().height(), facts
    finally:
        window.close()
        style.use_app_text_size("normal")


@pytest.mark.parametrize(
    ("name", "original", "signal"),
    [
        ("side_panel", Qt.Key.Key_P, "transcript_toggle_wanted"),
        ("open", Qt.Key.Key_O, "saved_sentences_wanted"),
    ],
)
def test_a_changed_window_key_is_saved_and_applies_on_the_next_press(
    qapp: QApplication, name: str, original: Qt.Key, signal: str
) -> None:
    store = MemorySettingsStore()
    built = Built(store)
    try:
        built.windows.set_captioned([("Web Browser", APP)])
        (window,) = built.windows.windows.values()
        requests = QSignalSpy(getattr(built.windows, signal))
        QTest.keyClick(window, original)
        assert requests.count() == 1

        built.hub.window.go_to("settings")
        built.hub.settings.show_section("hotkeys")
        built.hub.show(picker=False)
        row = built.hub.settings.hotkeys_card.local[f"window.{name}"]
        row.box.click()
        press(row.box, Qt.Key.Key_F3, 0x72, Qt.KeyboardModifier.NoModifier)
        assert store.load()["window_keys"] == {name: "f3"}
        assert row.box.text() == "F3"
        QTest.keyClick(window, original)
        assert requests.count() == 1
        QTest.keyClick(window, Qt.Key.Key_F3)
        assert requests.count() == 2

        row.clear.click()
        assert store.load()["window_keys"] == {name: ""}
        QTest.keyClick(window, Qt.Key.Key_F3)
        assert requests.count() == 2
    finally:
        built.close()


def test_disabling_line_keys_stops_a_rebound_caption_shortcut(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore()
    built = Built(store)
    try:
        built.windows.set_captioned([("Web Browser", APP)])
        (window,) = built.windows.windows.values()
        built.windows.apply(
            CaptionUpdate(
                CaptionId("local-key"),
                APP,
                CaptionKind.FINISHED,
                (Clause("One line."),),
            )
        )
        qapp.processEvents()
        (line,) = window.view.lines
        requests = QSignalSpy(window.transcript_line_wanted)
        hover(window, line)
        QTest.keyClick(window, Qt.Key.Key_T)
        assert requests.count() == 1

        built.hub.window.go_to("settings")
        built.hub.settings.show_section("hotkeys")
        built.hub.show(picker=False)
        card = built.hub.settings.hotkeys_card
        box = card.local["line.show_in_transcript"].box
        box.click()
        press(box, Qt.Key.Key_F3, 0x72, Qt.KeyboardModifier.NoModifier)
        assert store.load()["line_keys"] == {"show_in_transcript": "f3"}
        hover(window, line)
        QTest.keyClick(window, Qt.Key.Key_T)
        assert requests.count() == 1
        QTest.keyClick(window, Qt.Key.Key_F3)
        assert requests.count() == 2

        card.line_switch.switch.click()
        assert store.load()["line_keys_on"] is False
        QTest.keyClick(window, Qt.Key.Key_F3)
        assert requests.count() == 2
        card.line_switch.switch.click()
        assert store.load()["line_keys_on"] is True
        QTest.keyClick(window, Qt.Key.Key_F3)
        assert requests.count() == 3
    finally:
        built.close()


def test_an_old_settings_file_keeps_its_local_keys(
    qapp: QApplication, tmp_path: Path
) -> None:
    old_keys = {
        "window_keys": {"side_panel": "f4", "open": ""},
        "line_keys": {"save": "f7"},
        "line_keys_on": False,
    }
    path = tmp_path / "settings.json"
    original = json.dumps(old_keys)
    path.write_text(original, encoding="utf-8")
    store = MemorySettingsStore(JsonSettingsStore(path).load())
    built = Built(store)
    try:
        built.hub.window.go_to("settings")
        built.hub.settings.show_section("hotkeys")
        built.hub.show(picker=False)
        card = built.hub.settings.hotkeys_card
        assert card.local["window.side_panel"].box.text() == "F4"
        assert card.local["window.open"].box.text() == "No key"
        assert card.local["line.save"].box.text() == "F7"
        assert not card.line_switch.switch.isChecked()
        built.windows.set_captioned([("Web Browser", APP)])
        (window,) = built.windows.windows.values()
        toggles = QSignalSpy(built.windows.transcript_toggle_wanted)
        QTest.keyClick(window, Qt.Key.Key_P)
        QTest.keyClick(window, Qt.Key.Key_F4)
        assert toggles.count() == 1
        assert path.read_text(encoding="utf-8") == original
    finally:
        built.close()


def test_record_hotkey_displays_and_rebinds_to_bare_r_in_app_scope(
    card: HotkeysCard,
) -> None:
    """Record row shows the platform default, rebinds to bare R, and defaults to APP scope."""
    line = card.lines["record"]
    assert line.title.text() == "Start or stop recording"
    assert line.box.text() == SHOWN + ("E" if LINUX else "R")
    assert card.scopes["record"] is HotkeyScope.EVERYWHERE
    wanted: list[tuple[str, str]] = []
    card.hotkey_wanted.connect(lambda n, k: wanted.append((n, k)))
    line.box.click()
    press(line.box, Qt.Key.Key_R, 0x52, Qt.KeyboardModifier.NoModifier)
    assert wanted == [("record", "r")]
    card.show_keys({"record": "r"}, ())
    assert card.scopes["record"] is HotkeyScope.APP
    assert line.box.text() == "R"
    # RecordButton tooltip reflects active shortcut cleanly.
    from polyglotic_desktop.ui_next.audio_clips import RecordButton

    host = QWidget()
    try:
        button = RecordButton(host)
        button.set_source("Discord")
        button.set_shortcut(TIP + "R")
        assert button.toolTip() == f"Record Discord to History ({TIP}R)"
        button.setChecked(True)
        assert button.toolTip() == f"Stop recording Discord ({TIP}R)"
        button.set_shortcut("")
        assert button.toolTip() == "Stop recording Discord"
    finally:
        shiboken6.delete(host)
