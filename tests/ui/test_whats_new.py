"""What's new after an update (polyglotic-hq 345), wired by `main`: every
version's notes the app carries, in Help. Home's card went with the
flattened Settings (decision 0306). Made-up notes; offscreen."""

from collections.abc import Iterator
from typing import Any

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication
from tests.lexicon.sample import chinese_sample
from tests.releases.test_notes import FILE
from tests.ui.fakes import FakeAppList, MemorySettingsStore, tools_for

from polyglotic_desktop import main
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.sources import MIC
from polyglotic_desktop.main import Hub, Panels, show_whats_new
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.views.placement import Rect

Rig = tuple[DesktopApp, Hub]


@pytest.fixture
def rig(qapp: QApplication, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setattr(main, "release_notes", lambda: FILE)
    made: list[tuple[DesktopApp, Hub, CaptionWindows]] = []

    def make(seen: str | None) -> Rig:
        tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
        store = MemorySettingsStore({"apps": ["Web Browser"], "whats_new_seen": seen})
        desktop = DesktopApp(store, tools, FakeAppList())
        windows = CaptionWindows(
            store, MIC, lambda: [Rect(0, 0, 1920, 1040)], learner=tools
        )
        assert desktop.apps is not None
        hub = Hub(
            desktop, windows, Panels(desktop.settings, windows), desktop.apps, True
        )
        made.append((desktop, hub, windows))
        return desktop, hub

    yield make
    for desktop, hub, windows in made:
        hub.window.keep_in_tray = False
        hub.window.close()
        hub.window.deleteLater()
        windows.close()
        desktop.close()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_after_an_update_help_has_every_versions_notes_and_home_no_card(
    rig: Any,
) -> None:
    desktop, hub = rig("0.1.5")
    show_whats_new(hub, desktop.settings, "0.1.6", fresh=False, english=True)
    assert not hasattr(hub.home, "whats_new_card")
    assert not hasattr(hub.home, "show_whats_new")
    # Help keeps every version's, up to this one, the newest open
    assert [t.name for t in hub.help.versions] == [
        "Version 0.1.6",
        "Version 0.1.5",
        "Version 0.1.4",
    ]
    assert hub.help.versions[0].title.isChecked()
    assert not hub.help.versions[1].title.isChecked()
    assert hub.help.versions[0].text.text().startswith("New\n• What's new:")
    assert desktop.settings.value.whats_new_seen == "0.1.6"  # in Help: seen


def test_no_notes_file_no_help_section(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "release_notes", lambda: "")
    desktop, hub = rig("0.1.5")
    show_whats_new(hub, desktop.settings, "0.1.6", fresh=False, english=True)
    assert hub.help.whats_new.isHidden()


def test_helps_notes_are_built_when_help_is_first_shown_not_at_the_start(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every version's notes laid out in Help took about 100 ms of each
    start on the interface thread, right after the first paint, Help unseen
    (361: the packed app's watchdog, every start). They're built when Help
    is first shown - or All the changes, or anything that reads them."""
    from pathlib import Path

    from polyglotic_desktop.ui_next.help_page import Topic

    real = (Path(__file__).resolve().parents[2] / "RELEASE-NOTES.md").read_text(
        encoding="utf-8"
    )
    monkeypatch.setattr(main, "release_notes", lambda: real)
    desktop, hub = rig("0.1.6")
    hub.window.show()
    QApplication.processEvents()
    show_whats_new(hub, desktop.settings, "0.1.6", fresh=False, english=True)
    QApplication.processEvents()
    built = [
        t for t in hub.help.findChildren(Topic) if t.objectName() == "help.version"
    ]
    assert built == []  # Help not shown yet: nothing laid out
    assert not hub.help.whats_new.isHidden()  # though it has notes to show
    hub.window.go_to("help")
    QApplication.processEvents()
    built = [
        t for t in hub.help.findChildren(Topic) if t.objectName() == "help.version"
    ]
    assert len(built) > 3 and built[0].title.isChecked()
