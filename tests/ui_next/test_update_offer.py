"""A downloaded update offered where the learner looks, offscreen: "Version X is
ready. Restart to install it." with what's new in two lines, Restart now and Later on
Home; the tray's line. Settings' Updates card went with the flattened Settings. Later
asks again only at the next start; nothing restarts the app but the learner's Restart
now."""

import sys
from collections.abc import Callable
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QPushButton
from tests.releases.test_updates import FakeUpdater
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tests.ui.test_main_updates import settle, wait_for
from tests.ui_next.test_home import home

from polyglotic_desktop.core.releases.updates import (
    CHECK_EVERY_MIN,
    REPROMPT_AFTER_SEC,
    Found,
    UpdateCheck,
    Updates,
)
from polyglotic_desktop.main import UpdateShown
from polyglotic_desktop.main.releases_and_notices import recover_not_writable
from polyglotic_desktop.ports.updates import Update
from polyglotic_desktop.startup_updates import (
    BackgroundUpdates,
    _periodic_update_checks,
)
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.views.home import Picker

ALPHA = "win-x64-alpha"
NOTES = (
    "### New\n\n"
    "- Hear a word: the speaker on a word's card says it aloud. More slowly\n"
    "  on the next click.\n"
    "- Text size: Settings > App > Text size.\n"
    "- A third line, not shown.\n"
)
READY = Update("0.2.0", notes=NOTES)
LINUX = sys.platform.startswith("linux")


def ready_line(version: str) -> str:
    """Home's and Settings > Updates' update-ready line on this OS."""
    if LINUX:
        return (
            f"Version {version} is ready. Quit and start Polyglotic again to "
            "finish updating."
        )
    return f"Version {version} is ready. Restart to install it."


def tray_ready_line(version: str) -> str:
    """The tray's update-ready line on this OS."""
    if LINUX:
        return f"Quit to finish updating to {version}"
    return f"Restart to install version {version}"


def button(rig: "Rig", name: str) -> QPushButton:
    found = rig.home.findChild(QPushButton, name)
    assert found is not None, name
    return found


class Rig:
    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self.home, _ = home(Picker())
        self.desktop = DesktopApp(MemorySettingsStore(), None, FakeAppList())
        self.restarts = 0
        self.anyway = 0
        self.shown = UpdateShown(
            self.home, self.desktop, self._restart, self._anyway, clock=clock
        )

    def _restart(self) -> None:
        self.restarts += 1

    def _anyway(self) -> None:
        self.anyway += 1

    def found(
        self, found: Found, downloaded: Update | None, held: Update | None = None
    ) -> None:
        self.shown.found(found, downloaded, held)  # as from the updates' thread
        QApplication.processEvents()

    def close(self) -> None:
        self.desktop.close()
        self.home.close()
        shiboken6.delete(self.home)
        shiboken6.delete(self.desktop)  # the offer with it; Settings: its fixture


def test_update_found_mid_session_offers_restart_without_a_restart(
    qapp: QApplication,
) -> None:
    rig = Rig()
    updater = FakeUpdater({})
    updates = BackgroundUpdates(Updates(updater, ALPHA))
    updates.tell(rig.shown.found)
    checking = QTimer(qapp, interval=CHECK_EVERY_MIN * 60_000)
    _periodic_update_checks(checking, updates)
    checking.stop()
    try:
        checking.timeout.emit()
        settle(updates)
        QApplication.processEvents()
        assert rig.home.update_card.isHidden()
        assert not rig.desktop.install_update.isVisible()

        updater.feed[UpdateCheck()] = READY
        checking.timeout.emit()
        settle(updates)
        QApplication.processEvents()
        assert not rig.home.update_card.isHidden()
        assert rig.home.update_title.text() == ready_line("0.2.0")
        assert [line.text() for line in rig.home.whats_new] == [
            "• Hear a word: the speaker on a word's card says it aloud.",
            "• Text size: Settings > App > Text size.",
        ]
        assert rig.desktop.install_update.isVisible()
        assert rig.desktop.install_update.text() == tray_ready_line("0.2.0")
        assert rig.restarts == 0
    finally:
        updates.at_exit()
        rig.close()


def test_a_downloaded_update_is_offered_on_home_and_in_the_tray(
    qapp: QApplication,
) -> None:
    rig = Rig()
    try:
        rig.found(Found.UP_TO_DATE, None)
        assert rig.home.update_card.isHidden()
        assert not rig.desktop.install_update.isVisible()

        rig.found(Found.READY, READY)
        assert not rig.home.update_card.isHidden()
        assert rig.home.update_title.text() == ready_line("0.2.0")
        assert [line.text() for line in rig.home.whats_new] == [
            "• Hear a word: the speaker on a word's card says it aloud.",
            "• Text size: Settings > App > Text size.",
        ]
        assert rig.desktop.install_update.isVisible()
        assert rig.desktop.install_update.text() == tray_ready_line("0.2.0")
    finally:
        rig.close()


def test_restart_now_from_home_or_the_tray_restarts(
    qapp: QApplication,
) -> None:
    rig = Rig()
    try:
        rig.found(Found.READY, READY)
        button(rig, "home.update.restart").click()
        rig.desktop.install_update.trigger()
        assert rig.restarts == 2
    finally:
        rig.close()


def test_later_still_hides_the_card_through_hourly_looks(qapp: QApplication) -> None:
    """Later hides Home's card for the same version across hourly looks within
    24h, while a strictly newer version clears suppression and shows again.
    Nothing restarts by itself."""
    now = [0.0]
    rig = Rig(clock=lambda: now[0])
    updater = FakeUpdater({UpdateCheck(): READY})
    updates = BackgroundUpdates(Updates(updater, ALPHA))
    updates.tell(rig.shown.found)
    checking = QTimer(qapp, interval=CHECK_EVERY_MIN * 60_000)
    _periodic_update_checks(checking, updates)
    checking.stop()
    try:
        updates.check()  # the initial look at startup
        settle(updates)
        QApplication.processEvents()
        assert not rig.home.update_card.isHidden()
        button(rig, "home.update.later").click()
        assert rig.home.update_card.isHidden()

        now[0] += 3600
        checking.timeout.emit()  # the next hourly look: the same version
        settle(updates)
        QApplication.processEvents()
        assert rig.home.update_card.isHidden()

        now[0] += 3600
        updater.feed[UpdateCheck()] = Update("0.3.0")
        checking.timeout.emit()  # then a strictly newer version on the following hour
        settle(updates)
        QApplication.processEvents()

        assert updater.calls == [
            "find None False",
            "download 0.2.0",
            "find None False",
            "find None False",
            "download 0.3.0",
        ]
        assert not rig.home.update_card.isHidden()
        assert rig.home.update_title.text() == ready_line("0.3.0")
        assert rig.desktop.install_update.text() == tray_ready_line("0.3.0")
        assert rig.restarts == 0  # nothing restarts by itself
    finally:
        updates.at_exit()
        rig.close()


def test_later_asks_again_only_at_the_next_start(qapp: QApplication) -> None:
    """Later hides Home's card for 24h for the same or older version while the
    tray line stays available; after 24h or on a strictly newer version, Home
    asks again without restarting."""
    now = [0.0]
    rig = Rig(clock=lambda: now[0])
    try:
        rig.found(Found.READY, READY)
        button(rig, "home.update.later").click()
        assert rig.home.update_card.isHidden()

        now[0] += REPROMPT_AFTER_SEC - 60
        rig.found(Found.READY, READY)  # still within 24h: stays hidden
        rig.found(Found.READY, Update("0.1.9"))  # older version: stays hidden
        assert rig.home.update_card.isHidden()
        assert rig.desktop.install_update.text() == tray_ready_line("0.1.9")

        now[0] += 60  # 24h elapsed: card reappears
        rig.found(Found.READY, READY)
        assert not rig.home.update_card.isHidden()
        assert rig.home.update_title.text() == ready_line("0.2.0")

        button(rig, "home.update.later").click()
        assert rig.home.update_card.isHidden()
        now[0] += 60  # strictly newer version clears suppression immediately
        rig.found(Found.READY, Update("0.3.0"))
        assert not rig.home.update_card.isHidden()
        assert rig.home.update_title.text() == ready_line("0.3.0")
        assert rig.desktop.install_update.text() == tray_ready_line("0.3.0")
        assert rig.restarts == 0  # nothing restarts by itself
    finally:
        rig.close()


def test_nothing_to_install_offers_nothing(qapp: QApplication) -> None:
    """A feed out of reach and a failed download: nothing offered on Home
    or in the tray - the next look tries again."""
    rig = Rig()
    try:
        rig.found(Found.NO_FEED, None)
        rig.found(Found.NOT_DOWNLOADED, None)
        assert rig.home.update_card.isHidden()
        assert not rig.desktop.install_update.isVisible()
        # one downloaded earlier stays ready, whatever a later look found
        rig.found(Found.NO_FEED, READY)
        assert not rig.home.update_card.isHidden()
    finally:
        rig.close()


def test_the_first_look_reaches_the_interface_built_after_it(
    qapp: QApplication,
) -> None:
    """The first look runs before the interface exists: its outcome is
    told to the listener as soon as there is one."""
    updater = FakeUpdater({UpdateCheck(): READY})
    updates = BackgroundUpdates(Updates(updater, ALPHA))
    updates.check()
    settle(updates)
    told: list[tuple[Found, Update | None, Update | None]] = []
    updates.tell(lambda found, update, held: told.append((found, update, held)))
    settle(updates)
    assert told == [(Found.READY, READY, None)]
    updates.check()
    settle(updates)
    assert told[-1] == (Found.READY, READY, None) and len(told) == 2


def test_restart_now_applies_it_as_the_app_quits(qapp: QApplication) -> None:
    """main's Restart now: what's downloaded applies once the app has quit,
    and the new version starts - before the usual at-exit step."""
    updater = FakeUpdater({UpdateCheck(): READY})
    updates = BackgroundUpdates(Updates(updater, ALPHA))
    updates.check()
    updates.restart_when_quitting()
    updates.at_exit()
    wait_for(lambda: updater.calls[-1].startswith("apply"))
    assert updater.calls == [
        "find None False",
        "download 0.2.0",
        "apply at exit 0.2.0 and start",
    ]


HELD = Update("0.2.0", notes=NOTES, size=91_960_000)


def test_on_a_metered_connection_home_offers_download_anyway_with_its_size(
    qapp: QApplication,
) -> None:
    """Found, not downloaded - Home says how big it is and offers Download anyway;
    once it's downloaded, Restart now."""
    rig = Rig()
    try:
        rig.found(Found.METERED, None, HELD)
        assert not rig.home.update_card.isHidden()
        assert rig.home.update_title.text() == (
            "Version 0.2.0 is available: 92.0 MB to download."
        )
        assert rig.home.update_then.text().startswith("Your connection is metered")
        anyway = button(rig, "home.update.download_anyway")
        assert not anyway.isHidden() and anyway.isEnabled()
        assert button(rig, "home.update.restart").isHidden()
        assert rig.home.whats_new[0].text().startswith("• Hear a word")
        assert not rig.desktop.install_update.isVisible()  # nothing to install yet

        anyway.click()
        assert rig.anyway == 1
        assert not anyway.isEnabled()
        assert rig.home.update_then.text().startswith("Downloading.")

        rig.found(Found.NOT_DOWNLOADED, None, HELD)  # it failed: again
        assert anyway.isEnabled() and not anyway.isHidden()

        rig.found(Found.READY, HELD)  # downloaded: Restart now (Quit now on Linux)
        assert rig.home.update_title.text() == ready_line("0.2.0")
        assert anyway.isHidden()
        assert not button(rig, "home.update.restart").isHidden()
        assert rig.desktop.install_update.isVisible()
    finally:
        rig.close()


def test_a_size_not_known_isnt_said(qapp: QApplication) -> None:
    rig = Rig()
    try:
        rig.found(Found.METERED, None, Update("0.2.0"))
        assert rig.home.update_title.text() == "Version 0.2.0 is available."
    finally:
        rig.close()


def test_later_stops_the_metered_offer_until_the_next_start(
    qapp: QApplication,
) -> None:
    rig = Rig()
    try:
        rig.found(Found.METERED, None, HELD)
        button(rig, "home.update.later").click()
        rig.found(Found.METERED, None, HELD)
        assert rig.home.update_card.isHidden()
    finally:
        rig.close()


def test_download_anyway_runs_on_the_updates_thread_and_tells(
    qapp: QApplication,
) -> None:
    updater = FakeUpdater({UpdateCheck(): HELD})
    updates = BackgroundUpdates(Updates(updater, ALPHA, lambda: True))
    told: list[tuple[Found, Update | None, Update | None]] = []
    updates.tell(lambda found, update, held: told.append((found, update, held)))
    updates.check()
    settle(updates)
    assert told[-1] == (Found.METERED, None, HELD)
    updates.download_anyway()
    settle(updates)
    assert told[-1] == (Found.READY, HELD, None)
    assert updater.calls == ["find None False", "download 0.2.0"]


def test_the_update_card_is_framed_as_a_card(qapp: QApplication) -> None:
    """The stylesheet selects the card frame by its object name. Help contains
    the release notes (decision 0306)."""
    rig = Rig()
    try:
        rig.found(Found.READY, READY)
        assert rig.home.update_card.objectName() == "Card"
        assert not hasattr(rig.home, "whats_new_card")
    finally:
        rig.close()


# -- Linux: not writable and quit-to-apply wording -----------------


NOT_WRITABLE_TEXT = (
    "Polyglotic can't update itself in this folder. Move it to your "
    "Applications folder (~/Applications) and start it from there."
)


def test_not_writable_is_shown_on_home_with_open_folder(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An AppImage in a folder the learner can't change shows the notice on Home and
    in Settings > Updates, each with a button that opens the folder."""
    monkeypatch.setattr(sys, "platform", "linux")
    opened = 0

    def open_folder() -> None:
        nonlocal opened
        opened += 1

    rig = Rig()
    rig.shown = UpdateShown(
        rig.home,
        rig.desktop,
        rig._restart,
        rig._anyway,
        open_folder,
    )
    try:
        rig.found(Found.NOT_WRITABLE, None)
        assert not rig.home.not_writable_card.isHidden()
        assert rig.home.not_writable_notice.text() == NOT_WRITABLE_TEXT
        assert rig.home.update_card.isHidden()

        button(rig, "home.update.open_folder").click()
        assert opened == 1

        rig.found(Found.UP_TO_DATE, None)
        assert rig.home.not_writable_card.isHidden()
    finally:
        rig.close()


def test_on_linux_update_ready_says_quit_and_start_again(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Linux, a downloaded update applies when the app quits, so Home, Settings and
    the tray say so instead of Windows' restart wording."""
    monkeypatch.setattr(sys, "platform", "linux")
    rig = Rig()
    try:
        rig.found(Found.READY, READY)
        assert not rig.home.update_card.isHidden()
        assert rig.home.update_title.text() == (
            "Version 0.2.0 is ready. Quit and start Polyglotic again to finish updating."
        )
        assert rig.home.update_then.text() == (
            "Or later: it applies when you quit Polyglotic."
        )
        assert button(rig, "home.update.restart").text() == "Quit now"
        assert rig.desktop.install_update.isVisible()
        assert rig.desktop.install_update.text() == "Quit to finish updating to 0.2.0"
        assert "Restart" not in rig.home.update_title.text()
        assert "Restart" not in rig.desktop.install_update.text()
    finally:
        rig.close()


def test_open_update_folder_opens_the_appimages_folder(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Open folder opens the folder holding the running AppImage."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices

    from polyglotic_desktop.adapters.velopack_updates import AppImage
    from polyglotic_desktop.main import open_update_folder

    opened: list[QUrl] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", opened.append)
    folder = tmp_path / "opt-polyglotic"
    folder.mkdir()
    here = AppImage(folder / "Polyglotic.AppImage", tmp_path / "m", tmp_path / "pk")
    open_update_folder(here)
    assert opened == [QUrl.fromLocalFile(str(folder))]


def test_on_linux_trays_quit_applies_the_downloaded_update(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clicking Quit in the tray runs at_exit, which applies a downloaded update on
    Linux (restart=False)."""
    updater = FakeUpdater({UpdateCheck(): READY})
    updates = BackgroundUpdates(Updates(updater, "linux-x64-alpha", apply_on_quit=True))
    updates.check()
    settle(updates)

    desktop = DesktopApp(MemorySettingsStore(), None, FakeAppList())
    applied: list[bool] = []

    def _exit(_code: int = 0) -> None:
        updates.at_exit()
        applied.append(True)

    monkeypatch.setattr(qapp, "exit", _exit)
    try:
        desktop.quit.trigger()
        assert applied == [True]
        assert updater.calls == [
            "find None False",
            "download 0.2.0",
            "apply at exit 0.2.0",
        ]
    finally:
        desktop.close()
        shiboken6.delete(desktop)


def test_on_windows_and_macos_normal_quit_applies_downloaded_update_without_restart(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tray/Cmd+Q quit applies a downloaded update silently (restart=False) on
    Windows and macOS when apply_on_quit=True."""
    for channel in (ALPHA, "macos-arm64-alpha"):
        updater = FakeUpdater({UpdateCheck(): READY})
        updates = BackgroundUpdates(Updates(updater, channel, apply_on_quit=True))
        updates.check()
        settle(updates)

        desktop = DesktopApp(MemorySettingsStore(), None, FakeAppList())
        monkeypatch.setattr(qapp, "exit", lambda _code=0, u=updates: u.at_exit())
        try:
            desktop.quit.trigger()
            assert updater.calls == [
                "find None False",
                "download 0.2.0",
                "apply at exit 0.2.0",
            ]
        finally:
            desktop.close()
            shiboken6.delete(desktop)


def test_on_macos_not_writable_card_shows_applications_copy_and_button(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On macOS, the not-writable card tells the learner to move Polyglotic to
    Applications and labels the recovery button 'Move to Applications and update'."""
    monkeypatch.setattr(sys, "platform", "darwin")
    rig = Rig()
    try:
        rig.found(Found.NOT_WRITABLE, None)
        assert not rig.home.not_writable_card.isHidden()
        assert "Applications" in rig.home.not_writable_notice.text()
        assert "~/Applications" not in rig.home.not_writable_notice.text()
        label = button(rig, "home.update.open_folder").text()
        assert label == "Move to Applications and update"
        assert "&" not in label
    finally:
        rig.close()


def test_recover_not_writable_on_macos_moves_reopens_and_quits_when_translocated(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When translocated on macOS, the recovery helper moves the app, reopens
    it from Applications, and quits cleanly via desktop.request_quit."""
    monkeypatch.setattr(sys, "platform", "darwin")
    moved_to = tmp_path / "Applications" / "Polyglotic.app"

    class TranslocatedPlace:
        bundle = tmp_path / "Downloads" / "Polyglotic.app"

        def __init__(self) -> None:
            self.reopened: list[Path] = []

        def translocated(self) -> bool:
            return True

        def move(self) -> Path:
            return moved_to

        def reopen(self, app: Path) -> None:
            self.reopened.append(app)

    place = TranslocatedPlace()
    desktop = DesktopApp(MemorySettingsStore(), None, FakeAppList())
    exited: list[int] = []
    told: list[object] = []
    opened: list[Path] = []
    monkeypatch.setattr(qapp, "exit", exited.append)
    try:
        assert (
            recover_not_writable(
                desktop=desktop,
                place=place,
                tell=told.append,
                open_folder=opened.append,
            )
            is True
        )
        assert place.reopened == [moved_to]
        assert exited == [0]
        assert told == []
        assert opened == []
    finally:
        desktop.close()
        shiboken6.delete(desktop)


@pytest.mark.parametrize("is_translocated", [True, False])
def test_recover_not_writable_on_macos_falls_back_to_instructions_and_finder(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    is_translocated: bool,
) -> None:
    """When move() fails with OSError or the bundle is not translocated
    (read-only mount / unwritable folder), show manual move instructions and
    open the bundle's parent folder in Finder without quitting."""
    monkeypatch.setattr(sys, "platform", "darwin")
    parent_dir = tmp_path / "ReadOnlyMount"
    parent_dir.mkdir()

    class StubPlace:
        bundle = parent_dir / "Polyglotic.app"

        def __init__(self) -> None:
            self.moved = False

        def translocated(self) -> bool:
            return is_translocated

        def move(self) -> Path:
            self.moved = True
            raise OSError("permission denied")

        def reopen(self, app: Path) -> None:
            raise AssertionError("should not reopen")

    place = StubPlace()
    desktop = DesktopApp(MemorySettingsStore(), None, FakeAppList())
    exited: list[int] = []
    told: list[object] = []
    opened: list[Path] = []
    monkeypatch.setattr(qapp, "exit", exited.append)
    try:
        assert (
            recover_not_writable(
                desktop=desktop,
                place=place,
                tell=told.append,
                open_folder=opened.append,
            )
            is False
        )
        assert place.moved is is_translocated
        assert told == [None]
        assert opened == [parent_dir]
        assert exited == []
    finally:
        desktop.close()
        shiboken6.delete(desktop)
