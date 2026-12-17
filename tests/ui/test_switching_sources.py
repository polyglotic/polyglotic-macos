"""Switch from system audio to individual apps, join windows and change the selection
repeatedly. Include captions still in flight for a removed source."""

from collections.abc import Iterator
from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidgetItem
from tests.ui.fakes import MemorySettingsStore, make_app
from tests.ui.test_main_wiring import (
    BROWSER,
    CHAT,
    ChangingAppList,
    FakePipeline,
    sources_with,
)
from tests.ui_next.made_up import finished_updates

from polyglotic_desktop.core.listening.captions import CaptionKind
from polyglotic_desktop.core.listening.sources import (
    MIC,
    WHOLE_SYSTEM,
    SourceId,
)
from polyglotic_desktop.core.listening.timing import WithdrawalReason
from polyglotic_desktop.main import (
    Sources,
    follow_settings,
    wire_caption_windows,
)
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.settings import Settings
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.views.caption_window import STORED_KEY
from polyglotic_desktop.ui_next.views.captions import CaptionLines
from polyglotic_desktop.ui_next.views.migration import stored_windows
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.respeaking import MIC_LEVEL_MS

CHAT_ID, BROWSER_ID = SourceId("app-1"), SourceId("app-2")


class Wired:
    """The app's sources and caption windows as `main` wires them."""

    def __init__(self) -> None:
        # Show microphone captions in every window.
        mine = {"show_mic": True}
        store = MemorySettingsStore(
            {
                "whole_system": True,
                "caption_mic": True,
                STORED_KEY: {
                    "windows": {"system": mine, "Chat App": mine, "Web Browser": mine}
                },
            }
        )
        self.store = store
        self.desktop: DesktopApp = make_app(store)
        self.windows = CaptionWindows(store, MIC, lambda: [Rect(0, 0, 1920, 1040)])
        wire_caption_windows(
            self.windows, self.desktop, lambda: None, follow_language_settings=False
        )
        self.pipeline = FakePipeline()
        self.sources: Sources = sources_with(
            self.pipeline, ChangingAppList(CHAT, BROWSER)
        )
        self.sent = 0
        self.desktop.settings.changed.connect(self._follow)
        self._follow()

    def _follow(self) -> None:
        follow_settings(self.windows, self.desktop, self.sources)
        # The windows may change "Caption my own speech" during reconciliation.
        self.sources.follow(self.desktop.settings.value)

    def choose(self, **changes: object) -> None:
        """The learner's choice, followed as `main` follows it."""
        self.desktop.settings.update(**changes)
        QApplication.processEvents()

    def every_source_speaks(self) -> None:
        """A finished caption from each source there could be."""
        for source in (WHOLE_SYSTEM, CHAT_ID, BROWSER_ID, MIC):
            update = finished_updates(1, source=source, start=self.sent)[0]
            self.desktop.feed.apply(update)
            self.sent += 1
        QApplication.processEvents()

    def shown(self) -> dict[str, set[SourceId]]:
        """Each window's key -> the sources of the lines it shows now."""
        return {
            key: {c.source_id for c in w.view.captions_of(w.view.lines)}
            for key, w in self.windows.windows.items()
        }

    def columns(self) -> list[str]:
        joined = self.windows.joined_window
        return [w.key for w in joined.columns] if joined is not None else []

    def captured(self) -> set[str]:
        """The sources captured now (source ids), from the pipeline's calls."""
        running: set[str] = set()
        for call in self.pipeline.calls:
            if call.startswith("remove reference"):
                continue
            if call.startswith("remove:"):
                running.discard(call.split(":", 1)[1])
            elif not call.startswith("reference"):
                running.add(call.split(":", 1)[0])
        return running

    def close(self) -> None:
        self.windows.close()
        self.desktop.close()


@pytest.fixture
def wired(qapp: QApplication) -> Iterator[Wired]:
    built = Wired()
    yield built
    built.close()


def test_one_rebuild_per_window_for_a_settings_change(
    wired: Wired, monkeypatch: pytest.MonkeyPatch
) -> None:
    wired.choose(whole_system=False, apps=("Chat App", "Web Browser"))
    wired.every_source_speaks()
    views = [window.view for window in wired.windows.windows.values()]
    counts: dict[CaptionLines, list[bool]] = {view: [] for view in views}
    original = CaptionLines._rebuild

    def rebuild(view: CaptionLines, everything: bool) -> bool:
        counts[view].append(everything)
        return original(view, everything)

    monkeypatch.setattr(CaptionLines, "_rebuild", rebuild)
    wired.choose(show_source=False, show_translation=False)
    assert all(calls == [True] for calls in counts.values())
    for window in wired.windows.windows.values():
        assert window.view.target is None
        assert all(line.model is not None for line in window.view.lines)
    for calls in counts.values():
        calls.clear()
    wired.choose()
    assert not any(counts.values())


def test_switching_from_everything_to_apps_leaves_nothing_of_everything(
    wired: Wired,
) -> None:
    """Everything the PC plays, then one app: the whole system's window
    goes, its capture stops being a caption source (it stays only as the
    mic's bleed reference, never added as a source), and a caption from it
    still on its way shows nowhere."""
    wired.choose()  # as stored: everything the PC plays, and my speech
    assert set(wired.windows.windows) == {"system"}
    assert wired.captured() == {"system", "mic"}
    wired.every_source_speaks()
    assert wired.shown() == {"system": {WHOLE_SYSTEM, MIC}}

    wired.pipeline.calls.clear()
    wired.choose(whole_system=False, apps=("Chat App",))
    assert set(wired.windows.windows) == {"Chat App"}
    assert wired.pipeline.calls[:2] == ["remove:system", "remove:mic"]
    assert "reference:system" in wired.pipeline.calls  # the mic's reference only
    assert WHOLE_SYSTEM not in {s.id for s in wired.pipeline.sources[-2:]}
    wired.every_source_speaks()
    assert wired.shown() == {"Chat App": {CHAT_ID, MIC}}  # no `system` line


def test_apps_added_and_taken_off_joined_each_column_shows_its_own(
    wired: Wired,
) -> None:
    """Add and remove apps repeatedly, including a transition through zero selected
    apps."""
    wired.choose()
    wired.choose(whole_system=False, apps=("Chat App",))
    steps: list[tuple[str, ...]] = [
        ("Chat App", "Web Browser"),
        ("Chat App",),
        ("Chat App", "Web Browser"),
        (),
        ("Chat App",),
        ("Chat App", "Web Browser"),
        ("Chat App",),
    ]
    own = {"Chat App": CHAT_ID, "Web Browser": BROWSER_ID}
    for step, apps in enumerate(steps):
        wired.choose(apps=apps)
        if step == 0:
            wired.windows.join()
        assert list(wired.windows.windows) == list(apps), step
        assert wired.columns() == (list(apps) if len(apps) >= 2 else []), step
        wired.every_source_speaks()
        for key, sources in wired.shown().items():
            assert sources == {own[key], MIC}, (step, key, sources)
        assert wired.captured() == {own[a] for a in apps} | ({"mic"} if apps else set())
    # the browser taken off at the last step: its caption on its way after
    later = finished_updates(1, source=BROWSER_ID, start=999)[0]
    wired.desktop.feed.apply(later)
    assert wired.shown() == {"Chat App": {CHAT_ID, MIC}}


def test_ordinary_mic_level_only_follows_the_enabled_caption_window(
    wired: Wired,
) -> None:
    wired.choose(whole_system=False, apps=("Chat App", "Web Browser"))
    wired.windows.join()
    assert wired.columns() == ["Chat App", "Web Browser"]
    chat = wired.windows.windows["Chat App"]
    browser = wired.windows.windows["Web Browser"]

    # Begin with both ordinary per-window mic controls off. The learner then
    # turns on only Chat App through its real caption-bar control.
    chat.mic_button.click()
    browser.mic_button.click()
    assert not chat.choices.show_mic and chat.mic_button.level is None
    assert not browser.choices.show_mic and browser.mic_button.level is None
    wired.windows.read_mic_peak = lambda: 0.0
    chat.mic_button.click()
    assert chat.choices.show_mic and not browser.choices.show_mic

    wired.windows.read_mic_peak = lambda: 0.25
    for _ in range(10):
        QTest.qWait(MIC_LEVEL_MS.value)
        if chat.mic_button.level is not None and chat.mic_button.level > 0.5:
            break
    assert chat.mic_button.level is not None and chat.mic_button.level > 0.5
    assert browser.mic_button.level is None

    chat.mic_button.click()
    assert not chat.choices.show_mic and chat.mic_button.level is None
    assert browser.mic_button.level is None


def test_a_window_kept_for_everything_doesnt_come_back_as_a_column(
    wired: Wired,
) -> None:
    """The settings keep the whole system's window's choices beside the
    apps' (`caption_windows.windows.system`): kept for when everything is
    chosen again, never a window or a column while apps are."""
    wired.choose()
    wired.choose(whole_system=False, apps=("Chat App", "Web Browser"))
    wired.windows.join()
    wired.windows.save_now()
    assert "system" in wired.windows.stored.by_key  # kept
    wired.choose(apps=("Chat App",))
    wired.choose(apps=("Chat App", "Web Browser"))
    assert wired.columns() == ["Chat App", "Web Browser"]
    assert "system" not in wired.windows.windows
    wired.choose(whole_system=True)  # back to everything: its window, alone
    assert list(wired.windows.windows) == ["system"] and wired.columns() == []


def test_language_chip_choices_save_per_window(wired: Wired) -> None:
    wired.choose(whole_system=False, apps=("Chat App", "Web Browser"))
    settings = wired.desktop.settings
    chat = wired.windows.windows["Chat App"]
    browser = wired.windows.windows["Web Browser"]
    other = browser.choices
    chat.toggle_languages()
    assert chat.languages is not None
    target = QListWidgetItem()
    target.setData(Qt.ItemDataRole.UserRole, "ja")
    chat.languages._language_chosen(target)
    chat.languages._spoken_chosen("zh")
    chat.set_second("fr")
    assert chat.choices.translate_into == "ja"
    assert chat.choices.spoken_language == "zh"
    assert browser.choices == other
    assert settings.value.second_language_of("ja") == "fr"

    chat.resize(chat.width() + 10, chat.height())  # writes the window's own choices
    wired.choose()
    assert chat.choices.translate_into == "ja" and chat.choices.spoken_language == "zh"
    restarted = Settings(MemorySettingsStore(settings.value.to_stored())).value
    assert restarted.preset_languages["Chat App"] == {
        "translate_into": "ja",
        "spoken_language": "zh",
    }
    assert restarted.second_language_of("ja") == "fr"


def test_the_lyrics_bar_signal_saves_and_keeps_what_else_changed(
    wired: Wired,
) -> None:
    wired.choose()
    settings = wired.desktop.settings
    window = wired.windows.windows["system"]
    settings.update(opacity=0.4)
    window.lyrics_wanted.emit(True)
    wired.choose()
    assert wired.windows.lyrics and settings.value.lyrics is True
    assert settings.value.opacity == 0.4
    assert not hasattr(window, "timing")


def test_legacy_re_speaking_light_is_gone(wired: Wired) -> None:
    wired.choose(whole_system=False, apps=("Chat App", "Web Browser"))
    windows = wired.windows
    assert not hasattr(windows, "set_respeaking")
    assert not hasattr(windows.windows["Chat App"], "respeak_offered")


def test_a_recognition_miss_offers_no_re_speaking(
    wired: Wired, monkeypatch: pytest.MonkeyPatch
) -> None:
    wired.choose(whole_system=True)
    windows = wired.windows
    system = windows.windows["system"]
    notices: list[str] = []
    monkeypatch.setattr(
        system, "show_notice", lambda text, seconds: notices.append(text)
    )
    update = finished_updates(1, source=WHOLE_SYSTEM)[0]
    miss = replace(
        update, kind=CaptionKind.WITHDRAWN, clauses=(), reason=WithdrawalReason.EMPTY
    )
    wired.desktop.feed.apply(miss)
    wired.desktop.feed.apply(miss)
    assert not [n for n in notices if "say it" in n]
    assert not stored_windows(wired.store.load()).respeaking_hinted
