"""Home and the new main window as widgets, offscreen (project 109's
sections 5, 7 and 10.5)."""

import gc
from dataclasses import asdict, replace
from datetime import UTC, datetime

import pytest
from PySide6.QtCore import QByteArray, QPoint, QRect, Qt, QTimeZone
from PySide6.QtGui import QAction, QColor, QGuiApplication, QImage, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QWidget, QWidgetAction
from tests.ui.fakes import FakeSoundCommands
from tests.ui.window_themes import THEMES

from polyglotic_desktop.core.listening.hidden import Sight
from polyglotic_desktop.core.releases.updates import UpdateNow
from polyglotic_desktop.ports.history import SessionHeader
from polyglotic_desktop.ui.theme import MARGIN
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import label
from polyglotic_desktop.ui_next.home import HomePage, StateCard
from polyglotic_desktop.ui_next.languages import not_offered_note
from polyglotic_desktop.ui_next.main_window import FLOOR, FRAME, MainWindow
from polyglotic_desktop.ui_next.os_words import hotkeys_here as keys
from polyglotic_desktop.ui_next.os_words import pc_mac_or_linux, pc_or_mac
from polyglotic_desktop.ui_next.views.contrast import AA_TEXT, contrast
from polyglotic_desktop.ui_next.views.home import (
    AddableApp,
    AppRow,
    AppStatus,
    Detail,
    HomeState,
    JustEndedSession,
    ListeningState,
    LiveSessionStats,
    Picker,
    PickerView,
    Sample,
    Title,
    Tone,
    every_window_paused,
    state_line,
)
from polyglotic_desktop.ui_next.views.sound import Sound, SoundView


class Commands:
    def __init__(self) -> None:
        self.asked: list[tuple[str, tuple[object, ...]]] = []

    def __getattr__(self, name: str) -> object:
        if name == "refresh":  # Home looks for apps whenever it shows
            return lambda: None
        return lambda *args: self.asked.append((name, args))


def _row(
    key: str, status: AppStatus = AppStatus.PLAYING, show_mic: bool = False
) -> AppRow:
    return AppRow(key, key.title(), "#4dd0e1", status, show_mic=show_mic)


def own_keys(letter: str) -> str:
    """The app's own hotkey with `letter`, as Qt reads it: Ctrl+Alt, and
    Ctrl+Alt+Shift on Linux (polyglotic-hq 570)."""
    modifiers = pc_mac_or_linux("Ctrl+Alt+", "Meta+Ctrl+", "Ctrl+Alt+Shift+")
    return modifiers + letter


def home(picker: Picker) -> tuple[HomePage, Commands]:
    commands = Commands()
    view = PickerView(picker, commands)  # type: ignore[arg-type]
    actions = [QAction(name) for name in ("Pause captions", "Lock", "Hide")]
    for action in actions[1:]:
        action.setCheckable(True)
    for action, key in zip(actions, "PLH", strict=True):  # as `DesktopApp`'s
        action.setShortcut(QKeySequence(own_keys(key)))
    pause, lock, hide = actions
    page = HomePage(
        view,
        pause,
        lock,
        hide,
        colours=("#4dd0e1", "#a5d66f"),
    )
    page._actions = actions  # type: ignore[attr-defined]  # kept alive
    return page, commands


def test_recent_row_opens_the_session_and_clears_when_history_empties(
    qapp: QApplication,
) -> None:
    """2855: retired pace-only Last session card replaced by clickable History row."""
    page, _ = home(Picker())
    opened: list[str] = []
    page.open_recent_session.connect(opened.append)
    header = SessionHeader(
        id="session-42",
        started_at="2026-11-29T19:15:00+00:00",
        ended_at="2026-11-29T19:42:00+00:00",
        app_category="video",
        source_id="Video Player",
        languages="ja, en",
        title="Evening lecture",
        notes="",
        keep=True,
        saved_count=4,
        new_word_count=12,
        duration_minutes=27,
    )

    page.show_recent_sessions(
        (header,),
        now=datetime(2026, 11, 30, 12, tzinfo=UTC),
        zone=QTimeZone(QByteArray(b"UTC")),
    )

    assert page.recent_sessions.isVisibleTo(page)
    (row,) = page.recent_rows
    assert row.title_label.text() == "Evening lecture"
    meta = row.meta_label.text()
    assert "Yesterday" in meta
    assert "Video Player" in meta
    assert "4 saved" in meta
    assert "12 saved words" in meta
    assert "avg" not in meta and "peak" not in meta

    row.click()
    assert opened == ["session-42"]

    # The summary and History rows arrive independently at session end.
    summary = JustEndedSession(header.id)
    page.show_just_ended(summary)
    page.show_just_ended(None)
    assert page.recent_sessions.isVisibleTo(page) and page.has_recent_sessions
    page.show_just_ended(summary)
    page.show_recent_sessions(())
    assert page.recent_sessions.isVisibleTo(page) and page.has_recent_sessions
    assert not row.isVisibleTo(page)
    row.click()
    assert opened == ["session-42"]

    page.show_just_ended(None)
    assert not page.recent_sessions.isVisibleTo(page)
    assert not page.has_recent_sessions


def test_recent_row_uses_untitled_and_omits_zero_counts(
    qapp: QApplication,
) -> None:
    """2855: an untitled History session with zero counts still renders cleanly."""
    page, _ = home(Picker())
    opened: list[str] = []
    page.open_recent_session.connect(opened.append)
    header = SessionHeader(
        id="session-untitled",
        started_at="2026-11-30T09:05:00+00:00",
        ended_at="2026-11-30T09:20:00+00:00",
        app_category="other",
        source_id="Discord",
        languages="zh",
        title="",
        notes="",
        keep=False,
    )

    page.show_recent_sessions(
        (header,),
        now=datetime(2026, 11, 30, 12, tzinfo=UTC),
        zone=QTimeZone(QByteArray(b"UTC")),
    )

    assert page.recent_sessions.isVisibleTo(page)
    (row,) = page.recent_rows
    assert row.title_label.text() == "Untitled"
    meta = row.meta_label.text()
    assert "Today" in meta
    assert "Discord" in meta
    assert "saved" not in meta and "new word" not in meta
    assert "avg" not in meta and "peak" not in meta
    row.click()
    assert opened == ["session-untitled"]


@pytest.mark.row(75, 77)
def test_a_row_per_captioned_app_and_the_add_list(qapp: QApplication) -> None:
    page, commands = home(
        Picker(
            captioned=(_row("discord"), _row("player", AppStatus.NOT_OPEN)),
            available=(AddableApp("Spotify", "Spotify", True),),
        )
    )
    card = page.picker_card
    page.resize(1200, 760)
    page.show()
    qapp.processEvents()
    assert card.captioning.isAncestorOf(page.state)
    assert card.captioning.isAncestorOf(card.rows["discord"])
    assert card.adding.isAncestorOf(card.add_rows["Spotify"])
    assert card.adding.geometry().right() < card.own_speech.geometry().left()
    page.resize(FLOOR[0] - 200, 700)
    qapp.processEvents()
    assert card.adding.geometry().bottom() < card.own_speech.geometry().top()
    assert list(card.rows) == ["discord", "player"]
    assert card.rows["discord"].transcript.text() == "Open session"
    assert card.rows["player"].transcript.text() == "Open session"
    assert card.rows["player"].status.text() == "not open - captioned when it opens"
    assert card.count.text() == "2 of 3"
    card.add_rows["Spotify"].add.click()
    card.rows["discord"].stop.click()
    card.rows["discord"].captions.click()
    card.rows["discord"].transcript.click()
    card.rows["player"].transcript.click()
    card.rows["discord"].mic.click()
    assert commands.asked == [
        ("add", ("Spotify",)),
        ("remove", ("discord",)),
        ("show_window", ("discord",)),
        ("open_transcript", ("discord",)),
        ("open_transcript", ("player",)),
        ("set_show_mic", ("discord", True)),
    ]
    page.close()
    page.deleteLater()


def _shows_whole(found: QLabel) -> bool:
    """Whether a label shows all its text: on its line, or wrapped onto
    as many as it needs."""
    metrics = found.fontMetrics()
    if found.wordWrap():
        needed = metrics.boundingRect(
            QRect(0, 0, found.contentsRect().width(), 10_000),
            int(Qt.TextFlag.TextWordWrap),
            found.text(),
        )
        return needed.height() <= found.contentsRect().height()
    return metrics.horizontalAdvance(found.text()) <= found.contentsRect().width()


def test_a_paused_rows_line_shows_whole_in_a_narrow_window(
    qapp: QApplication,
) -> None:
    """A hidden window's row says it was paused and how to carry on, all of
    it, in the main window at its smallest (760 px, its page about 560):
    the line wraps rather than running under the row's buttons (polyglotic-
    hq 336: "einblenden, um fortzufahre" cut at the usual 1,000 px in
    German, and the English line at the smallest)."""
    paused = AppRow(
        "discord",
        "Discord",
        "#4dd0e1",
        AppStatus.PLAYING,
        sight=Sight.PAUSED,
        paused_after=15,
    )
    captioning = AppRow(
        "player", "Player", "#a5d66f", AppStatus.PLAYING, sight=Sight.CAPTIONING
    )
    page, _ = home(Picker(captioned=(paused, captioning)))
    page.resize(FLOOR[0] - 200, 700)
    page.show()
    qapp.processEvents()
    row = page.picker_card.rows["discord"]
    assert row.status.text() == "paused after 15 minutes hidden - show it to carry on"
    assert _shows_whole(row.status)
    assert _shows_whole(page.picker_card.rows["player"].status)
    assert row.status.geometry().bottom() <= row.contentsRect().bottom()
    page.close()
    page.deleteLater()


def test_a_double_click_on_plus_or_x_does_it_once(qapp: QApplication) -> None:
    """Adding or stopping an app moves the rows: a double-click's second
    click lands on the next app's + or x, within the double-click time -
    and is let go (polyglotic-hq 133: it captioned, or stopped, two)."""
    page, commands = home(
        Picker(
            captioned=(_row("discord"), _row("player")),
            available=(
                AddableApp("Spotify", "Spotify", True),
                AddableApp("Zoom", "Zoom", True),
            ),
        )
    )
    card = page.picker_card
    now = [100.0]
    card.add_once.clock = card.stop_once.clock = lambda: now[0]
    card.add_rows["Spotify"].add.click()
    card.add_rows["Zoom"].add.click()  # moved under the mouse
    card.rows["discord"].stop.click()
    card.rows["discord"].stop.click()  # the row now showing the next app
    assert commands.asked == [("add", ("Spotify",)), ("remove", ("discord",))]
    now[0] += 1.0  # a click of its own, later
    card.add_rows["Zoom"].add.click()
    card.rows["player"].stop.click()
    assert commands.asked[2:] == [("add", ("Zoom",)), ("remove", ("player",))]


def test_a_quick_click_on_another_apps_plus_still_adds_it(qapp: QApplication) -> None:
    """Only a double-click's second click is let go - one where the first
    was. A learner adding two apps quickly clicks the second app's + half a
    second after the first, elsewhere: it was ignored, silently
    (polyglotic-hq 141)."""
    page, commands = home(
        Picker(
            available=(
                AddableApp("Spotify", "Spotify", True),
                AddableApp("Zoom", "Zoom", True),
            ),
        )
    )
    card = page.picker_card
    now, at = [100.0], [QPoint(600, 400)]
    card.add_once.clock = lambda: now[0]
    card.add_once.where = lambda: at[0]
    card.add_rows["Spotify"].add.click()
    now[0] += 0.3
    at[0] = QPoint(600, 440)  # the next row down
    card.add_rows["Zoom"].add.click()
    assert commands.asked == [("add", ("Spotify",)), ("add", ("Zoom",))]


def test_two_quick_presses_by_keyboard_both_count(qapp: QApplication) -> None:
    """A keyboard has no double-click, and the mouse doesn't move between
    two presses: a second + pressed by the keyboard within the double-click
    time was dropped (141's limit, polyglotic-hq 158). A double-click by the
    mouse after them is still let go once."""
    page, commands = home(
        Picker(
            available=(
                AddableApp("Spotify", "Spotify", True),
                AddableApp("Zoom", "Zoom", True),
                AddableApp("Skype", "Skype", True),
            ),
        )
    )
    card = page.picker_card
    now, at = [100.0], [QPoint(600, 400)]  # the mouse never moves
    card.add_once.clock = lambda: now[0]
    card.add_once.where = lambda: at[0]
    QTest.keyClick(card.add_rows["Spotify"].add, Qt.Key.Key_Space)
    now[0] += 0.2
    QTest.keyClick(card.add_rows["Zoom"].add, Qt.Key.Key_Space)
    assert commands.asked == [("add", ("Spotify",)), ("add", ("Zoom",))]
    QTest.mouseClick(card.add_rows["Skype"].add, Qt.MouseButton.LeftButton)
    QTest.mouseClick(card.add_rows["Zoom"].add, Qt.MouseButton.LeftButton)
    assert commands.asked[2:] == [("add", ("Skype",))]  # a double-click: once


def test_an_addable_app_says_playing_or_quiet_in_the_same_place(
    qapp: QApplication,
) -> None:
    """The name is the name; the status is one dim word after it for both
    (not "(quiet)" in the name and "playing" beside it)."""
    page, _ = home(
        Picker(
            available=(
                AddableApp("Spotify", "Spotify", True),
                AddableApp("Steam", "Steam", False),
            )
        )
    )
    rows = page.picker_card.add_rows
    assert (rows["Spotify"].title.text(), rows["Spotify"].status.text()) == (
        "Spotify",
        "playing",
    )
    assert (rows["Steam"].title.text(), rows["Steam"].status.text()) == (
        "Steam",
        "not playing",
    )


@pytest.mark.parametrize("limit", [2, 3])
def test_at_the_limit_the_add_list_greys_with_the_reason(
    qapp: QApplication, limit: int
) -> None:
    page, commands = home(
        Picker(
            captioned=tuple(_row(str(index)) for index in range(limit)),
            available=(AddableApp("Spotify", "Spotify", True),),
            limit=limit,
        )
    )
    card = page.picker_card
    page.resize(900, 700)
    page.show()
    assert card.full.isVisible() and card.full.text().startswith(f"{limit} of {limit}")
    assert not card.add_rows["Spotify"].isEnabled()
    card.add_rows["Spotify"].add.click()
    assert commands.asked == []
    page.close()


def test_my_speechs_label_is_on_home(qapp: QApplication) -> None:
    you = AppRow("mic", "You", "#7c9cff", AppStatus.QUIET)
    page, commands = home(Picker(you=you))
    page.show()
    card = page.picker_card
    assert not card.you.isVisible() and not card.you_label.isVisible()
    page.picker_card.view.value = Picker(
        captioned=(_row("discord", show_mic=True),), you=you
    )
    card.refresh()
    assert card.you.isVisible() and card.you.name.text() == "You"
    assert card.speech.isVisible() and card.you_label.isVisible()
    # the row above says the label; the summary doesn't say it again
    assert card.speech.text() == (
        "My speech: shown in Discord. Your mic is sent for your captions only "
        "while it's shown"
    )
    assert not card.you.chip.isVisible() and not card.you.stop.isVisible()
    # with an app captioned but the mic off: the row's microphone is there
    page.picker_card.view.value = Picker(captioned=(_row("discord"),), you=you)
    card.refresh()
    assert card.speech.text().startswith(
        "My speech: not shown in any window - turn it on"
    )
    # with nothing captioned there is no row to point at (135, 2026-11-07)
    page.picker_card.view.value = Picker(you=you)
    card.refresh()
    assert not card.speech.isVisible() and not card.you_label.isVisible()
    page.picker_card.view.value = Picker(
        captioned=(_row("discord", show_mic=True),), you=you
    )
    card.refresh()
    card.you.name.click()
    card.you.edit.setText("Me")
    card.you.edit.editingFinished.emit()
    assert commands.asked == [("rename", ("mic", "Me"))]
    page.close()


def test_rename_inline(qapp: QApplication) -> None:
    page, commands = home(
        Picker(captioned=(replace(_row("discord"), label="Arts & News"),))
    )
    row = page.picker_card.rows["discord"]
    page.show()
    assert row.name.text() == "Arts && News"
    row.name.click()
    assert row.edit.isVisible() and row.edit.text() == "Arts & News"
    row.edit.setText("Chat")
    row.edit.editingFinished.emit()
    assert commands.asked == [("rename", ("discord", "Chat"))]
    assert row.name.isVisible()
    page.close()


def test_everything_the_pc_plays_replaces_the_rows(qapp: QApplication) -> None:
    """A new learner's first launch (polyglotic-hq 484): its row, what it
    takes in, said plainly, and one click on an app
    playing captions that app instead."""
    everything = pc_or_mac("Everything the PC plays", "Everything the Mac plays")
    page, commands = home(
        Picker(
            captioned=(AppRow("system", everything, "#fff", AppStatus.EVERYTHING),),
            available=(AddableApp("Zoom", "Zoom", True),),
            whole_system=True,
        )
    )
    card = page.picker_card
    page.show()
    assert card.count.text() == ""  # its row says it
    assert card.rows["system"].stop.isVisible()
    said = card.everything_said
    assert said.isVisible() and said.text().startswith(everything + " is captioned.")
    assert "call" not in said.text().casefold()
    assert "one app instead" in said.text()
    assert card.adding.isVisible()
    assert card.add_title.text() == "Caption one app instead"
    card.add_rows["Zoom"].add.click()
    assert commands.asked == [("add", ("Zoom",))]
    page.close()


def test_with_apps_alone_the_line_goes(qapp: QApplication) -> None:
    page, _ = home(Picker(captioned=(_row("discord"),)))
    card = page.picker_card
    page.show()
    assert not card.everything_said.isVisible()
    assert card.add_title.text() == "Add an app"
    page.close()


def test_where_apps_cant_be_alone_it_says_only_what_is_captioned(
    qapp: QApplication,
) -> None:
    everything = pc_or_mac("Everything the PC plays", "Everything the Mac plays")
    page, _ = home(
        Picker(
            captioned=(AppRow("system", "x", "#fff", AppStatus.EVERYTHING),),
            whole_system=True,
            per_app=False,
        )
    )
    card = page.picker_card
    page.show()
    assert card.everything_said.text() == everything + " is captioned."
    assert "instead" not in card.everything_said.text()
    assert card.adding.isHidden()
    page.close()


def test_nothing_captioned_says_so(qapp: QApplication) -> None:
    page, _ = home(Picker())
    page.show()
    assert page.picker_card.nothing.isVisible()
    assert page.picker_card.none_found.isVisible()
    page.show_state(HomeState(ListeningState.NOT_CONNECTED))
    assert page.state.title_label.text() == "Pick what to caption"
    # the card's yellow line says how; the state line doesn't say it again
    assert (
        page.state.detail.text()
        == "nothing is captioned yet · your speech not captioned"
    )
    assert page.state.pause.isHidden()
    assert page.state.sign_in.isHidden() and page.state.get_plus.isHidden()
    page.show_state(HomeState(ListeningState.NOT_CONNECTED, paused=True))
    assert not page.state.pause.isHidden()
    page.show_state(HomeState(ListeningState.LISTENING, chosen=True))
    assert not page.state.pause.isHidden()
    page.show_state(HomeState(ListeningState.NOT_CONNECTED))
    assert page.state.pause.isHidden()
    page.show_state(HomeState(ListeningState.MOVED, chosen=True))
    assert page.moved.isVisible()
    page.close()
    page.deleteLater()


def test_signed_out_home_offers_sign_in_in_place_of_pause(
    qapp: QApplication,
) -> None:
    page, _ = home(Picker())
    wanted: list[bool] = []
    page.sign_in_wanted.connect(lambda: wanted.append(True))
    page.show_state(HomeState(ListeningState.SIGN_IN_NEEDED))
    state = page.state
    assert state.title_label.text() == "Not signed in"
    assert state.detail.text() == "sign in with your email to listen"
    assert not state.sign_in.isHidden() and state.pause.isHidden()
    state.sign_in.click()
    assert wanted == [True]
    assert page.picker_card.isEnabled()  # what's captioned: local
    page.show_state(HomeState(ListeningState.LISTENING, chosen=True))
    assert state.sign_in.isHidden() and not state.pause.isHidden()


def test_reconnecting_counts_down_to_the_next_try(qapp: QApplication) -> None:
    """polyglotic-hq 133: Home stayed at "trying again in 22s" while the
    caption windows counted down to 13 s. It counts down now, in the
    windows' words, and stops ticking once the session isn't waiting."""
    now = [100.0]
    card = StateCard(QAction("Pause captions"), clock=lambda: now[0])
    card.show_state(HomeState(ListeningState.WAITING, retry_at=122.0, chosen=True))
    assert card.detail.text().startswith("trying again in 22 s")
    assert card._tick.isActive()
    now[0] = 109.0
    card._tick.timeout.emit()  # a second's tick (nine, here)
    assert card.detail.text().startswith("trying again in 13 s")
    card.show_state(HomeState(ListeningState.LISTENING, chosen=True))
    assert "trying again" not in card.detail.text()
    assert not card._tick.isActive()


def test_every_window_paused_reads_paused_not_listening() -> None:
    """368 (336's Q2): every captioned app's window paused after being
    hidden - nothing sent - read "Listening". Paused, and how to go on,
    only while every one is; a bad connection state still comes first."""
    paused = AppRow("A", "A", "#fff", AppStatus.PLAYING, sight=Sight.PAUSED)
    rows = [replace(paused, paused_after=15), replace(paused, key="B", paused_after=30)]
    assert every_window_paused(rows) == 30
    assert every_window_paused([*rows, replace(paused, sight=Sight.CAPTIONING)]) is None
    assert every_window_paused([]) is None
    listening = HomeState(
        ListeningState.LISTENING, chosen=True, windows_paused_after=30
    )
    line = state_line(listening)
    assert (line.title, line.tone) == (Title.PAUSED, Tone.WAIT)
    assert line.details == ((Detail.WINDOWS_PAUSED, 30),)
    signed_out = replace(listening, connection=ListeningState.SIGN_IN_NEEDED)
    assert state_line(signed_out).title is Title.NOT_SIGNED_IN
    assert state_line(replace(listening, windows_paused_after=None)).title is (
        Title.LISTENING
    )


def test_a_full_server_says_so_on_homes_state_line(qapp: QApplication) -> None:
    """The existing backoff retries quietly while Home shows the busy message."""
    now = [100.0]
    card = StateCard(QAction("Pause captions"), clock=lambda: now[0])
    card.show_state(HomeState(ListeningState.SERVER_BUSY, retry_at=124.0, chosen=True))
    assert card.title_label.text() == "Polyglotic is busy - trying again soon"
    assert card.detail.text() == ""
    assert not card._tick.isActive()
    assert (
        state_line(
            HomeState(ListeningState.SERVER_BUSY, retry_at=124.0, chosen=True), 100.0
        ).tone
        is Tone.WAIT
    )


def test_paused_home_says_how_to_resume(qapp: QApplication) -> None:
    page, _ = home(Picker())
    page.show_state(HomeState(ListeningState.LISTENING, chosen=True, paused=True))
    assert page.state.title_label.text() == "Paused"
    assert page.state.detail.text() == keys(
        pc_mac_or_linux(
            "resume with Ctrl+Alt+P, or from the tray",
            "resume with Ctrl+Alt+P, or from the menu bar",
            "resume with Ctrl+Alt+P, or here",  # no tray on GNOME (571)
        )
    )


def test_the_banner_in_the_windows_words(qapp: QApplication) -> None:
    """A brief notice for a while, else today's free minutes used."""
    page, _ = home(Picker())
    banner = page.state.notice
    assert banner.isHidden()
    page.state.set_minutes(20, 0)
    assert banner.text() == "Today's free minutes are used - more at midnight"
    page.state.set_notice("Busy time - live updates slowed; captions continue")
    assert banner.text().startswith("Busy time")
    page.state.set_notice(None)  # its two minutes over
    assert banner.text().startswith("Today's free minutes")
    page.state.set_minutes(20, 40)  # more again
    assert banner.isHidden()


def test_languages_and_timing_moved_to_settings(qapp: QApplication) -> None:
    """248's section 2.1 (261): Home keeps the state, the picker and the
    caption windows' row; Languages are Settings > Captions' (the Timing
    panel went with every timing but Instant, DECISIONS #325)."""
    from polyglotic_desktop.ui_next.panels import LanguagesPanel

    page, _ = home(Picker())
    assert not page.findChildren(LanguagesPanel)
    page.deleteLater()


def test_the_shell(qapp: QApplication) -> None:
    window = MainWindow(QAction("Quit"))
    page, _ = home(Picker())
    window.add_page("home", "Home", page)
    window.add_page("account", "Account", label("today's account page"), "top", 720)
    window.add_page("help", "Help", label("today's help"), "foot", 720)
    window.add_page("transcript", "Transcript", label("transcript"), None, 720)
    assert (window.minimumWidth(), window.minimumHeight()) == FLOOR  # 586
    window.go_to("home")
    window.nav_buttons["help"].click()
    assert window.current == "help"
    window.go_to("transcript")  # no button: none checked
    assert not any(b.isChecked() for b in window.nav_buttons.values())
    window.nav_buttons["help"].click()
    window.nav_buttons["help"].click()  # a second click keeps it checked
    assert window.current == "help" and window.nav_buttons["help"].isChecked()
    # no horizontal scrollbar at the minimum: the lab checks it, with
    # Windows' fonts (these tests have none)
    window.show()
    window.keep_in_tray = True
    window.close()
    assert not window.isVisible()


def test_every_sidebar_item_has_its_own_decorative_glyph(qapp: QApplication) -> None:
    """838, 1017: labels stay the buttons' names; marks cover both nav groups and Quit,
    with History using its own distinct clock glyph."""
    from polyglotic_desktop.ui_next.glyphs import Glyph
    from polyglotic_desktop.ui_next.main_window import SIDEBAR_GLYPHS, SidebarButton

    window = MainWindow(QAction("Quit"))
    for key, title, place in (
        ("home", "Home", "top"),
        ("words", "Words", "top"),
        ("learning", "Learning", "top"),
        ("history", "History", "top"),
        ("account", "Account", "top"),
        ("settings", "Settings", "foot"),
        ("help", "Help", "foot"),
    ):
        window.add_page(key, title, label(title), place)

    assert SIDEBAR_GLYPHS["history"] is Glyph.HISTORY
    assert SIDEBAR_GLYPHS["history"] != SIDEBAR_GLYPHS["learning"]
    buttons = list(window.nav_buttons.values())
    assert all(isinstance(button, SidebarButton) for button in buttons)
    glyphs = [button.glyph for button in buttons if isinstance(button, SidebarButton)]
    assert len(set(glyphs)) == len(glyphs)
    assert glyphs == [
        Glyph.HOME,
        Glyph.WORDS,
        Glyph.LEARNING,
        Glyph.HISTORY,
        Glyph.ACCOUNT,
        Glyph.SETTINGS,
        Glyph.HELP,
    ]
    assert [button.text() for button in window.nav_buttons.values()] == [
        "Home",
        "Words",
        "Learning",
        "History",
        "Account",
        "Settings",
        "Help",
    ]
    assert window.quit_button.defaultAction().text() == "Quit"


def _has_colour(image: QImage, colour: QColor, left: int, right: int) -> bool:
    """Whether antialiased ink reaches the requested theme colour."""
    return any(
        max(
            abs(image.pixelColor(x, y).red() - colour.red()),
            abs(image.pixelColor(x, y).green() - colour.green()),
            abs(image.pixelColor(x, y).blue() - colour.blue()),
        )
        <= 12
        for x in range(left, min(right, image.width()))
        for y in range(image.height())
    )


def _over(colour: str, alpha: float, under: str) -> QColor:
    top, bottom = QColor(colour), QColor(under)
    return QColor(
        round(top.red() * alpha + bottom.red() * (1 - alpha)),
        round(top.green() * alpha + bottom.green() * (1 - alpha)),
        round(top.blue() * alpha + bottom.blue() * (1 - alpha)),
    )


def _sidebar_themes() -> tuple[style.Theme, style.Theme]:
    return (
        style.Theme(
            asdict(MARGIN.dark),
            MARGIN.heading_family,
            dark=True,
        ),
        style.Theme(
            asdict(MARGIN.light),
            MARGIN.heading_family,
            dark=False,
        ),
    )


def _grab_button(window: MainWindow, button: QWidget) -> QImage:
    """Grab `button` composited onto the sidebar as the user sees it."""
    top_left = button.mapTo(window.sidebar, QPoint(0, 0))
    return window.sidebar.grab(QRect(top_left, button.size())).toImage()


def test_sidebar_grab_shows_section_hues_hover_lift_tinted_pill_and_brighter_actions(
    qapp: QApplication,
) -> None:
    """964: main sections take their four hues (soft at rest, lifted on hover,
    full strength with a same-hue tinted pill when selected); Settings, Help
    and Quit keep brighter neutral icons; labels stay unchanged."""
    from polyglotic_desktop.ui_next.main_window import (
        SidebarQuitButton,
        sidebar_icon_colour,
    )

    try:
        for theme in _sidebar_themes():
            style.use(theme)
            window = MainWindow(QAction("Quit"))
            for key, title, place in (
                ("home", "Home", "top"),
                ("words", "Words", "top"),
                ("learning", "Learning", "top"),
                ("history", "History", "top"),
                ("account", "Account", "top"),
                ("settings", "Settings", "foot"),
                ("help", "Help", "foot"),
            ):
                window.add_page(key, title, label(title), place)
            window.set_theme(theme)
            window.show()
            qapp.processEvents()

            icon_left = max(0, style.px(12) - 2)
            icon_right = style.px(12) + style.px(15) + 4
            label_left = style.px(34)

            # Check every main section's rest, hover lift, selected icon & pill tint.
            for section, token in style.SIDEBAR_SECTION_TOKENS.items():
                rest = sidebar_icon_colour(theme, section)
                hovered = sidebar_icon_colour(theme, section, hovered=True)
                selected = sidebar_icon_colour(theme, section, checked=True)
                assert (
                    rest.rgb()
                    == hovered.rgb()
                    == selected.rgb()
                    == QColor(theme[token]).rgb()
                )
                assert rest.alphaF() < hovered.alphaF() < selected.alphaF() == 1.0

                other = "words" if section == "home" else "home"
                window.go_to(other)
                button = window.nav_buttons[section]
                button.repaint()
                qapp.processEvents()
                rest_image = _grab_button(window, button)
                rest_ink = _over(
                    theme[token], style.SIDEBAR_ICON_REST_ALPHA, theme["SIDEBAR"]
                )
                assert _has_colour(rest_image, rest_ink, icon_left, icon_right), (
                    theme.dark,
                    section,
                )
                assert _has_colour(
                    rest_image,
                    QColor(theme["TEXT_DIM"]),
                    label_left,
                    rest_image.width(),
                ), (theme.dark, section)

                # Hover lifts the hue slightly on the rendered button.
                button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
                button.repaint()
                qapp.processEvents()
                hover_image = _grab_button(window, button)
                hover_bg = hover_image.pixelColor(
                    hover_image.width() - 6, hover_image.height() // 2
                ).name()
                hover_ink = _over(
                    theme[token], style.SIDEBAR_ICON_HOVER_ALPHA, hover_bg
                )
                assert _has_colour(hover_image, hover_ink, icon_left, icon_right), (
                    theme.dark,
                    section,
                    "hover",
                )
                button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)

                # Selecting the section switches the pill tint to its hue and draws the icon full strength.
                window.go_to(section)
                button.repaint()
                qapp.processEvents()
                selected_image = _grab_button(window, button)
                expected_pill = _over(
                    theme[token], style.SIDEBAR_PILL_ALPHA, theme["SIDEBAR"]
                )
                pill_pixel = selected_image.pixelColor(
                    selected_image.width() - 6, selected_image.height() // 2
                )
                assert (
                    max(
                        abs(pill_pixel.red() - expected_pill.red()),
                        abs(pill_pixel.green() - expected_pill.green()),
                        abs(pill_pixel.blue() - expected_pill.blue()),
                    )
                    <= 4
                ), (theme.dark, section, pill_pixel.name(), expected_pill.name())
                assert _has_colour(
                    selected_image, QColor(theme[token]), icon_left, icon_right
                ), (
                    theme.dark,
                    section,
                    "selected",
                )
                assert _has_colour(
                    selected_image,
                    QColor(theme["TEXT"]),
                    label_left,
                    selected_image.width(),
                ), (theme.dark, section, "selected-label")

            # Settings, Help and Quit keep neutral icons, brighter (TEXT_DIM) at rest,
            # stepping up to TEXT when selected/hovered; foot pill stays neutral SURFACE_3.
            window.go_to("home")
            for foot_key in ("settings", "help"):
                foot_btn = window.nav_buttons[foot_key]
                foot_btn.repaint()
                qapp.processEvents()
                foot_img = _grab_button(window, foot_btn)
                assert _has_colour(
                    foot_img, QColor(theme["TEXT_DIM"]), icon_left, icon_right
                ), (
                    theme.dark,
                    foot_key,
                )
                assert _has_colour(
                    foot_img, QColor(theme["TEXT_FAINT"]), label_left, foot_img.width()
                ), (theme.dark, foot_key, "label")

            window.go_to("settings")
            settings_btn = window.nav_buttons["settings"]
            settings_btn.repaint()
            qapp.processEvents()
            settings_img = _grab_button(window, settings_btn)
            assert _has_colour(
                settings_img, QColor(theme["TEXT"]), icon_left, icon_right
            ), (
                theme.dark,
                "settings-selected",
            )
            neutral_pill = settings_img.pixelColor(
                settings_img.width() - 6, settings_img.height() // 2
            )
            assert neutral_pill == QColor(theme["SURFACE_3"]), (
                theme.dark,
                neutral_pill.name(),
            )

            quit_button = window.quit_button
            assert isinstance(quit_button, SidebarQuitButton)
            quit_image = _grab_button(window, quit_button)
            assert _has_colour(
                quit_image, QColor(theme["TEXT_DIM"]), icon_left, icon_right
            )
            window.close()
    finally:
        style.use(style.Theme())


def test_sidebar_glyph_pixmap_is_reused(qapp: QApplication) -> None:
    """838: repaints draw a cached DPR-specific pixmap, not the paths again."""
    from polyglotic_desktop.ui_next import main_window
    from polyglotic_desktop.ui_next.glyphs import Glyph

    main_window._SIDEBAR_PIXMAPS.clear()
    colour = QColor("#123456")
    first = main_window._sidebar_pixmap(Glyph.HOME, 15, colour, 2.0)
    second = main_window._sidebar_pixmap(Glyph.HOME, 15, colour, 2.0)
    other_dpr = main_window._sidebar_pixmap(Glyph.HOME, 15, colour, 1.0)
    assert first.cacheKey() == second.cacheKey()
    assert first.cacheKey() != other_dpr.cacheKey()
    assert first.devicePixelRatio() == 2.0
    assert first.width() == 30


def test_the_machine_made_line_is_the_sidebars_quietest(qapp: QApplication) -> None:
    """The line under Settings and Help is faint and small, like the foot's
    buttons - not the brightest text in the sidebar (131)."""
    from PySide6.QtWidgets import QLabel

    window = MainWindow(QAction("Quit"))
    window.add_page("help", "Help", label("today's help"), "foot", 720)
    window.show()
    qapp.processEvents()
    line = window.findChild(QLabel, "machine_made")
    assert line is not None
    assert (
        line.font().pixelSize() == window.nav_buttons["help"].font().pixelSize() == 12
    )
    assert (
        line.palette().color(line.foregroundRole()).name() == window.theme["TEXT_FAINT"]
    )
    window.close()


def test_tab_walks_the_sidebar_top_to_bottom_then_the_page(qapp: QApplication) -> None:
    """Start captions, Home, Words, Account, Settings, Help, Quit, then the page's controls."""
    from tests.ui_next.made_up import tab_stops

    window = MainWindow(QAction("Quit"))
    page, _ = home(Picker(available=(AddableApp("Spotify", "Spotify", True),)))
    window.add_page("home", "Home", page)
    window.add_page("words", "Words", label("words"), "top", 720)
    window.add_page("settings", "Settings", label("settings"), "foot", 720)
    window.add_page("account", "Account", label("account"), "top", 720)
    window.add_page("help", "Help", label("help"), "foot", 720)
    try:
        window.show()
        window.go_to("home")
        window.activateWindow()
        qapp.processEvents()
        sidebar = [
            window.start_captions_button,
            *(
                window.nav_buttons[key]
                for key in ("home", "words", "account", "settings", "help")
            ),
            window.quit_button,
        ]
        add_spotify = page.picker_card.add_rows["Spotify"].add
        focus = qapp.focusWidget()
        visited: list[QWidget] = []
        while focus is not None and focus not in visited:
            visited.append(focus)
            QTest.keyClick(focus, Qt.Key.Key_Tab)
            focus = qapp.focusWidget()
        assert focus is sidebar[0]
        assert visited[: len(sidebar)] == sidebar
        assert add_spotify in visited[len(sidebar) :]

        stops = tab_stops(window)
        assert stops[: len(sidebar)] == sidebar
        assert add_spotify in stops[len(sidebar) :]
    finally:
        window.close()


def test_enter_on_a_sidebar_button_goes_there_as_space_does(
    qapp: QApplication,
) -> None:
    """polyglotic-hq 133: Enter on a sidebar button did nothing (Space
    worked) - Qt's buttons take Enter only in a dialog. Enter and Return
    both go there now; Quit too."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    quit_action = QAction("Quit")
    quits: list[bool] = []
    quit_action.triggered.connect(lambda: quits.append(True))
    window = MainWindow(quit_action)
    window.add_page("home", "Home", label("home"))
    window.add_page("words", "Words", label("words"), "top", 720)
    window.add_page("help", "Help", label("help"), "foot", 720)
    window.show()
    window.go_to("home")
    QTest.keyClick(window.nav_buttons["words"], Qt.Key.Key_Return)
    assert window.current == "words"
    QTest.keyClick(window.nav_buttons["help"], Qt.Key.Key_Enter)  # the keypad's
    assert window.current == "help"
    QTest.keyClick(window.nav_buttons["home"], Qt.Key.Key_Space)  # as before
    assert window.current == "home"
    QTest.keyClick(window.quit_button, Qt.Key.Key_Return)
    assert quits == [True]
    window.close()


def test_the_theme_is_the_windows_alone(qapp: QApplication) -> None:
    before = qapp.styleSheet()
    window = MainWindow(QAction("Quit"))
    light = style.Theme({"BG": "#ffffff", "TEXT": "#111111"}, "Literata", dark=False)
    window.set_theme(light)
    assert style.current() == light
    assert "#ffffff" in window.sidebar.styleSheet() and qapp.styleSheet() == before
    style.use(style.Theme())


def test_the_main_window_fits_a_small_screen(qapp: QApplication) -> None:
    """Its first size within the screen's work area - a 1920 x 1080 laptop
    at 150 % has 1280 x 672 - title bar and all, never under its minimum;
    a big screen gets its usual size (polyglotic-hq 133: its foot, with
    Help and Quit, was under the taskbar)."""
    window = MainWindow(QAction("Quit"))
    laptop = QRect(0, 0, 1280, 672)
    window.fit_to(laptop)
    assert window.width() == 1000
    assert window.height() + FRAME <= laptop.height()
    assert window.y() >= 0 and window.x() + window.width() <= laptop.width()
    window.fit_to(QRect(0, 0, 800, 560))  # smaller than it can be
    assert (window.width(), window.height()) == FLOOR
    window.fit_to(QRect(1920, 0, 2560, 1400))  # a second, big screen
    assert (window.width(), window.height()) == (1000, 740)
    assert window.x() >= 1920
    window.close()


def test_update_needed_says_what_to_do(qapp: QApplication) -> None:
    page, _ = home(Picker())
    needed = HomeState(ListeningState.UPDATE_NEEDED, chosen=True, languages=("en",))
    page.show_state(needed)
    assert page.state.title_label.text() == "Update needed"
    assert page.state.detail.text().startswith("getting the update")
    page.show_state(
        HomeState(ListeningState.UPDATE_NEEDED, update_found=UpdateNow.NONE_YET)
    )
    assert "ask us for the newest installer" in page.state.detail.text()


def test_a_rows_language_chip_says_why_mongolian_and_kazakh_are_not_there(
    qapp: QApplication,
) -> None:
    """At the end of the chip's list, as the transcript rail's Translate
    into row says it (DECISIONS.md #40; polyglotic-hq 132's map, 144)."""
    page, _ = home(Picker(captioned=(_row("discord"),)))
    menu = page.picker_card.rows["discord"].chip.menu()
    names = [action.text() for action in menu.actions()]
    assert "Mongolian" not in names and "Kazakh" not in names
    (note,) = [a for a in menu.actions() if isinstance(a, QWidgetAction)]
    words = note.defaultWidget()
    assert isinstance(words, QLabel) and words.text() == not_offered_note()
    assert words.parent() is menu  # never a window of its own
    menu.aboutToShow.emit()  # wrapped to the items' width, not widening the list
    wide = menu.sizeHint().width()
    note.setVisible(False)
    assert menu.sizeHint().width() == wide
    assert words.height() >= 2 * words.fontMetrics().lineSpacing()


def test_the_dot_breathes_while_connecting_and_not_connected_has_a_next_step(
    qapp: QApplication,
) -> None:
    """151's W8 (176): the state's dot pulses - alpha only - while the app
    connects or reconnects, and stops after; "Not connected" says Help can
    check what's wrong."""
    from polyglotic_desktop.ui_next.controls import pulse_opacity

    card = StateCard(QAction("Pause captions"))
    card.show_state(HomeState(ListeningState.CONNECTING, chosen=True))
    assert card.dot.pulsing
    card.dot._breathe()
    assert 0.35 <= card.dot.opacity <= 1.0
    assert pulse_opacity(0.0) == 1.0 and abs(pulse_opacity(0.6) - 0.35) < 1e-9
    card.show_state(HomeState(ListeningState.LISTENING, chosen=True))
    assert not card.dot.pulsing and card.dot.opacity == 1.0
    card.show_state(HomeState(ListeningState.NOT_CONNECTED, chosen=True))
    assert card.detail.text().startswith("Help can check what's wrong")
    assert not card.dot.pulsing


def test_stopped_has_a_next_step(qapp: QApplication) -> None:
    """polyglotic-hq 228 (224's finding 1): the red "Stopped" says what to
    do, in the words Help's check uses for it, and where to look if it
    keeps stopping."""
    card = StateCard(QAction("Pause captions"))
    card.show_state(HomeState(ListeningState.STOPPED, chosen=True))
    assert card.title_label.text() == "Stopped"
    assert card.detail.text() == pc_mac_or_linux(
        "quit from the tray and start Polyglotic again",
        "quit from the menu bar and start Polyglotic again",
        "quit Polyglotic and start it again",  # 571
    ) + (" - if it keeps stopping, Help can check what's wrong")


def test_homes_first_click_is_the_whole_row_and_a_caption_chip(
    qapp: QApplication,
) -> None:
    """151's W5 (176): a new learner's first click was a 24 px "+", under
    an orange line. The whole row is the target now, its button says
    Caption, and the first line is plain."""
    page, commands = home(Picker(available=(AddableApp("Spotify", "Spotify", True),)))
    card = page.picker_card
    row = card.add_rows["Spotify"]
    assert row.add.text() == "Caption"
    assert row.add.accessibleName() == "Caption Spotify"
    assert row.cursor().shape() is Qt.CursorShape.PointingHandCursor
    QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=row.title.geometry().center())
    assert commands.asked == [("add", ("Spotify",))]
    QTest.mouseClick(row, Qt.MouseButton.RightButton, pos=row.title.geometry().center())
    assert len(commands.asked) == 1  # a left click only
    assert card.nothing.accessibleName() == "Not captioning yet"


def test_home_says_one_thing_about_captions_failing(qapp: QApplication) -> None:
    """184's QA (176): Home said "Listening" with a green dot under the
    yellow "Captions failing" banner; and with the speech model gone, the
    server's warm-up notice ("The speech model is starting", two minutes on
    Home) stood above the failing one every caption window showed. Failing
    comes first now, and the state isn't green while it lasts."""
    card = StateCard(QAction("Pause captions"))
    card.show_state(HomeState(ListeningState.LISTENING, chosen=True))
    assert card.dot.token == "SUCCESS"
    card.set_notice("The speech model is starting - the first captions may be slow.")
    card.set_failing(True)
    assert card.notice.text() == "Some captions failed - still trying"
    assert card.dot.token == "WARNING"
    assert card.title_label.text() == "Listening"  # connected: the banner says why
    card.set_failing(False)  # a caption came back
    assert card.dot.token == "SUCCESS"
    assert card.notice.text().startswith("The speech model is starting")


def test_failing_never_turns_a_worse_state_better() -> None:
    reconnecting = state_line(
        HomeState(ListeningState.WAITING, chosen=True, failing=True)
    )
    assert reconnecting.tone is Tone.WAIT
    signed_out = state_line(HomeState(ListeningState.SIGN_IN_NEEDED, failing=True))
    assert signed_out.tone is Tone.BAD


def test_home_names_only_the_hotkeys_that_work(qapp: QApplication) -> None:
    """polyglotic-hq 400 (found by 398): a hotkey another app has, or that was
    never registered - 398's preview build registers none - is cleared from
    its action (`DesktopApp.hotkeys_not_working`), and Home still said
    "Ctrl+Alt+L" on Lock all, "Ctrl+Alt+H" on Hide all and a hidden window,
    and "resume with Ctrl+Alt+P" - keys that did nothing."""
    page, _ = home(Picker(captioned=(_row("discord"),), hidden=True))
    page.show_state(HomeState(ListeningState.LISTENING, chosen=True, paused=True))
    row = page.picker_card.rows["discord"]
    assert page.lock.toolTip() == keys("Ctrl+Alt+L")
    assert page.hide_all.toolTip() == keys("Ctrl+Alt+H")
    assert row.captions.toolTip() == keys("Hidden - Ctrl+Alt+H")

    pause, lock, hide = page._actions  # type: ignore[attr-defined]
    for action in (pause, lock, hide):
        action.setShortcut(QKeySequence())  # as `hotkeys_not_working` does
    shown = [
        page.lock.toolTip(),
        page.hide_all.toolTip(),
        row.captions.toolTip(),
        page.state.detail.text(),
    ]
    assert not any(keys("Ctrl+Alt+L")[:-1] in text for text in shown), shown
    assert page.state.detail.text() == pc_mac_or_linux(
        "resume here or from the tray",
        "resume here or from the menu bar",
        "resume here",
    )
    assert row.captions.toolTip() == "Hidden - turn off Hide all to show it"

    lock.setShortcut(QKeySequence(own_keys("L")))  # one that works is named
    assert page.lock.toolTip() == keys("Ctrl+Alt+L") and not page.hide_all.toolTip()
    page.close()
    page.deleteLater()


@pytest.mark.row(74)
def test_start_follows_the_last_app_to_begin_playing(qapp: QApplication) -> None:
    discord = AddableApp("Discord.exe", "Discord", True)
    player = AddableApp("player.exe", "Video Player", False)
    page, commands = home(Picker(available=(discord, player)))
    try:
        page.show()
        card = page.picker_card
        assert card.nothing.isVisible() and card.property("captionIdle")
        assert card.start.text() == "▶ " + pc_or_mac(
            "Caption everything the PC plays", "Caption everything the Mac plays"
        )
        assert card.add_rows[discord.name].suggestion.isVisible()
        assert card.add_rows[discord.name].add.property("kind") == "primary"
        assert not card.add_rows[player.name].suggestion.isVisible()
        card.view.follow(Picker(available=(discord, replace(player, playing=True))))
        qapp.processEvents()  # the new rows have been laid out
        assert card.start.accessibleName() == pc_or_mac(
            "Caption everything the PC plays", "Caption everything the Mac plays"
        )
        assert card.add_rows[player.name].suggestion.isVisible()
        card.start.click()
        assert commands.asked == [("start_captioning", (None,))]
        card.view.follow(Picker(captioned=(_row("discord"),)))
        assert card.nothing.isHidden() and card.start.isHidden()
        assert not card.property("captionIdle")
        assert (
            card.active.isVisible()
            and card.active.accessibleName() == "Captioning Discord"
        )
        card.rows["discord"].stop.click()
        assert commands.asked[-1] == ("remove", ("discord",))
        card.view.follow(Picker(captioned=(_row("discord"),), listening=False))
        assert card.active.isHidden() and card.start.isVisible()
    finally:
        page.close()
        page.deleteLater()


@pytest.mark.row(74)
def test_quiet_sources_and_empty_list_offer_everything(qapp: QApplication) -> None:
    quiet = AddableApp("discord.exe", "Discord", False)
    for available in ((), (quiet,)):
        page, commands = home(Picker(available=available))
        try:
            card = page.picker_card
            assert card.start.accessibleName() == pc_or_mac(
                "Caption everything the PC plays", "Caption everything the Mac plays"
            )
            card.start.click()
            assert commands.asked == [("start_captioning", (None,))]
        finally:
            page.deleteLater()


@pytest.mark.row(74)
def test_caption_badges_meet_text_contrast_in_every_window_theme(
    qapp: QApplication,
) -> None:
    page, _ = home(Picker())
    try:
        for look in THEMES.values():
            for palette in (look.dark, look.light):
                page.setStyleSheet(style.stylesheet(style.Theme(asdict(palette))))
                card = page.picker_card
                for badge, background in (
                    (card.nothing, palette.SURFACE_2),
                    (card.active, palette.SURFACE),
                    (card.start, palette.SUCCESS),
                ):
                    badge.ensurePolished()
                    ink = badge.palette().color(badge.foregroundRole()).name()
                    assert contrast(ink, background) >= AA_TEXT, (ink, background)
    finally:
        page.deleteLater()


def test_addable_rows_are_reused_when_available_apps_change(
    qapp: QApplication,
) -> None:
    """Changing the available app list reuses AddRow widgets instead of rebuilding them."""
    spotify = AddableApp("Spotify", "Spotify", True)
    zoom = AddableApp("Zoom", "Zoom", False)
    page, commands = home(Picker(available=(spotify, zoom)))
    try:
        card = page.picker_card
        first_slot = card.add_rows["Spotify"]
        second_slot = card.add_rows["Zoom"]
        assert first_slot.add.property("kind") == "primary"
        assert second_slot.add.property("kind") == "small"

        card.view.follow(Picker(captioned=(_row("Spotify"),), available=(zoom,)))
        assert list(card.add_rows) == ["Zoom"]
        assert card.add_rows["Zoom"] is first_slot
        assert first_slot.title.text() == "Zoom"
        assert first_slot.add.property("kind") == "small"
        assert first_slot.add.objectName() == "picker.add.Zoom"
        assert second_slot.isHidden()

        card.add_rows["Zoom"].add.click()
        assert commands.asked == [("add", ("Zoom",))]

        card.view.follow(Picker(available=(spotify, zoom)))
        assert card.add_rows["Spotify"] is first_slot
        assert card.add_rows["Zoom"] is second_slot
        assert first_slot.add.property("kind") == "primary"
        assert not second_slot.isHidden()
    finally:
        page.deleteLater()


@pytest.mark.row(75)
def test_home_live_row_shows_duration_saved_and_new_words_with_stable_geometry(
    qapp: QApplication,
) -> None:
    """2888: active rows show elapsed duration, saved and new-word counts without jumping."""
    live0 = replace(_row("discord"), live=LiveSessionStats(0, 0, 0))
    page, _ = home(Picker(captioned=(live0,)))
    try:
        page.resize(1000, 740)
        page.show()
        qapp.processEvents()
        row = page.picker_card.rows["discord"]
        assert row.live_meta is not None
        assert row.live_meta.isVisibleTo(page)
        assert row.live_meta.text() == "0 min · 0 saved · 0 new words"

        before_row_height = row.height()
        before_card_height = page.picker_card.height()
        before_captions_x = row.captions.geometry().x()
        before_stop_x = row.stop.geometry().x()

        live_later = replace(_row("discord"), live=LiveSessionStats(840, 3, 7))
        page.picker_card.view.follow(Picker(captioned=(live_later,)))
        qapp.processEvents()

        assert row.live_meta.text() == "14 min · 3 saved · 7 new words"
        assert row.height() == before_row_height
        assert page.picker_card.height() == before_card_height
        assert row.captions.geometry().x() == before_captions_x
        assert row.stop.geometry().x() == before_stop_x

        page.picker_card.view.follow(Picker(captioned=(_row("discord"),)))
        qapp.processEvents()
        assert not row.live_meta.isVisibleTo(page)
    finally:
        page.close()
        page.deleteLater()


def test_home_recent_shows_newest_three_all_of_history_and_stable_geometry(
    qapp: QApplication,
) -> None:
    """2888: Recent shows the newest three sessions, All of History, and updates without jumping."""
    page, _ = home(Picker())
    opened: list[str] = []
    history_clicks: list[bool] = []
    page.open_recent_session.connect(opened.append)
    page.open_history_wanted.connect(lambda: history_clicks.append(True))
    now = datetime(2026, 11, 30, 12, tzinfo=UTC)
    utc = QTimeZone(QByteArray(b"UTC"))

    def make_header(idx: int, *, saved: int = 0, new_words: int = 0) -> SessionHeader:
        return SessionHeader(
            id=f"recent-{idx}",
            started_at=f"2026-11-{29 - idx:02d}T19:15:00+00:00",
            ended_at=f"2026-11-{29 - idx:02d}T19:42:00+00:00",
            app_category="video",
            source_id="Video Player",
            languages="ja, en",
            title=f"Session {idx + 1}",
            notes="",
            keep=True,
            saved_count=saved,
            new_word_count=new_words,
            duration_minutes=27,
        )

    try:
        page.resize(1000, 740)
        page.show()
        assert len(page.recent_rows) == 1
        headers = tuple(make_header(i) for i in range(4))
        page.show_recent_sessions(headers, now=now, zone=utc)
        qapp.processEvents()

        assert page.recent_sessions.isVisibleTo(page)
        assert page.recent_title.text() == "Recent"
        assert page.all_history.isVisibleTo(page)
        assert page.all_history.text() == "All of History"
        visible = [slot for slot in page.recent_rows if slot.isVisibleTo(page)]
        assert len(visible) == 3
        assert [slot.title_label.text() for slot in visible] == [
            "Session 1",
            "Session 2",
            "Session 3",
        ]
        assert "27 min" in visible[0].meta_label.text()

        before_card_height = page.recent_sessions.height()
        before_heights = [slot.height() for slot in visible]

        updated = (make_header(0, saved=4, new_words=12), *headers[1:])
        page.show_recent_sessions(updated, now=now, zone=utc)
        qapp.processEvents()

        assert "4 saved" in visible[0].meta_label.text()
        assert "12 saved words" in visible[0].meta_label.text()
        assert page.recent_sessions.height() == before_card_height
        assert [slot.height() for slot in visible] == before_heights

        visible[1].click()
        assert opened == ["recent-1"]
        page.all_history.click()
        assert history_clicks == [True]
    finally:
        page.close()
        page.deleteLater()


@pytest.mark.row(78)
def test_home_recent_sits_above_sound_and_caption_windows_and_shows_language_tags(
    qapp: QApplication,
) -> None:
    """Row 78 + 3199 quick win 2: Recent arrives above Sound & Caption windows
    without shifting the top What-to-caption card and shows language pills."""

    actions = [QAction(t) for t in ("Pause captions", "Lock all", "Hide all")]
    pause, lock, hide = actions
    page = HomePage(
        PickerView(Picker(), Commands()),  # type: ignore[arg-type]
        pause,
        lock,
        hide,
        colours=("#4dd0e1", "#a5d66f"),
        sound=SoundView(Sound(), FakeSoundCommands()),
    )
    now = datetime(2026, 11, 30, 12, tzinfo=UTC)
    utc = QTimeZone(QByteArray(b"UTC"))
    headers = (
        SessionHeader(
            id="recent-ja",
            started_at="2026-11-29T19:15:00+00:00",
            ended_at="2026-11-29T19:42:00+00:00",
            app_category="video",
            source_id="Video Player",
            languages="ja, en",
            title="Evening lecture",
            notes="",
            keep=True,
            saved_count=2,
            new_word_count=5,
            duration_minutes=27,
        ),
        SessionHeader(
            id="recent-es",
            started_at="2026-11-28T19:15:00+00:00",
            ended_at="2026-11-28T19:30:00+00:00",
            app_category="browser",
            source_id="Web Browser",
            languages="es",
            title="News clip",
            notes="",
            keep=True,
            saved_count=0,
            new_word_count=3,
            duration_minutes=15,
        ),
    )
    try:
        page.resize(1000, 900)
        page.show()
        qapp.processEvents()
        assert page.sound is not None
        assert not page.recent_sessions.isVisibleTo(page)

        captioning_y_before = page.picker_card.captioning.mapTo(page, QPoint(0, 0)).y()

        page.show_recent_sessions(headers, now=now, zone=utc)
        qapp.processEvents()

        captioning_y_after = page.picker_card.captioning.mapTo(page, QPoint(0, 0)).y()
        sound_y_after = page.sound.mapTo(page, QPoint(0, 0)).y()
        lock_y_after = page.lock.mapTo(page, QPoint(0, 0)).y()
        recent_y = page.recent_sessions.mapTo(page, QPoint(0, 0)).y()

        assert captioning_y_after == captioning_y_before
        assert recent_y >= captioning_y_after + page.picker_card.captioning.height()
        assert recent_y + page.recent_sessions.height() <= sound_y_after
        assert recent_y + page.recent_sessions.height() <= lock_y_after

        visible = [slot for slot in page.recent_rows if slot.isVisibleTo(page)]
        assert len(visible) == 2
        assert [tag.text() for tag in visible[0].language_tags] == [
            "Japanese",
            "English",
        ]
        assert [tag.text() for tag in visible[1].language_tags] == ["Spanish"]
        assert all(tag.isVisibleTo(page) for tag in visible[0].language_tags)
    finally:
        page.close()
        page.deleteLater()


def test_home_recent_card_has_panel_border_matching_other_cards(
    qapp: QApplication,
) -> None:
    """2910 nit 2: Recent draws the same homePanel card border as other Home cards."""
    page, _ = home(Picker())
    now = datetime(2026, 11, 30, 12, tzinfo=UTC)
    utc = QTimeZone(QByteArray(b"UTC"))
    header = SessionHeader(
        id="recent-border-1",
        started_at="2026-11-29T19:15:00+00:00",
        ended_at="2026-11-29T19:42:00+00:00",
        app_category="video",
        source_id="Video Player",
        languages="ja, en",
        title="Evening lecture on idioms",
        notes="",
        keep=True,
        saved_count=1,
        new_word_count=2,
        duration_minutes=27,
    )
    try:
        palette = MARGIN.light
        page.setStyleSheet(style.stylesheet(style.Theme(asdict(palette), dark=False)))
        page.resize(1000, 740)
        page.show()
        page.show_recent_sessions((header,), now=now, zone=utc)
        qapp.processEvents()

        assert page.recent_sessions.property("homePanel") is True
        for panel in (page.picker_card.captioning, page.recent_sessions):
            image = panel.grab().toImage()
            border_pixel = image.pixelColor(image.width() // 2, 0).name()
            assert border_pixel == palette.BORDER.lower()
    finally:
        page.close()
        page.deleteLater()


def test_home_keeps_one_primary_button_before_and_after_first_session(
    qapp: QApplication,
) -> None:
    """2910 nit 4: Try it on a sample leads only before the first session."""
    page, _ = home(Picker(sample=Sample.OFFERED, had_session=False))
    try:
        card = page.picker_card
        assert card.sample_button.property("kind") == "startCaptioning"
        assert card.start.property("kind") != "startCaptioning"

        card.view.follow(Picker(sample=Sample.ENDED, had_session=False))
        assert card.start.property("kind") == "startCaptioning"
        assert card.sample_button.property("kind") != "startCaptioning"

        card.view.follow(Picker(sample=Sample.OFFERED, had_session=True))
        assert card.start.property("kind") == "startCaptioning"
        assert card.sample_button.property("kind") != "startCaptioning"

        # Showing Recent sessions on Home also marks a prior session.
        card.view.follow(Picker(sample=Sample.OFFERED, had_session=False))
        assert card.sample_button.property("kind") == "startCaptioning"
        page.show_recent_sessions(
            (
                SessionHeader(
                    id="recent-cta-1",
                    started_at="2026-11-29T19:15:00+00:00",
                    ended_at="2026-11-29T19:42:00+00:00",
                    app_category="video",
                    source_id="Video Player",
                    languages="zh, en",
                    title="First session",
                    notes="",
                    keep=True,
                ),
            )
        )
        assert card.start.property("kind") == "startCaptioning"
        assert card.sample_button.property("kind") != "startCaptioning"
    finally:
        page.close()
        page.deleteLater()


def test_playing_wave_show_event_reads_motion_preference_under_gc(
    qapp: QApplication,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """2935: showing Home's PlayingWave reads QStyleHints.accessibility() without
    dropping the temporary QStyleHints wrapper mid-chain under GC pressure."""
    spotify = AddableApp("Spotify", "Spotify", True)
    page, _ = home(Picker(available=(spotify,)))
    try:
        gc.collect()
        page.show()
        qapp.processEvents()
        captured = capsys.readouterr()
        assert "already deleted" not in captured.err
        wave = page.picker_card.add_rows["Spotify"]._wave
        assert wave is not None
        assert wave.isVisible()
        hints = QGuiApplication.styleHints()
        reduced = (
            hints.accessibility().motionPreference()
            is Qt.MotionPreference.ReducedMotion
        )
        assert wave.timer.isActive() is (not reduced)

        page.hide()
        qapp.processEvents()
        assert not wave.timer.isActive()
        del hints
        gc.collect()
        page.show()
        qapp.processEvents()
        captured = capsys.readouterr()
        assert "already deleted" not in captured.err
        assert wave.timer.isActive() is (not reduced)
    finally:
        page.close()
        page.deleteLater()


@pytest.mark.row(74)
def test_start_cta_hides_while_actively_listening_and_preserves_keyboard_focus(
    qapp: QApplication,
) -> None:
    """3206 / 3199 quick win 1: hide the competing 'Caption everything' CTA while
    actively listening, restore it when idle or not listening, and keep keyboard
    focus on a visible Home control when toggling."""
    from tests.ui_next.made_up import tab_stops

    discord = AddableApp("Discord", "Discord", True)
    spotify = AddableApp("Spotify", "Spotify", False)
    window = MainWindow(QAction("Quit"))
    page, _ = home(Picker(available=(discord, spotify)))
    window.add_page("home", "Home", page)
    try:
        window.resize(1000, 680)
        window.show()
        window.go_to("home")
        window.activateWindow()
        qapp.processEvents()
        card = page.picker_card

        # Idle: CTA is visible and focusable.
        assert card.start.isVisibleTo(page)
        assert card.start in tab_stops(window)
        card.start.setFocus(Qt.FocusReason.TabFocusReason)
        qapp.processEvents()
        assert qapp.focusWidget() is card.start

        # Actively listening: CTA hides, Pause + active row stay visible, and
        # keyboard focus moves cleanly to a visible enabled Home control.
        page.show_state(HomeState(ListeningState.LISTENING, chosen=True))
        card.view.follow(
            Picker(captioned=(_row("discord"),), available=(spotify,), listening=True)
        )
        qapp.processEvents()
        assert not card.start.isVisibleTo(page)
        assert page.state.pause.isVisibleTo(page)
        assert card.rows["discord"].isVisibleTo(page)
        assert card.start not in tab_stops(window)
        focused = qapp.focusWidget()
        assert focused is not None and focused is not card.start
        assert focused.isVisibleTo(window) and page.isAncestorOf(focused)
        QTest.keyClick(focused, Qt.Key.Key_Tab)
        next_focus = qapp.focusWidget()
        assert next_focus is not None and next_focus.isVisibleTo(window)

        # Not actively listening (e.g. paused): CTA returns.
        page.show_state(HomeState(ListeningState.LISTENING, chosen=True, paused=True))
        card.view.follow(
            Picker(captioned=(_row("discord"),), available=(spotify,), listening=False)
        )
        qapp.processEvents()
        assert card.start.isVisibleTo(page)

        # Back to idle: CTA remains visible and reachable by Tab.
        page.show_state(HomeState(ListeningState.NOT_CONNECTED, chosen=False))
        card.view.follow(Picker(available=(discord, spotify)))
        qapp.processEvents()
        assert card.start.isVisibleTo(page)
        assert card.start in tab_stops(window)
    finally:
        window.close()


def test_home_recent_and_just_ended_appear_above_fold_before_secondary_cards(
    qapp: QApplication,
) -> None:
    """3206 / 3199 quick win 2: Recent and Just ended sit above secondary lower
    utility cards (Sound, Caption windows) and visibly within the initial 680 px
    MainWindow viewport height."""
    from tests.ui_next.made_up import tab_stops

    theme = style.Theme(asdict(MARGIN.light), MARGIN.heading_family, dark=False)
    style.use(theme)
    apps = tuple(
        AddableApp(name, name, name in ("Discord", "Spotify"))
        for name in ("Discord", "Spotify", "Steam", "Video Player", "Web Browser")
    )
    actions = [QAction(t) for t in ("Pause captions", "Lock all", "Hide all")]
    pause, lock, hide = actions
    page = HomePage(
        PickerView(Picker(available=apps), Commands()),  # type: ignore[arg-type]
        pause,
        lock,
        hide,
        colours=("#4dd0e1", "#a5d66f"),
        sound=SoundView(Sound(), FakeSoundCommands()),
    )
    window = MainWindow(QAction("Quit"))
    window.add_page("home", "Home", page)
    now = datetime(2026, 11, 30, 12, tzinfo=UTC)
    utc = QTimeZone(QByteArray(b"UTC"))
    headers = tuple(
        SessionHeader(
            id=f"recent-fold-{i}",
            started_at=f"2026-11-{29 - i:02d}T19:15:00+00:00",
            ended_at=f"2026-11-{29 - i:02d}T19:42:00+00:00",
            app_category="video",
            source_id="Video Player",
            languages="ja, en",
            title=f"Evening lecture {i + 1}",
            notes="",
            keep=True,
            saved_count=2,
            new_word_count=5,
            duration_minutes=27,
        )
        for i in range(3)
    )
    try:
        window.set_theme(theme)
        window.resize(1000, 680)
        window.show()
        window.go_to("home")
        qapp.processEvents()
        page.show_just_ended(JustEndedSession("recent-fold-0", 2, 5))
        page.show_recent_sessions(headers, now=now, zone=utc)
        qapp.processEvents()

        viewport = page.viewport()
        assert viewport.height() <= 680
        assert page.sound is not None
        assert page.recent_sessions.isVisibleTo(page)
        assert page.just_ended.isVisibleTo(page)
        assert page.just_ended_review.isVisibleTo(page)
        assert page.recent_rows[0].isVisibleTo(page)

        recent_top = page.recent_sessions.mapTo(viewport, QPoint(0, 0)).y()
        recent_bottom = recent_top + page.recent_sessions.height()
        just_ended_bottom = (
            page.just_ended.mapTo(viewport, QPoint(0, 0)).y() + page.just_ended.height()
        )
        first_row_bottom = (
            page.recent_rows[0].mapTo(viewport, QPoint(0, 0)).y()
            + page.recent_rows[0].height()
        )
        sound_top = page.sound.mapTo(viewport, QPoint(0, 0)).y()
        lock_top = page.lock.mapTo(viewport, QPoint(0, 0)).y()

        # Recent + Just ended + first session row all fit above the 680 px fold
        # and sit strictly above Sound & Caption windows.
        assert recent_top >= 0
        assert just_ended_bottom <= viewport.height()
        assert first_row_bottom <= viewport.height()
        assert recent_bottom <= sound_top
        assert recent_bottom <= lock_top

        # Tab order matches the top-to-bottom layout: Recent controls come
        # before Sound and Caption windows.
        stops = tab_stops(window)
        assert stops.index(page.just_ended_review) < stops.index(page.sound.speakers)
        assert stops.index(page.recent_rows[0]) < stops.index(page.lock)

        # Active listening with 3 recent rows also keeps Recent above the fold.
        page.show_state(HomeState(ListeningState.LISTENING, chosen=True))
        page.picker_card.view.follow(
            Picker(
                captioned=(_row("discord"),),
                available=apps[1:],
                listening=True,
            )
        )
        qapp.processEvents()
        active_recent_top = page.recent_sessions.mapTo(viewport, QPoint(0, 0)).y()
        active_first_row_bottom = (
            page.recent_rows[0].mapTo(viewport, QPoint(0, 0)).y()
            + page.recent_rows[0].height()
        )
        active_sound_top = page.sound.mapTo(viewport, QPoint(0, 0)).y()
        assert active_recent_top >= 0
        assert active_first_row_bottom <= viewport.height()
        assert active_recent_top + page.recent_sessions.height() <= active_sound_top
    finally:
        window.close()
        style.use(style.Theme())
