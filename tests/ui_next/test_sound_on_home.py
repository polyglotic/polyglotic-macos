"""Sound on Home, and in Settings > Speech (polyglotic-hq 372; the user,
2026-11-15, DECISIONS #175: "Home should have an area to choose speaker /
microphone settings"): which speakers everything the PC plays comes from,
whether what I say is captioned, which mic, and its level - one state,
two cards. No real device is opened or listed here."""

import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace

import numpy as np
import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui.fakes import Built, MemorySettingsStore
from tests.ui.test_main_wiring import ChangingAppList, FakeCapture, FakePipeline
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.main import Sources
from polyglotic_desktop.platform.audio_buffer import AudioBuffer
from polyglotic_desktop.ports.capture import (
    AppList,
    PlayingApp,
    SoundDevice,
    SoundDevices,
    SourceCategory,
)
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.sound_card import SoundCard
from polyglotic_desktop.ui_next.views.sound import Sound, SoundView, level_of

SPEAKERS = SoundDevice("{out-1}", "Speakers (Realtek Audio)")
HEADSET = SoundDevice("{out-2}", "Headphones (USB Headset)")
LAPTOP_MIC = SoundDevice("{in-1}", "Microphone Array (Realtek)")
HEADSET_MIC = SoundDevice("{in-2}", "Headset Microphone (USB Headset)")
PLUGGED = SoundDevices(
    (HEADSET, SPEAKERS), (HEADSET_MIC, LAPTOP_MIC), SPEAKERS.id, LAPTOP_MIC.id
)
MADE: list[QWidget] = []


@pytest.fixture(autouse=True)
def deleted() -> Iterator[None]:
    """Each page and card deleted when its test ends (261)."""
    yield
    while MADE:
        made = MADE.pop()
        if shiboken6.isValid(made):
            made.close()
            shiboken6.delete(made)


class Commands:
    """`main`'s Hub, in memory: the settings it would change."""

    def __init__(self, devices: SoundDevices = PLUGGED) -> None:
        self.devices = devices
        self.peak: float | None = None
        self.view: SoundView | None = None
        self.calls: list[tuple[str, object]] = []

    def _changed(self, **changes: object) -> None:
        assert self.view is not None
        self.view.follow(replace(self.view.value, **changes))  # type: ignore[arg-type]

    def set_speaker_device(self, device: str | None) -> None:
        self.calls.append(("speaker", device))
        self._changed(speaker=device)

    def set_mic_device(self, device: str | None) -> None:
        self.calls.append(("mic", device))
        self._changed(mic=device)

    def set_my_speech(self, on: bool) -> None:
        self.calls.append(("my_speech", on))
        self._changed(my_speech=on)

    def look_for_devices(self, found: Callable[[SoundDevices], None]) -> None:
        found(self.devices)

    def mic_peak(self) -> float | None:
        return self.peak


def view_with(
    value: Sound | None = None, commands: Commands | None = None
) -> SoundView:
    commands = commands or Commands()
    view = SoundView(value or Sound(), commands)
    commands.view = view
    return view


# -- the view ------------------------------------------------------------------------


def test_windows_default_comes_first_naming_the_device_it_is_now() -> None:
    sound = Sound(PLUGGED)
    assert sound.speakers() == [
        (None, SPEAKERS),
        (HEADSET.id, HEADSET),
        (SPEAKERS.id, SPEAKERS),
    ]
    assert sound.mics()[0] == (None, LAPTOP_MIC)
    assert Sound().speakers() == [(None, None)]  # nothing known: the default alone


def test_a_device_chosen_and_unplugged_is_kept_and_said() -> None:
    sound = Sound(PLUGGED, speaker="{gone}", mic=HEADSET_MIC.id)
    assert sound.speaker_missing and not sound.mic_missing
    assert not Sound(PLUGGED).speaker_missing  # the default is never missing


def test_the_level_reads_as_a_meter_does() -> None:
    assert level_of(None) is None
    assert level_of(0.0) == 0.0
    assert level_of(1.0) == 1.0
    assert level_of(0.001) == pytest.approx(0.0)  # -60 dB: the floor
    assert level_of(0.0316) == pytest.approx(0.5, abs=0.01)  # -30 dB: half
    assert level_of(2.0) == 1.0  # clipped


def test_the_view_asks_only_for_changes() -> None:
    commands = Commands()
    view = view_with(Sound(PLUGGED, speaker=HEADSET.id), commands)
    view.set_speaker(HEADSET.id)
    view.set_my_speech(False)
    assert commands.calls == []
    view.set_speaker(None)
    view.set_mic(HEADSET_MIC.id)
    view.set_my_speech(True)
    assert commands.calls == [
        ("speaker", None),
        ("mic", HEADSET_MIC.id),
        ("my_speech", True),
    ]


def test_the_devices_are_looked_at_again() -> None:
    commands = Commands(SoundDevices())
    view = view_with(Sound(), commands)
    commands.devices = PLUGGED  # a headset plugged in
    view.look_again()
    assert view.value.devices == PLUGGED


def test_the_level_is_read_only_while_what_i_say_is_captioned() -> None:
    commands = Commands()
    commands.peak = 1.0
    view = view_with(Sound(PLUGGED), commands)
    view.read_level()
    assert view.value.level is None  # the mic isn't captioned: never asked
    view.set_my_speech(True)
    view.read_level()
    assert view.value.level == 1.0


def test_the_buffers_peak_is_its_newest_tenth_of_a_second() -> None:
    buffer = AudioBuffer()
    assert buffer.peak() is None
    loud = np.full(16000, 0.5, dtype=np.float32)
    quiet = np.full(1600, 0.01, dtype=np.float32)
    buffer.append(0.0, loud)
    buffer.append(1.0, quiet)
    assert buffer.peak() == pytest.approx(0.01)  # the loud second is older
    assert buffer.peak(0.2) == pytest.approx(0.5)


# -- the settings, and what's captured -----------------------------------------------


def test_the_devices_are_saved_by_id_and_read_leniently() -> None:
    value = AppSettings(speaker_device=HEADSET.id, mic_device=None)
    stored = value.to_stored()
    assert stored["speaker_device"] == HEADSET.id
    assert AppSettings.from_stored(stored) == value
    assert AppSettings.from_stored({"mic_device": 3}).mic_device is None
    assert AppSettings().speaker_device is None and AppSettings().mic_device is None


def _sources(pipeline: FakePipeline, apps: AppList | None = None) -> Sources:
    """Sources whose system and mic captures name the device the settings
    chose when they start - as `main` makes them."""
    return Sources(
        pipeline,  # type: ignore[arg-type]
        apps if apps is not None else ChangingAppList(),
        True,
        lambda pid, name: FakeCapture(f"app {pid}"),
        lambda device: FakeCapture(f"system {device}"),
        lambda device: FakeCapture(f"mic {device}"),
        everything_else_capture=lambda pid: FakeCapture(f"all but {pid}"),
    )


def test_choosing_another_device_restarts_what_captures_it() -> None:
    pipeline = FakePipeline()
    settings = [AppSettings(whole_system=True, caption_mic=True)]
    sources = _sources(pipeline)
    sources.follow(settings[-1])
    assert pipeline.calls == [
        "system:system:system None:False",
        "mic:mic:mic None:True",
    ]
    pipeline.calls.clear()
    settings.append(
        AppSettings(whole_system=True, caption_mic=True, mic_device="{in-2}")
    )
    sources.follow(settings[-1])
    assert pipeline.calls == ["remove:mic", "mic:mic:mic {in-2}:True"]
    pipeline.calls.clear()
    settings.append(
        AppSettings(
            whole_system=True,
            caption_mic=True,
            mic_device="{in-2}",
            speaker_device="{out-2}",
        )
    )
    sources.follow(settings[-1])
    # the mic's check listens to the same speakers: it restarts too
    assert pipeline.calls == [
        "remove:system",
        "remove:mic",
        "system:system:system {out-2}:False",
        "mic:mic:mic {in-2}:True",
    ]


def test_everything_else_changes_speakers_only_while_the_app_is_closed() -> None:
    pipeline = FakePipeline()
    apps = ChangingAppList()
    sources = _sources(pipeline, apps)
    value = AppSettings(whole_system=False, apps=("Chat App",), everything_else=True)
    sources.follow(value)
    assert pipeline.calls == ["everything_else:system:system None:False"]

    pipeline.calls.clear()
    value = replace(value, speaker_device="{out-2}")
    sources.follow(value)
    assert pipeline.calls == [
        "remove:everything_else",
        "everything_else:system:system {out-2}:False",
    ]

    apps.apps.append(PlayingApp(30, "Chat App", True, SourceCategory.CALL))
    sources.follow(value)
    assert "everything_else:system:all but 30:False" in pipeline.calls
    pipeline.calls.clear()
    value = replace(value, speaker_device="{out-3}")
    sources.follow(value)
    assert not pipeline.calls

    apps.apps.clear()
    sources.follow(value)
    assert pipeline.calls[-1] == "everything_else:system:system {out-3}:False"


def test_the_mics_peak_is_there_only_while_it_is_captured() -> None:
    pipeline = FakePipeline()
    settings = [AppSettings(whole_system=True)]
    sources = _sources(pipeline)
    sources.follow(settings[-1])
    assert sources.mic_peak() is None
    settings.append(AppSettings(whole_system=True, caption_mic=True))
    sources.follow(settings[-1])
    assert sources.mic_peak() is None  # captured, nothing heard yet
    pipeline.buffers["mic"].append(0.0, np.full(1600, 0.25, dtype=np.float32))
    assert sources.mic_peak() == pytest.approx(0.25)


# -- the cards -----------------------------------------------------------------------


def card_of(view: SoundView, qapp: QApplication) -> SoundCard:
    card = SoundCard(view)
    MADE.append(card)
    card.resize(560, 400)
    card.show()
    qapp.processEvents()
    return card


def test_the_devices_are_listed_once_the_card_is_shown_not_while(
    qapp: QApplication,
) -> None:
    """Home is the first page: listing Windows' devices (4-10 ms) and filling
    both lists in the card's show held the start's first paint back
    (polyglotic-hq 400). They're listed straight after, once."""
    commands = Commands()
    listed: list[SoundDevices] = []

    def counted(found: Callable[[SoundDevices], None]) -> None:
        listed.append(commands.devices)
        found(commands.devices)

    commands.look_for_devices = counted  # type: ignore[method-assign]
    view = view_with(Sound(), commands)
    card = SoundCard(view)
    MADE.append(card)
    card.resize(560, 400)
    card.show()
    assert listed == [] and card.speakers.count() == 1  # Windows' default only
    qapp.processEvents()
    assert len(listed) == 1 and card.speakers.count() == 3
    card.hide()
    card.show()
    qapp.processEvents()
    assert len(listed) == 1  # after that, as a list is opened


def test_the_card_lists_the_devices_and_chooses_one(qapp: QApplication) -> None:
    commands = Commands()
    view = view_with(Sound(), commands)
    card = card_of(view, qapp)  # shown: the devices looked at
    names = [card.speakers.itemText(n) for n in range(card.speakers.count())]
    assert names == [
        pc_or_mac("This PC's", "This Mac's") + " default (Speakers (Realtek Audio))",
        "Headphones (USB Headset)",
        "Speakers (Realtek Audio)",
    ]
    card.speakers.activated.emit(1)
    assert commands.calls == [("speaker", HEADSET.id)]
    assert card.speakers.currentIndex() == 1
    card.mics.activated.emit(2)
    assert view.value.mic == LAPTOP_MIC.id


def test_an_unplugged_choice_says_the_default_is_used(qapp: QApplication) -> None:
    card = card_of(view_with(Sound(PLUGGED, mic="{gone}")), qapp)
    assert card.mics.currentIndex() == 0
    assert card.mics.currentText() == pc_or_mac(
        "Not plugged in - this PC's default is used",
        "Not plugged in - this Mac's default is used",
    )


def test_what_you_hear_and_what_you_say_are_told_apart(qapp: QApplication) -> None:
    card = card_of(view_with(Sound(PLUGGED)), qapp)
    words = card.speakers_row.detail.text()
    assert pc_or_mac("Everything the PC plays", "Everything the Mac plays") in words
    assert "Apps you add" in words
    assert card.speakers.accessibleName() == "Speakers"
    assert card.mics.accessibleName() == "Microphone"
    assert card.my_speech.switch.text() == "Show my speech in every window"
    assert (
        "sent for your captions only while this is on" in card.my_speech.detail.text()
    )


def test_the_meter_reads_only_while_what_i_say_is_captioned(qapp: QApplication) -> None:
    commands = Commands()
    commands.peak = 0.0316
    view = view_with(Sound(PLUGGED), commands)
    card = card_of(view, qapp)
    assert not card.levels.isActive() and card.meter.level is None
    card.my_speech.switch.click()
    assert commands.calls == [("my_speech", True)]
    assert card.levels.isActive()
    view.read_level()
    assert card.meter.level == pytest.approx(0.5, abs=0.01)
    card.hide()
    assert not card.levels.isActive()  # no timer on a page no one sees


# -- as `main` wires it --------------------------------------------------------------


def test_the_hub_saves_the_choices_and_captions_what_i_say(qapp: QApplication) -> None:
    built = Built(MemorySettingsStore({"apps": ["Chat.exe"]}))
    try:
        hub = built.hub
        hub.list_devices = lambda: PLUGGED
        assert hub.home.sound is not None  # Home's; Settings has no Sound card
        hub.sound.look_again()
        hub.sound.set_mic(HEADSET_MIC.id)
        hub.sound.set_speaker(HEADSET.id)
        value = built.desktop.settings.value
        assert (value.mic_device, value.speaker_device) == (HEADSET_MIC.id, HEADSET.id)
        assert hub.sound.value.mic == HEADSET_MIC.id  # followed back
        hub.sound.set_my_speech(True)
        assert built.desktop.caption_mic.isChecked()
        hub.sound.set_mic(None)  # back to Windows' default
        assert built.desktop.settings.value.mic_device is None
    finally:
        built.close()


def _list_devices(qapp: QApplication) -> float:
    """Polyglotic-hq 563 (523's sweep): a Mac's Core Audio took 1.9 s to
    list its devices, and the interface froze while Settings' Speakers list
    opened. The list is made on a thread of its own; the card shows it when
    it's made."""
    built = Built(MemorySettingsStore({"apps": ["Chat.exe"]}))
    gate = threading.Event()

    def slow() -> SoundDevices:
        gate.wait(10)
        return PLUGGED

    try:
        hub = built.hub
        hub.list_devices = slow
        began = time.monotonic()
        hub.sound.look_again()
        hub.sound.look_again()  # opened again meanwhile: the same listing
        elapsed = time.monotonic() - began
        assert hub.sound.value.devices == SoundDevices()  # not listed yet
        gate.set()
        deadline = time.monotonic() + 5
        while hub.sound.value.devices != PLUGGED:
            assert time.monotonic() < deadline, "never listed"
            QTest.qWait(10)
        # a quick one (Windows': 4-10 ms) is there at once, as before
        hub.list_devices = lambda: SoundDevices((SPEAKERS,), (), SPEAKERS.id)
        hub.sound.look_again()
        assert hub.sound.value.devices.speakers == (SPEAKERS,)
    finally:
        gate.set()
        built.close()
    return elapsed


def test_the_card_updates_when_the_listing_finishes(qapp: QApplication) -> None:
    _list_devices(qapp)


@pytest.mark.timing
def test_a_slow_listing_never_holds_the_interface(qapp: QApplication) -> None:
    elapsed = _list_devices(qapp)
    if not budgets_not_judged():
        assert elapsed < 0.5


def test_a_device_plugged_in_later_is_in_the_list_when_it_opens(
    qapp: QApplication,
) -> None:
    commands = Commands(SoundDevices((SPEAKERS,), (LAPTOP_MIC,), SPEAKERS.id))
    card = card_of(view_with(Sound(), commands), qapp)
    assert card.mics.count() == 2
    commands.devices = PLUGGED  # a headset plugged in
    QTest.mouseClick(card.mics, Qt.MouseButton.LeftButton)
    card.mics.hidePopup()
    assert card.mics.count() == 3


def test_long_device_names_elide_without_clipping_and_keep_a_tooltip(
    qapp: QApplication,
) -> None:
    """Narrow Sound cards elide long speaker and mic names inside their combos
    instead of clipping them past the edit field, while keeping the full name
    in the combo's text and tooltip."""
    from tools.ui_lab import checks

    from polyglotic_desktop.ui_next import style

    long_speakers = SoundDevice(
        "{out-long}", "Speakers (High Definition USB Audio Interface Studio)"
    )
    long_mic = SoundDevice(
        "{in-long}", "Microphone Array (Realtek High Definition Audio)"
    )
    devices = SoundDevices(
        (HEADSET, long_speakers),
        (HEADSET_MIC, long_mic),
        long_speakers.id,
        long_mic.id,
    )
    card = SoundCard(view_with(Sound(devices), Commands(devices)))
    MADE.append(card)
    card.setStyleSheet(style.stylesheet(style.current()))
    card.resize(320, 400)
    card.show()
    qapp.processEvents()
    inspected = checks.inspect(
        "ui_next.w4_everything",
        card,
        lambda widget: widget.grab().toImage(),
        windows=[card],
    )
    clipped = [
        f"{finding.where}: {finding.detail}"
        for finding in inspected.findings
        if finding.check == "clipped_text" and not finding.waived
    ]
    assert clipped == []
    assert long_speakers.name in card.speakers.currentText()
    assert long_mic.name in card.mics.currentText()
    assert card.speakers.toolTip() == card.speakers.currentText()
    assert card.mics.toolTip() == card.mics.currentText()
    card.mics.setCurrentIndex(1)
    assert card.mics.toolTip() == HEADSET_MIC.name


def test_every_window_switch_matches_picker_marks_and_summary(
    qapp: QApplication,
) -> None:
    """With three captioned apps, enabling my speech on one leaves 'Show my
    speech in every window' off; turning that switch on enables every row and
    lists every window in the summary."""
    built = Built(
        MemorySettingsStore(
            {
                "apps": ["Discord", "Video Player", "Web Browser"],
                "whole_system": False,
            }
        )
    )
    try:
        hub = built.hub
        built.windows.set_captioned(
            [
                (name, SourceId(f"app-{name}"))
                for name in ("Discord", "Video Player", "Web Browser")
            ]
        )
        hub.follow()
        assert hub.home.sound is not None
        switch = hub.home.sound.my_speech.switch
        picker = hub.home.picker_card

        built.windows.windows["Discord"].set_show_mic(True)
        qapp.processEvents()
        assert not switch.isChecked()
        assert hub.sound.value.capturing_mic
        assert [row.key for row in hub.picker.value.captioned if row.show_mic] == [
            "Discord"
        ]
        assert picker.rows["Discord"].mic.isChecked()
        assert not picker.rows["Video Player"].mic.isChecked()
        assert not picker.rows["Web Browser"].mic.isChecked()
        assert "shown in Discord." in picker.speech.text()

        switch.click()
        qapp.processEvents()
        assert switch.isChecked()
        assert all(w.choices.show_mic for w in built.windows.windows.values())
        assert all(row.mic.isChecked() for row in picker.rows.values())
        for name in ("Discord", "Video Player", "Web Browser"):
            assert name in picker.speech.text()

        hub.picker.set_show_mic("Video Player", False)
        qapp.processEvents()
        assert not switch.isChecked()
        assert hub.sound.value.capturing_mic
        assert picker.rows["Discord"].mic.isChecked()
        assert not picker.rows["Video Player"].mic.isChecked()
        assert picker.rows["Web Browser"].mic.isChecked()
        assert "Video Player" not in picker.speech.text()
    finally:
        built.close()


def test_sound_card_hides_idle_meter_and_elides_popup_without_horizontal_scrollbar(
    qapp: QApplication,
) -> None:
    """2910 nit 3: Sound hides the idle mic meter bar and elides popup rows instead
    of showing horizontal scrollbars."""
    commands = Commands()
    view = view_with(Sound(PLUGGED), commands)
    card = card_of(view, qapp)
    assert not card.meter.isVisibleTo(card)
    for box in (card.speakers, card.mics):
        popup = box.view()
        assert (
            popup.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        assert popup.textElideMode() == Qt.TextElideMode.ElideRight
    card.my_speech.switch.click()
    assert card.meter.isVisibleTo(card)
