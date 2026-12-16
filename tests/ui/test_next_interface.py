"""The new interface wired by `main` (decisions 0031 and 0032; polyglotic-hq
projects 112 and 132): the caption windows and the main window (`Hub`) in
step with the app's commands, state, tray and settings. Made-up apps and
captions only, offscreen."""

from collections.abc import Iterator
from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
from tests.ui.fakes import Built, FakeAppList, MemorySettingsStore, RecordingTray
from tests.ui_next.made_up import finished_updates

from polyglotic_desktop import os_words
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.listening.captions import (
    Language,
)
from polyglotic_desktop.core.listening.sources import MIC, WHOLE_SYSTEM, SourceId
from polyglotic_desktop.main import (
    Hub,
    Panels,
    QtListener,
    adding_app,
    caption_look,
    captioned_apps,
    languages_settings,
    listening_settings,
    look_settings,
    picker_of,
    plan_sources,
    renaming,
    second_languages_changes,
    session_languages,
    stop_captioning,
    wire_caption_windows,
)
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.panels import ReadingLinesPanel
from polyglotic_desktop.ui_next.toast import current_toast, toast_text
from polyglotic_desktop.ui_next.views.caption_window import STORED_KEY, CaptionLook
from polyglotic_desktop.ui_next.views.home import AppStatus
from polyglotic_desktop.ui_next.views.placement import Rect

APP_1, APP_2 = SourceId("app-1"), SourceId("app-2")
EN, ZH, JA = Language("en"), Language("zh"), Language("ja")


def ids(name: str) -> SourceId:
    return SourceId(
        f"app-{['Chat App', 'Video Player', 'Web Browser', 'Game'].index(name) + 1}"
    )


def test_each_windows_language_is_its_sources_own() -> None:
    value = AppSettings(targets=("en",))
    chosen = listening_settings(value, {APP_1: (ZH,), APP_2: (), MIC: (ZH,)})
    assert chosen.targets == (ZH,)  # all of the windows' languages together
    assert chosen.targets_of(APP_1) == (ZH,)
    assert chosen.targets_of(APP_2) == ()  # Original only: not translated


def test_every_window_original_only_keeps_todays_targets_for_an_older_server() -> None:
    chosen = listening_settings(AppSettings(targets=("ja",)), {APP_1: ()})
    assert chosen.targets == (JA,) and chosen.targets_of(APP_1) == ()


def test_each_windows_spoken_language_is_its_sources_own() -> None:
    """The session's is the one every window names - what a server from
    before 2026-11-09 hears every source as - or Detect when they differ
    (263)."""
    value = AppSettings(spoken_language="en")
    agreed = listening_settings(value, {APP_1: (EN,)}, {APP_1: ZH, MIC: ZH})
    assert agreed.spoken_language == ZH and agreed.spoken_language_of(APP_1) == ZH
    differ = listening_settings(value, {APP_1: (EN,)}, {APP_1: ZH, APP_2: None})
    assert differ.spoken_language is None  # Detect
    assert differ.spoken_language_of(APP_1) == ZH
    assert listening_settings(value).spoken_language == EN  # no windows: today's


def test_a_windows_second_language_is_kept_by_language() -> None:
    """Kept by language; English, every language's but English's own
    by default, isn't kept as a choice, and none is (polyglotic-hq 555)."""
    value = AppSettings(second_languages={"fr": "zh"})
    assert second_languages_changes(value, {"en": "zh"}) == {
        "second_languages": {"fr": "zh", "en": "zh"},
        "no_second_language": (),
    }
    for none in ("", "fr"):
        assert second_languages_changes(value, {"fr": none}) == {
            "second_languages": {},
            "no_second_language": ("fr",),
        }
    assert second_languages_changes(value, {"fr": "en"}) == {
        "second_languages": {},
        "no_second_language": (),
    }
    assert second_languages_changes(AppSettings(), {"en": ""}) == {
        "second_languages": {},
        "no_second_language": (),
    }


def test_without_the_switch_the_settings_are_todays() -> None:
    chosen = listening_settings(AppSettings(targets=("en", "zh"), dictation=False))
    assert chosen.targets == (EN, ZH) and dict(chosen.source_targets) == {}


def test_a_window_for_each_of_the_first_three_apps_picked() -> None:
    apps = ("Chat App", "Video Player", "Web Browser", "Game")
    value = AppSettings(whole_system=False, apps=apps)
    assert [key for key, _ in captioned_apps(value, True, ids)] == list(apps[:3])
    playing = [
        PlayingApp(pid, name, True, SourceCategory.OTHER)
        for pid, name in enumerate(apps, start=1)
    ]
    plan = plan_sources(value, playing, per_app=True)
    assert (
        tuple(name for _, name, _ in plan.apps) == apps[:3]
    )  # a 4th isn't captured either
    assert captioned_apps(AppSettings(whole_system=False), True, ids) == []
    whole = captioned_apps(AppSettings(whole_system=True), True, ids)
    assert whole == [("system", WHOLE_SYSTEM)]
    windows_10 = captioned_apps(value, False, ids)  # no per-app capture
    assert windows_10 == [("system", WHOLE_SYSTEM)]


def test_a_windows_close_unticks_its_app() -> None:
    value = AppSettings(whole_system=False, apps=("Chat App", "Game"))
    assert stop_captioning(value, "Game") == {"apps": ("Chat App",)}
    assert stop_captioning(value, "system") == {"whole_system": False, "apps": ()}


def test_the_windows_look_is_todays_captions_settings() -> None:
    """The live choices are read; the retired look (opacity, fade) is the
    fresh look's whatever the file holds (decision 0306)."""
    look = caption_look(AppSettings(opacity=0.5, fade_after=30.0, caption_contrast=20))
    assert (look.opacity, look.fade_after) == (CaptionLook().opacity, None)
    assert (look.preview, look.contrast) == (False, 20)  # Instant only (#325)


@pytest.fixture
def switched(
    qapp: QApplication, profile_store: MemorySettingsStore
) -> Iterator[tuple[DesktopApp, CaptionWindows]]:
    store = profile_store
    store.values.update({"apps": ["Web Browser"], "targets": ["en"]})
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(store, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    sent: list[bool] = []
    wire_caption_windows(windows, desktop, lambda: sent.append(True))
    windows.set_captioned([("Web Browser", APP_1)])
    yield desktop, windows
    windows.close()
    desktop.close()


def test_captions_reach_the_window(
    switched: tuple[DesktopApp, CaptionWindows],
) -> None:
    desktop, windows = switched
    desktop.feed.apply(finished_updates(1, source=APP_1)[0])
    assert len(windows.windows["Web Browser"].view.lines) == 1


def test_a_window_takes_its_apps_name_once_its_source_is_found(
    switched: tuple[DesktopApp, CaptionWindows],
) -> None:
    """At every start the caption windows open before capture finds the
    apps: a window called its app by its file name ("vlc.exe" - its strip,
    its title, "Stop captioning vlc.exe") while Home said "VLC", until a
    setting changed (polyglotic-hq 141)."""
    desktop, windows = switched
    window = windows.windows["Web Browser"]
    assert window.label.name == "Web Browser"  # the key, before the source is known
    desktop.set_app_sources({APP_1: ("Web Browser", "Browser")})
    assert window.label.name == window.tag.label.name == "Browser"
    assert window.windowTitle() == "Browser captions"
    assert window.controls["stop"].text() == "Stop captioning Browser"


def test_a_windows_lines_already_in_its_language_are_saved_for_every_window(
    switched: tuple[DesktopApp, CaptionWindows],
) -> None:
    desktop, windows = switched
    window = windows.windows["Web Browser"]
    window.set_second("zh")
    assert desktop.settings.value.preset_second_languages == {"en": "zh"}
    assert desktop.settings.value.second_language_of("en") == "zh"
    windows.set_second_languages({EN: ZH})  # as `follow_settings` hands it back
    window.set_second("")
    assert desktop.settings.value.preset_second_languages == {"en": ""}
    assert desktop.settings.value.second_language_of("en") is None


def test_a_listening_sessions_server_says_whether_windows_spoken_languages_count(
    switched: tuple[DesktopApp, CaptionWindows], qapp: QApplication
) -> None:
    from polyglotic_desktop.connection.session import SessionState, Status

    desktop, windows = switched
    listener = QtListener(desktop, None)
    listener.spoken_per_source.connect(windows.set_spoken_per_source)
    listener.status_changed(Status(SessionState.WAITING))  # no `welcome`: unsaid
    qapp.processEvents()
    assert windows.spoken_per_source is None
    listener.status_changed(Status(SessionState.LISTENING, source_fields=()))
    qapp.processEvents()
    assert windows.spoken_per_source is False  # a server from before 2026-11-09
    fields = ("targets", "spoken_language")
    listener.status_changed(Status(SessionState.LISTENING, source_fields=fields))
    qapp.processEvents()
    assert windows.spoken_per_source is True


def test_homes_spoken_language_is_every_windows(
    switched: tuple[DesktopApp, CaptionWindows],
) -> None:
    """Settings > Captions > Speech's Spoken language sets each window's own
    (263)."""
    desktop, windows = switched
    panels = Panels(desktop.settings, windows)
    panels.languages.set_spoken("yue")
    assert windows.spoken_languages() == {APP_1: Language("yue")}
    assert desktop.settings.value.spoken_language == "yue"
    windows.windows["Web Browser"].set_spoken_language("en")
    panels.languages.set_traditional(True)  # another row: the windows kept
    assert windows.spoken_languages() == {APP_1: EN}


def test_my_speech_in_a_window_is_todays_caption_my_own_speech(
    switched: tuple[DesktopApp, CaptionWindows],
) -> None:
    desktop, windows = switched
    window = windows.windows["Web Browser"]
    window.set_show_mic(True)
    assert desktop.caption_mic.isChecked() and desktop.settings.value.caption_mic
    desktop.caption_mic.setChecked(False)  # the tray: off everywhere
    assert not window.choices.show_mic and not desktop.settings.value.caption_mic


def test_the_windows_buttons_use_the_apps_commands(
    switched: tuple[DesktopApp, CaptionWindows],
) -> None:
    desktop, windows = switched
    window = windows.windows["Web Browser"]
    assert not hasattr(window, "timing_wanted")  # Instant only (DECISIONS #325)
    assert not hasattr(desktop.settings.value, "caption_mode")
    desktop.pause.setChecked(True)
    window._tick()
    assert window.notice.text() == "Paused"
    window.buttons["lock"].click()  # (it then says how to unlock, for a moment)
    assert desktop.lock_windows.isChecked() and window.locked
    window.buttons["stop"].click()
    assert desktop.settings.value.apps == ()


def test_the_sessions_state_shows_on_the_windows_notice_line(
    switched: tuple[DesktopApp, CaptionWindows],
) -> None:
    desktop, windows = switched
    desktop.set_connection(ConnectionState.WAITING, 5.0)
    window = windows.windows["Web Browser"]
    window._tick()
    assert window.notice.text().startswith("Reconnecting - trying again in")
    desktop.set_connection(ConnectionState.SERVER_BUSY, 24.0)  # 203's item 4
    window._tick()
    assert window.notice.text() == "Polyglotic is busy - trying again soon"


def test_todays_settings_keep_the_windows_own_setting(
    switched: tuple[DesktopApp, CaptionWindows],
    profile_store: MemorySettingsStore,
) -> None:
    """Both save into one file: today's settings keep the key the windows
    saved after today's were read."""
    desktop, windows = switched
    windows.windows["Web Browser"].set_language("ja")
    windows.save_now()
    desktop.settings.update(opacity=0.4)
    store = profile_store
    assert STORED_KEY in store.values and store.values["opacity"] == 0.4


def settings_from(changes: dict[str, object]) -> AppSettings:
    return replace(AppSettings(), **changes)  # type: ignore[arg-type]


def test_the_panels_values_are_todays_settings() -> None:
    value = AppSettings.from_stored(
        {
            "learning": "zh",
            "spoken_language": "yue",
            "second_languages": {"en": "zh"},
            "spelling_hints": ["Caleb"],
            "opacity": 0.4,
            "word_links": "hover",
        }
    )
    languages = session_languages(value, ["en", "ja"])
    assert languages.in_use == ("en", "ja") and languages.live_updates
    assert not hasattr(languages, "spelling_hints")  # retired (1663 U4): not shown
    changes = languages_settings(value, languages)
    assert "spelling_hints" not in changes  # nor written: the file keeps them
    assert settings_from(changes) == AppSettings(
        spoken_language="yue",
        second_languages={"en": "zh"},
    )
    look = caption_look(value)
    back = settings_from(look_settings(look))
    assert caption_look(back) == look
    assert back.word_links == "hover"
    # retired with the Look editors (decision 0306): the window draws the
    # frozen look, and the file's values are left where they are
    assert (look.opacity, look.font) == (CaptionLook().opacity, CaptionLook().font)
    assert "opacity" not in look_settings(look)
    assert "caption_font" not in look_settings(look)


def test_a_panel_change_is_saved_and_the_windows_follow(
    switched: tuple[DesktopApp, CaptionWindows],
) -> None:
    desktop, windows = switched
    panels = Panels(desktop.settings, windows)
    window = windows.windows["Web Browser"]
    windows.set_look(caption_look(desktop.settings.value))
    desktop.settings.changed.connect(
        lambda: windows.set_look(caption_look(desktop.settings.value))
    )
    panels.look.set_contrast(30)  # Settings' Caption contrast row
    assert windows.look.contrast == window.look.contrast == 30
    window.opacity_wanted.emit(0.75)  # the window's own cog
    assert window.look.opacity == 0.75
    assert panels.look_waiting and desktop.settings.value.caption_contrast != 30
    panels.save_look()
    assert desktop.settings.value.caption_contrast == 30
    assert window.look.opacity == 0.75
    assert not hasattr(panels, "timing")  # Instant only (DECISIONS #325)
    panels.languages.set_spoken("zh")
    assert desktop.settings.value.spoken_language == "zh"
    assert panels.languages.value.in_use == ("en",)  # the window's language
    window.set_language("ja")
    assert panels.languages.value.in_use == ("ja",)
    assert window.look.opacity == 0.75  # unrelated saves preserve the cog choice
    desktop.settings.update(caption_contrast=50)  # another explicit global change
    assert panels.look.value.contrast == window.look.contrast == 50
    assert window.look.opacity == 0.75


def test_a_look_choice_survives_restart_while_reading_lines_follow_default(
    switched: tuple[DesktopApp, CaptionWindows],
) -> None:
    desktop, windows = switched
    panels = Panels(desktop.settings, windows)

    panels.look.set_contrast(40)
    panels.save_look()
    restarted = AppSettings.from_stored(desktop.settings.value.to_stored())

    assert restarted.caption_contrast == 40
    assert "caption_contrast" in restarted.changed
    assert "reading_lines" not in restarted.changed
    assert restarted.reading_lines == AppSettings().reading_lines


@pytest.mark.parametrize("started_explicit", [False, True])
def test_a_reading_line_off_on_pair_preserves_how_the_list_started(
    switched: tuple[DesktopApp, CaptionWindows], started_explicit: bool
) -> None:
    """Two settled panel saves don't turn an implicit default into a choice."""
    desktop, windows = switched
    panels = Panels(desktop.settings, windows)
    initial = panels.look.value.reading_lines
    if started_explicit:
        desktop.settings.update(reading_lines=initial)
    panel = ReadingLinesPanel(panels.look, notes=True)

    panel.chinese.setChecked(False)
    panels.save_look()
    changed = AppSettings.from_stored(desktop.settings.value.to_stored())
    assert "zh" not in changed.reading_lines
    assert "reading_lines" in changed.changed

    # An unrelated save can refresh every panel between the two settled
    # switch changes without changing what the reading-lines choice began as.
    desktop.settings.update(opacity=0.95)

    panel.chinese.setChecked(True)
    panels.save_look()
    restarted = AppSettings.from_stored(desktop.settings.value.to_stored())
    assert restarted.reading_lines == (() if not started_explicit else initial)
    assert ("reading_lines" in restarted.changed) is started_explicit

    desktop.settings.update(interface_language="zh_CN")
    after_language_change = caption_look(desktop.settings.value, panels.in_use())
    assert ("zh" in after_language_change.reading_lines) is started_explicit


def test_a_reading_line_choice_left_changed_survives_restart(
    switched: tuple[DesktopApp, CaptionWindows],
) -> None:
    desktop, windows = switched
    panels = Panels(desktop.settings, windows)
    panel = ReadingLinesPanel(panels.look, notes=True)

    panel.chinese.setChecked(False)
    panels.save_look()

    restarted = AppSettings.from_stored(desktop.settings.value.to_stored())
    assert "zh" not in restarted.reading_lines
    assert "reading_lines" in restarted.changed


def test_all_caption_settings_opens_the_main_window_on_readings_and_links(
    qapp: QApplication,
) -> None:
    """The Caption shortcut opens Word links in ordinary Settings."""
    built = Built()
    try:
        hub = built.hub
        hub.window.go_to("words")
        hub.settings.show_section("app_language")
        built.windows.set_captioned([("Web Browser", APP_1)])
        window = built.windows.windows["Web Browser"]
        window.hovered = True
        window._show_band(True)
        window.buttons["settings"].click()
        popover = window.popover
        assert popover is not None
        row = popover.rows["all_settings"]
        assert isinstance(row, QPushButton)
        row.click()
        assert hub.window.isVisible() and hub.window.current == "settings"
        assert (
            hub.settings.rows_box.isVisible() and not hub.settings.details.isVisible()
        )
        assert hub.settings.word_links.isVisible()
        assert hub.settings.word_links.coverage.isVisible()
        assert hub.settings.word_links.word_links.isVisible()
    finally:
        built.close()


@pytest.mark.parametrize("entry", ["count", "toast"])
def test_saved_entry_selects_newest_in_viewport(qapp: QApplication, entry: str) -> None:
    """Every caption-window destination opens Words on the latest save.

    The deliberately short window and oldest-first choice put that save below
    the fold.  The test only presses learner-facing controls to open Words;
    selection and scrolling remain the application's responsibility.
    """
    built = Built(
        MemorySettingsStore({"apps": ["Web Browser"]}),
        tools=True,
        caption_learning=True,
    )
    wire_caption_windows(built.windows, built.desktop, lambda: None)
    built.windows.set_captioned([("Web Browser", APP_1)])
    window = built.windows.windows["Web Browser"]
    hub = built.hub
    page = hub.words
    assert page is not None and built.desktop.tools is not None
    vocabulary = built.desktop.tools.vocabulary
    for number in range(27):
        vocabulary.save_sentence(
            (SentencePart(f"Public sentence {number}", "", (), "Video Player"),),
            f"Public sentence {number}",
            "",
            "en",
        )
        vocabulary._clock.advance(seconds=1)  # type: ignore[attr-defined]

    hub.show(picker=False)
    hub.window.resize(900, 420)
    hub.window.go_to("settings")
    card = page.sentences
    card.sort.setCurrentIndex(card.sort.findData("oldest"))
    qapp.processEvents()

    def click_entry() -> None:
        if entry == "count":
            # 1673: Saved left the bar for its menu; Transcript took its place
            window.controls["saved_sentences"].trigger()
        else:
            toast = current_toast()
            assert toast is not None
            QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        qapp.processEvents()

    # The toast route is created by the actual caption Save command.  Its
    # save is also the latest of the initial long list.
    built.desktop.feed.apply(finished_updates(1, source=APP_1)[0])
    assert window.view.lines and window.save_line(window.view.lines[-1].key)
    initial_newest = vocabulary.sentences[0].id
    click_entry()

    def assert_newest_visible(sentence_id: str) -> None:
        selected = card.selected_sentences()
        assert [sentence.id for sentence in selected] == [sentence_id]
        row = next(row for row in card._row_list if row.sentence_id == sentence_id)
        top = row.mapTo(page.viewport(), row.rect().topLeft()).y()
        bottom = row.mapTo(page.viewport(), row.rect().bottomLeft()).y()
        assert top >= 0 and bottom < page.viewport().height()

    assert_newest_visible(initial_newest)

    # A save made while Words is open must become the destination on the
    # next real click too; no test-side select or ensure-visible call helps it.
    built.desktop.feed.apply(finished_updates(1, source=APP_1, start=1)[0])
    assert window.save_line(window.view.lines[-1].key)
    latest = vocabulary.sentences[0].id
    assert latest != initial_newest
    click_entry()
    assert_newest_visible(latest)
    built.close()


def test_hover_save_toast_opens_the_newest_sentence_in_words(
    qapp: QApplication,
) -> None:
    """The caption Save toast reaches the live Words pane and fresh row."""
    built = Built(
        MemorySettingsStore({"apps": ["Web Browser"]}),
        tools=True,
        caption_learning=True,
    )
    wire_caption_windows(built.windows, built.desktop, lambda: None)
    built.windows.set_captioned([("Web Browser", APP_1)])
    window = built.windows.windows["Web Browser"]
    page = built.hub.words
    assert page is not None and built.desktop.tools is not None
    vocabulary = built.desktop.tools.vocabulary
    for number in range(24):
        vocabulary.save_sentence(
            (SentencePart(f"Earlier sentence {number}", "", (), "Video Player"),),
            f"Earlier sentence {number}",
            f"Earlier translation {number}",
            "en",
        )
        vocabulary._clock.advance(seconds=1)  # type: ignore[attr-defined]

    built.hub.show(picker=False)
    built.hub.window.resize(900, 420)
    card = page.sentences
    card.sort.setCurrentIndex(card.sort.findData("oldest"))
    window.controls["saved_sentences"].trigger()  # 1673: on the menu now
    qapp.processEvents()
    qapp.processEvents()
    # Put Words on an older row before returning to the caption window.
    oldest = card._row_list[0]
    QTest.mouseClick(oldest, Qt.MouseButton.LeftButton)
    assert [sentence.id for sentence in card.selected_sentences()] == [
        oldest.sentence_id
    ]
    built.hub.window.go_to("settings")

    built.desktop.feed.apply(finished_updates(1, source=APP_1, start=25)[0])
    window.show()
    window.canvas.repaint()
    qapp.processEvents()
    target, _, rect = window.canvas.placed[-1]
    caption = window.view.caption(target.key)
    translation_language = window.choices.target
    assert caption is not None and translation_language is not None
    QTest.mouseMove(window.canvas, rect.center().toPoint())
    qapp.processEvents()
    assert window.line_save_button.isVisible()
    QTest.mouseClick(window.line_save_button, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    if window.save_strip is not None and window.save_strip.isVisible():
        QTest.mouseClick(window.save_strip.save_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()

    newest = vocabulary.sentences[0]
    assert newest.original == caption.original
    assert newest.translation == caption.translation(translation_language)
    toast = current_toast()
    assert toast is not None
    assert toast_text() == "Saved — Open in Polyglotic"
    QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    qapp.processEvents()

    assert built.hub.window.current == "words"
    assert [sentence.id for sentence in card.selected_sentences()] == [newest.id]
    row = next(row for row in card._row_list if row.sentence_id == newest.id)
    top = row.mapTo(page.viewport(), row.rect().topLeft()).y()
    bottom = row.mapTo(page.viewport(), row.rect().bottomLeft()).y()
    assert top >= 0 and bottom < page.viewport().height()
    assert newest.original == caption.original
    assert newest.translation == caption.translation(translation_language)
    built.close()


def test_replaced_saved_selection_cancels_queued_scroll(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A queued reveal cannot act for a replaced row or closed Words surface."""
    built = Built(tools=True)
    page = built.hub.words
    assert page is not None and built.desktop.tools is not None
    vocabulary = built.desktop.tools.vocabulary
    for number in range(3):
        vocabulary.save_sentence(
            (SentencePart(f"Public sentence {number}", "", (), "Video Player"),),
            f"Public sentence {number}",
            "",
            "en",
        )
    card = page.sentences
    row = card.select_newest()
    assert row is not None
    reveals: list[object] = []
    monkeypatch.setattr(page, "ensureWidgetVisible", lambda *args: reveals.append(args))

    card.reveal_after_layout(page, row)
    card.sort.setCurrentIndex(card.sort.findData("oldest"))  # replaces every row
    built.hub.window.close()  # closes the surface before the queued dispatch
    qapp.processEvents()

    assert reveals == []
    built.close()


def test_the_pickers_rows_are_the_settings_and_the_windows(
    switched: tuple[DesktopApp, CaptionWindows],
) -> None:
    desktop, windows = switched
    windows.windows["Web Browser"].set_show_mic(True)
    found = FakeAppList().playing_apps()
    value = replace(desktop.settings.value, source_names={"Web Browser": "Docs"})
    picker = picker_of(value, found, True, windows, hidden=True)
    (row,) = picker.captioned
    assert (row.key, row.label, row.status) == (
        "Web Browser",
        "Docs",
        AppStatus.PLAYING,
    )
    assert row.show_mic and row.translate_into == "en" and picker.hidden
    assert [a.name for a in picker.available] == ["Video Player"]
    assert picker.you is not None and (picker.you.key, picker.you.label) == (
        "mic",
        "You",
    )
    whole = picker_of(AppSettings(whole_system=True), found, True, windows, False)
    assert [r.status for r in whole.captioned] == [AppStatus.EVERYTHING]


def test_adding_a_fourth_app_isnt_asked_for() -> None:
    three = AppSettings(whole_system=False, apps=("a", "b", "c"))
    assert adding_app(three, "d") is None and adding_app(three, "a") is None
    changes = adding_app(AppSettings(whole_system=False, apps=("a",)), "b")
    assert changes is not None
    assert changes["apps"] == ("a", "b") and changes["whole_system"] is False
    assert "b" in changes["source_colors"]  # type: ignore[operator]
    assert renaming(AppSettings(), "a", " Chat ", "App") == {
        "source_names": {"a": "Chat"}
    }
    named = AppSettings(source_names={"a": "Chat"})
    assert renaming(named, "a", "App", "App") == {"source_names": {}}


@pytest.fixture
def hub(
    switched: tuple[DesktopApp, CaptionWindows],
) -> Iterator[tuple[DesktopApp, CaptionWindows, Hub]]:
    desktop, windows = switched
    assert desktop.apps is not None
    built = Hub(desktop, windows, Panels(desktop.settings, windows), desktop.apps, True)
    yield desktop, windows, built
    built.window.keep_in_tray = False
    built.window.close()


def test_the_main_window_comes_when_the_tray_asks(
    hub: tuple[DesktopApp, CaptionWindows, Hub],
) -> None:
    desktop, _, built = hub
    pages = built.window.pages
    assert {"home", "account", "settings", "help"} <= set(pages)
    assert built.window.nav_buttons["help"].objectName() == "FootButton"
    built.window.go_to("account")
    desktop.show_window()  # the tray: something is chosen, so the page stays
    assert built.window.isVisible() and built.window.current == "account"
    built.window.hide()
    desktop.window_wanted.emit(False)  # on whatever page it shows
    assert built.window.isVisible() and built.window.current == "account"


@pytest.mark.parametrize(
    ("platform", "quit_instruction"),
    [
        pytest.param("win32", "Use the tray icon to quit.", id="windows"),
        pytest.param("darwin", "Use the menu bar icon to quit.", id="macos"),
        pytest.param("linux", "Use the panel icon to quit.", id="linux"),
    ],
)
def test_closing_the_main_window_hides_it_and_the_tray_says_so_once(
    monkeypatch: pytest.MonkeyPatch,
    hub: tuple[DesktopApp, CaptionWindows, Hub],
    platform: str,
    quit_instruction: str,
) -> None:
    desktop, _, built = hub
    desktop.tray = tray = RecordingTray()
    built.window.keep_in_tray = True  # as `main` sets it where there's a tray
    with monkeypatch.context() as platform_context:
        platform_context.setattr(os_words.sys, "platform", platform)
        built.window.show()
        built.window.close()
        assert not built.window.isVisible()  # hidden: the app runs on
        assert tray.messages == [("Polyglotic is still running", quit_instruction)]
        built.window.show()
        built.window.close()  # the second time: nothing more
        assert tray.messages == [("Polyglotic is still running", quit_instruction)]


def test_the_tray_says_the_state_home_shows(
    hub: tuple[DesktopApp, CaptionWindows, Hub],
) -> None:
    desktop, _, built = hub
    desktop.set_connection(ConnectionState.LISTENING)
    assert desktop.state_title == "Listening"
    desktop.pause.setChecked(True)
    assert desktop.state_title == built.home.state.title_label.text() == "Paused"
    desktop.pause.setChecked(False)


def test_home_follows_the_session_and_the_picker_acts(
    hub: tuple[DesktopApp, CaptionWindows, Hub],
) -> None:
    desktop, windows, built = hub
    desktop.set_connection(ConnectionState.LISTENING)
    assert built.home.state.title_label.text() == "Listening"
    assert "captions in English" in built.home.state.detail.text()
    desktop.set_minutes(12, 48)
    assert built.home.state.minutes.text() == "Minutes this month: 12 of 60"
    desktop.show_notice("server_restarting")
    assert built.home.state.notice.text().startswith(
        "Polyglotic's server is restarting"
    )
    built.picker.set_translate_into("Web Browser", "ja")
    assert windows.windows["Web Browser"].choices.translate_into == "ja"
    built.picker.add("Video Player")
    assert desktop.settings.value.apps == ("Web Browser", "Video Player")
    built.picker.remove("Web Browser")
    assert desktop.settings.value.apps == ("Video Player",)


def test_the_first_run_ends_on_home_picking_what_to_caption(
    qapp: QApplication,
) -> None:
    """DECISIONS.md #25 and 109's section 7: with nothing chosen - a
    learner who stopped everything; a new one captions everything the PC
    plays since 484 - the main window opens on Home with the picker - "Pick
    what to caption", nothing captured or shown until an app is ticked."""
    store = MemorySettingsStore({"targets": ["en"], "whole_system": False})
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(store, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    assert desktop.apps is not None
    built = Hub(desktop, windows, Panels(desktop.settings, windows), desktop.apps, True)
    try:
        built.window.go_to("words" if "words" in built.window.pages else "account")
        desktop.show_window()
        assert built.window.current == "home"
        assert built.home.state.title_label.text() == "Pick what to caption"
        assert not built.home.picker_card.nothing.isHidden()
        assert windows.windows == {} and not desktop.settings.value.source_chosen
    finally:
        built.window.keep_in_tray = False
        built.window.close()
        windows.close()
        desktop.close()


def test_signed_out_home_offers_sign_in_and_the_windows_go(
    hub: tuple[DesktopApp, CaptionWindows, Hub],
) -> None:
    desktop, windows, built = hub
    asked: list[bool] = []
    built.account.sign_in.triggered.connect(lambda: asked.append(True))
    desktop.set_connection(ConnectionState.SIGN_IN_NEEDED)
    state = built.home.state
    assert state.title_label.text() == "Not signed in"
    assert state.detail.text() == "sign in with your email to listen"
    state.sign_in.click()
    assert asked == [True]
    window = windows.windows["Web Browser"]
    window._tick()
    assert window.notice.text() == "Not signed in - sign in on Home"
    windows._going.timeout.emit()  # after saying so, the windows go
    assert not window.isVisible()
    built.picker.add("Video Player")  # the picker stays usable (settings: local)
    assert desktop.settings.value.apps == ("Web Browser", "Video Player")
    assert not any(w.isVisible() for w in windows.windows.values())
    desktop.set_connection(ConnectionState.CONNECTING)  # signed in again
    assert all(w.isVisible() for w in windows.windows.values())
    assert state.sign_in.isHidden() and not state.pause.isHidden()


def test_paused_home_the_windows_and_the_tray(
    hub: tuple[DesktopApp, CaptionWindows, Hub],
) -> None:
    desktop, windows, built = hub
    desktop.pause.setChecked(True)
    assert built.home.state.title_label.text() == "Paused"
    assert built.home.state.pause.text() == "Resume"
    window = windows.windows["Web Browser"]
    window._tick()
    assert window.notice.text() == "Paused" and window.alpha == 1.0
    assert desktop.tray_state.value == "paused"


def test_free_minutes_used_on_home_and_every_window(
    hub: tuple[DesktopApp, CaptionWindows, Hub],
) -> None:
    desktop, windows, built = hub
    desktop.set_minutes(20, 0)
    window = windows.windows["Web Browser"]
    window._tick()
    words = "Today's free minutes are used - more at midnight"
    assert window.notice.text() == words == built.home.state.notice.text()
    desktop.set_minutes(0, 20)  # more again
    window._tick()
    assert not window.notice.isVisible() and built.home.state.notice.isHidden()


def test_captions_failing_on_the_server_on_home_and_every_window(
    hub: tuple[DesktopApp, CaptionWindows, Hub],
) -> None:
    """The speech model stopped mid-session: every finished caption failed
    (`processing_failed`) while Home said Listening and the windows stayed
    blank (polyglotic-hq 145). Two in a row are said; a caption ends it."""
    desktop, windows, built = hub
    desktop.set_connection(ConnectionState.LISTENING)
    window = windows.windows["Web Browser"]
    desktop.caption_failed()  # one could be a one-off
    window._tick()
    assert not window.notice.isVisible() and built.home.state.notice.isHidden()
    desktop.caption_failed()
    window._tick()
    words = "Some captions failed - still trying"
    assert window.notice.text() == words == built.home.state.notice.text()
    assert not built.home.state.notice.isHidden()
    desktop.feed.apply(finished_updates(1)[0])  # the model is back
    window._tick()
    assert not window.notice.isVisible() and built.home.state.notice.isHidden()
    desktop.caption_failed()
    desktop.caption_failed()
    desktop.set_connection(ConnectionState.WAITING, 5)  # the state says it
    window._tick()
    assert window.notice.text().startswith("Reconnecting")
    assert built.home.state.notice.isHidden()


def test_an_unstable_connection_on_home_and_every_window_until_it_holds(
    hub: tuple[DesktopApp, CaptionWindows, Hub],
) -> None:
    """polyglotic-hq 165: a connection that keeps dropping is said once it
    has dropped twice, and comes off by itself once it has held."""
    desktop, windows, built = hub
    window = windows.windows["Web Browser"]

    def drop_and_come_back() -> None:
        desktop.set_connection(ConnectionState.LISTENING)
        desktop.set_connection(ConnectionState.WAITING, 2)
        desktop.set_connection(ConnectionState.CONNECTING)
        desktop.set_connection(ConnectionState.LISTENING)

    drop_and_come_back()  # one is a blip
    window._tick()
    assert not window.notice.isVisible() and built.home.state.notice.isHidden()
    drop_and_come_back()
    window._tick()
    words = "Connection unstable - captions may come late"
    assert window.notice.text() == words == built.home.state.notice.text()
    assert not built.home.state.notice.isHidden()
    assert desktop._held.isActive()  # it comes off by itself
    desktop._drops._drops = [t - 600 for t in desktop._drops._drops]  # held since
    desktop._held_again()
    window._tick()
    assert not window.notice.isVisible() and built.home.state.notice.isHidden()


def test_a_stalled_connection_is_said_while_it_lasts(
    hub: tuple[DesktopApp, CaptionWindows, Hub],
) -> None:
    """polyglotic-hq 165: a 30-second outage never closed the connection -
    "Listening" the whole time, captions 10-24 s late. A stall is said at
    once, and comes off when answers flow (or the session's state says more)."""
    desktop, windows, built = hub
    window = windows.windows["Web Browser"]
    desktop.set_connection(ConnectionState.LISTENING)
    desktop.connection_stalled(True)
    window._tick()
    words = "Connection unstable - captions may come late"
    assert window.notice.text() == words == built.home.state.notice.text()
    desktop.connection_stalled(False)
    window._tick()
    assert not window.notice.isVisible() and built.home.state.notice.isHidden()
    desktop.connection_stalled(True)
    desktop.set_connection(ConnectionState.WAITING, 5)  # it dropped after all
    window._tick()
    assert window.notice.text().startswith("Reconnecting")
    desktop.set_connection(ConnectionState.STOPPED)
    assert built.home.state.notice.isHidden()


def test_stopping_takes_the_unstable_notice_off(
    hub: tuple[DesktopApp, CaptionWindows, Hub],
) -> None:
    desktop, _windows, built = hub
    for _ in range(2):
        desktop.set_connection(ConnectionState.LISTENING)
        desktop.set_connection(ConnectionState.WAITING, 2)
    desktop.set_connection(ConnectionState.LISTENING)
    assert not built.home.state.notice.isHidden()
    desktop.set_connection(ConnectionState.STOPPED)
    assert built.home.state.notice.isHidden()
    assert not desktop._held.isActive()


def test_a_busy_time_on_home_and_the_windows_with_live_updates(
    hub: tuple[DesktopApp, CaptionWindows, Hub],
) -> None:
    _, windows, built = hub
    built.set_busy(True)
    windows.set_busy(True)
    words = "Busy time - live updates slowed; captions continue"
    assert built.home.state.notice.text() == words
    assert windows.windows["Web Browser"].notice.text() == words


def test_the_servers_pace_hint_is_a_busy_time_when_it_begins_or_ends(
    qapp: QApplication,
) -> None:
    desktop = DesktopApp(MemorySettingsStore({}), None, FakeAppList())
    listener = QtListener(desktop, None)
    said: list[bool] = []
    listener.busy_changed.connect(said.append)
    for pace in (None, 1.5, 3.0, None):  # on the session's thread, then queued
        listener.pace_changed(pace)
        qapp.processEvents()
    assert said == [True, False]
    desktop.close()


def test_no_app_wide_stylesheet(qapp: QApplication) -> None:
    before = qapp.styleSheet()
    desktop = DesktopApp(MemorySettingsStore(), None, FakeAppList())
    assert qapp.styleSheet() == before
    desktop.settings.update(window_theme="light")
    assert qapp.styleSheet() == before
    desktop.settings.update(window_theme="dark")
    desktop.close()


def test_homes_join_button_joins_and_separates(
    hub: tuple[DesktopApp, CaptionWindows, Hub],
) -> None:
    _, windows, built = hub
    join = built.home.join
    assert not join.isEnabled()  # one window
    windows.set_captioned([("Web Browser", APP_1), ("Video Player", APP_2)])
    built.follow()  # a second window joins the first (554)
    assert windows.joined_window is not None
    assert join.isEnabled() and join.text() == "Separate windows"
    join.click()
    assert windows.joined_window is None and join.text() == "Join windows"
    join.click()
    assert windows.joined_window is not None and join.text() == "Separate windows"
