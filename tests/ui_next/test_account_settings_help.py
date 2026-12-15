"""Account, Settings and Help in the new main window (project 109's
structure, section 7; build step 6): today's pages' commands and states,
in the new interface's words - caption windows, Home, Words. Made-up
names only; offscreen."""

import re
import sys
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import (
    QAction,
    QDesktopServices,
    QFocusEvent,
    QKeyEvent,
)
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from polyglotic_desktop import os_words
from polyglotic_desktop.core.learning.languages import LearningLanguages, Tier
from polyglotic_desktop.core.listening.check import (
    Facts,
    Problem,
    SourceActivity,
    Step,
    Ticked,
)
from polyglotic_desktop.core.listening.dictation_keys import (
    DictationKey,
    refusal,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.shared.papers import (
    CANCEL_SUBSCRIPTION,
    PRIVACY_NOTICE,
    TESTER_AGREEMENT,
    WITHDRAW_PURCHASE,
)
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next import account_page, help_page
from polyglotic_desktop.ui_next.account_page import AccountPage
from polyglotic_desktop.ui_next.dictation_key import key_words
from polyglotic_desktop.ui_next.help_page import HelpPage, Topic
from polyglotic_desktop.ui_next.learning_page import LearningPage
from polyglotic_desktop.ui_next.os_words import hotkeys_here as keys
from polyglotic_desktop.ui_next.os_words import pc_mac_or_linux
from polyglotic_desktop.ui_next.settings_page import ROW_ORDER, SettingsPage
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.learning import LanguageCard
from polyglotic_desktop.ui_next.views.panels import (
    LookView,
)
from polyglotic_desktop.ui_next.views.words import LevelLine

APP = SourceId("app-1")


@pytest.fixture(autouse=True)
def windows_deleted(qapp: QApplication) -> Iterator[None]:
    """Every window a test makes is deleted after it. A page kept alive to
    the end of the run (its signals' lambdas hold it) is destroyed after the
    application, and the process can end with an error once every test has
    passed (CI, 2026-11-07)."""
    before = set(QApplication.topLevelWidgets())
    yield
    for widget in QApplication.topLevelWidgets():
        if widget not in before:
            widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def settle() -> None:
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def texts(page: QWidget) -> list[str]:
    """Every label's and button's words on a page - and each help topic's."""
    found = [w.text() for w in page.findChildren(QLabel)]
    found += [w.text() for w in page.findChildren(QPushButton)]
    return found


# -- Account ---------------------------------------------------------------------------


def test_account_signed_out_offers_sign_in_and_no_deletion(qapp: QApplication) -> None:
    page = AccountPage()
    page.show()
    settle()
    assert page.sign_in_button.isVisible() and not page.sign_out_button.isVisible()
    assert not page.delete_learning.isEnabled()
    assert "sign in with your email to listen" in page.state.text()
    assert not page.account_id.isVisible()
    page.close()


@pytest.mark.parametrize("email", [False, True])
def test_home_and_account_say_the_same_when_signed_out(
    qapp: QApplication, email: bool
) -> None:
    """polyglotic-hq 228 (224's finding 4): Home's line trailed off on a
    possessive ("... or your Plus email's") while Account's read well. One
    string now says what signing in needs, in both."""
    from polyglotic_desktop.ui_next.home import StateCard
    from polyglotic_desktop.ui_next.views.home import HomeState, ListeningState

    card = StateCard(QAction("Pause captions"))
    card.use_email_sign_in(email)
    card.show_state(HomeState(ListeningState.SIGN_IN_NEEDED, chosen=True))
    needed = (
        "sign in with your email to listen"
        if email
        else "you need a code from us: an invite, or the one in your Plus email"
    )
    assert card.title_label.text() == "Not signed in"
    assert card.detail.text() == needed
    page = AccountPage()
    page.use_email_sign_in(email)
    assert page.state.text() == f"Not signed in — {needed}."
    assert page.restore_purchase.isVisible() is email
    page.deleteLater()
    card.deleteLater()


def test_account_signed_in_shows_the_start_of_the_account_id(
    qapp: QApplication,
) -> None:
    page = AccountPage()
    page.show()
    page.set_signed_in(True)
    page.show_account("3f9c2a7e-0000-made-up")
    settle()
    assert page.sign_out_button.isVisible() and not page.sign_in_button.isVisible()
    assert page.delete_learning.isEnabled()
    assert "3f9c2a7e." in page.account_id.text()
    assert "0000" not in page.account_id.text()
    page.set_signed_in(False)  # signing out forgets it
    assert not page.account_id.isVisible()
    page.close()


def test_signed_in_account_offers_i_have_a_code(qapp: QApplication) -> None:
    """polyglotic-hq 185: the code from a Plus email goes onto this account."""
    page = AccountPage()
    assert page.have_code_button.isHidden()  # signed out: Sign in takes any code
    page.set_signed_in(True)
    assert not page.have_code_button.isHidden()
    assert page.have_code_button.text() == "Redeem a code"


def test_accounts_buttons_run_the_commands_main_connects(qapp: QApplication) -> None:
    page = AccountPage()
    assert page.your_data.text() == "Choose shared data"
    ran: list[str] = []
    for action in (page.sign_in, page.your_data, page.delete_learning):
        action.triggered.connect(lambda _=False, a=action: ran.append(a.objectName()))
    page.set_signed_in(True)
    report = QAction("Report a problem…")
    report.setObjectName("feedback.problem")
    report.triggered.connect(lambda: ran.append("report"))
    page.add_feedback(report)
    for name in ("account.your_data", "account.delete_learning", "feedback.problem"):
        button = page.findChild(QPushButton, name)
        assert button is not None, name
        button.click()
    assert ran == ["account.your_data", "account.delete_learning", "report"]


def test_accounts_items_that_open_a_dialog_end_in_one_ellipsis(
    qapp: QApplication,
) -> None:
    """polyglotic-hq 228 (224's finding 8): "Delete learning data..." used
    three dots where the app's other items ("Report a problem…", "Save
    transcript as…") use the one character."""
    page = AccountPage()
    page.set_signed_in(True)
    texts = [button.text() for button in page.findChildren(QPushButton)]
    assert "Delete learning data…" in texts
    assert not [text for text in texts if text.endswith("...")]


@pytest.mark.parametrize(("mac", "device"), [(False, "PC"), (True, "Mac")])
def test_account_says_deleting_the_local_learning_data_is_optional(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    mac: bool,
    device: str,
) -> None:
    """The deletion dialog always deletes the server copy; its unticked box
    separately offers to delete the copy on this PC or Mac."""
    monkeypatch.setattr(
        account_page, "pc_or_mac", lambda pc, on_mac: on_mac if mac else pc
    )
    page = AccountPage()
    learning = next(
        label.text()
        for label in page.findChildren(QLabel)
        if "We keep the words you look up" in label.text()
    )
    assert (
        "delete this data for every language from our server, and choose whether "
        f"to also delete it from this {device}."
    ) in learning


def opened_by(
    page: QWidget, names: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    """The addresses `page`'s buttons named `names` open, in order."""
    opened: list[str] = []
    monkeypatch.setattr(
        QDesktopServices, "openUrl", lambda url: opened.append(url.toString())
    )
    for name in names:
        button = page.findChild(QPushButton, name)
        assert button is not None, name
        button.click()
    return opened


def test_account_opens_the_privacy_notice_and_the_tester_agreement(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """polyglotic-hq 185: in the browser, never inside the app."""
    names = ("account.privacy_notice", "account.tester_agreement")
    assert opened_by(AccountPage(), names, monkeypatch) == [
        PRIVACY_NOTICE,
        TESTER_AGREEMENT,
    ]


@pytest.mark.parametrize("market", ["DE", "NO", "GB", "CH"])
def test_account_offers_purchase_rights_in_each_covered_market(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, market: str
) -> None:
    page = AccountPage()
    page.set_market(market)
    assert opened_by(
        page,
        ("account.cancel_subscription", "account.withdraw_purchase"),
        monkeypatch,
    ) == [CANCEL_SUBSCRIPTION, WITHDRAW_PURCHASE]
    assert (CANCEL_SUBSCRIPTION, WITHDRAW_PURCHASE) == (
        "https://polyglotic.io/refunds/#cancel",
        "https://polyglotic.io/refunds/",
    )


def test_account_hides_purchase_rights_outside_covered_markets(
    qapp: QApplication,
) -> None:
    page = AccountPage()
    page.set_market("AU")
    assert page.purchase_rights.isHidden()


# -- Settings --------------------------------------------------------------------------


PAGES: list[SettingsPage] = []
"""Settings pages made, deleted after their test (`settings_deleted`)."""


@pytest.fixture(autouse=True)
def settings_deleted() -> Iterator[None]:
    """A Settings page deleted at the end of its test, its caption panels
    with it - not left to the interpreter's exit, where panels still bound to
    their views crashed Linux's run now and then (261)."""
    yield
    while PAGES:
        page = PAGES.pop()
        if shiboken6.isValid(page):
            page.close()
            shiboken6.delete(page)


def settings_page() -> SettingsPage:
    page = SettingsPage(look=LookView(CaptionLook()))
    PAGES.append(page)
    return page


def test_settings_say_light_or_dark_and_ask_for_a_change(qapp: QApplication) -> None:
    """Light or dark is the window's one look choice: Glaze and Signal went
    with the flattened Settings (decision 0306)."""
    page = settings_page()
    page.show_window_theme("light")
    assert page.window_theme.value() == "light"
    assert not hasattr(page, "theme") and not hasattr(page, "theme_chosen")
    chosen: list[str] = []
    page.window_theme_chosen.connect(chosen.append)
    page.window_theme.choose("system")
    assert chosen == ["system"]


def test_settings_show_the_notices_in_app_language(
    qapp: QApplication,
) -> None:
    """App's About row holds the notices and this copy's version."""
    page = settings_page()
    page.show()
    page.show_section("app_language")
    settle()
    assert not page.notices.isVisible() and not page.version.isVisible()
    page.set_notices("notices")
    page.set_version("0.2.0", "win-x64-alpha")
    assert page.notices.isVisible() and page.version.isVisible()
    assert page.version.text() == "Version 0.2.0 (win-x64-alpha)."
    about = page.findChild(QWidget, "settings.about")
    assert about is not None and about.isVisible()
    for line in (page.notices, page.version):
        assert about.isAncestorOf(line)
    assert not hasattr(page, "update_now") and not hasattr(page, "check_now")
    page.show_rows()
    assert not about.isVisible()
    page.close()


def test_the_first_run_questions_again_are_split_where_each_belongs(
    qapp: QApplication,
) -> None:
    """Settings' "Ask me the first-run questions again" asked the level and
    what's shared, one after the other (polyglotic-hq 248's 1.4, 262): the
    level is Learning's, on the language in use's card; what's shared is
    Account's. Settings asks neither."""
    page = settings_page()
    assert not hasattr(page, "ask_again") and not hasattr(page, "first_run_again")
    texts = [b.text() for b in page.findChildren(QPushButton)]
    assert "Ask me the first-run questions again" not in texts
    page.close()
    learning = LearningPage()
    languages = LearningLanguages("zh")
    card = LanguageCard(
        "zh", Tier.FULL, main=True, running=True, level=LevelLine(False)
    )
    learning.show_learning(languages, (card,), "zh")
    wanted: list[str] = []
    learning.level_wanted.connect(lambda *_: wanted.append("level"))
    (shown,) = learning.cards
    assert shown.change_level is not None
    shown.change_level.click()  # its level list (1032 §2), a level chosen
    assert shown.levels is not None and shown.levels.isVisible()
    shown.levels.actions()[0].trigger()
    shown.levels.close()
    account = AccountPage()
    account.your_data.triggered.connect(lambda: wanted.append("share"))
    account.set_signed_in(True)
    account.your_data.trigger()
    assert wanted == ["level", "share"]
    for made in (learning, account):  # not left to the interpreter's exit
        shiboken6.delete(made)


def test_settings_speak_of_the_caption_windows(qapp: QApplication) -> None:
    page = settings_page()
    for key in (*ROW_ORDER, "captions"):  # the details made when first shown
        page.show_section(key)
    words = " ".join(texts(page))
    assert "Lock all caption windows" in words  # not today's "Lock overlays"
    assert "Pause captions" in words
    assert "overlay" not in words.lower()


# -- Help ------------------------------------------------------------------------------


def facts_with(quiet: bool) -> Facts:
    now = time.monotonic()
    last = now - 60 if quiet else now - 1
    return Facts(
        now=now,
        connection="listening",
        paused=False,
        overlays_hidden=False,
        ticked=[Ticked(APP, "Video Player", "app")],
        activity={APP: SourceActivity(now - 300, now - 200, last, last)},
        last_caption=last,
    )


def test_help_runs_the_check_and_says_the_fix(qapp: QApplication) -> None:
    quiet = True
    page = HelpPage(lambda: facts_with(quiet))
    page.show()
    settle()
    assert page.rows[Step.TICKED].text().endswith("Video Player is added on Home")
    assert "quiet" in page.rows[Step.SOUND].text()
    assert page.fixes[Step.SOUND].isVisible()
    quiet = False
    page.check_again.click()
    assert page.marks[Step.SOUND].text() == "✓"
    assert not page.fixes[Step.SOUND].isVisible()
    reports: list[str] = []
    page.report_wanted.connect(reports.append)
    page.report.click()
    assert reports and "Video Player" not in reports[0]  # ticks and crosses only
    page.close()


def test_help_speaks_of_caption_windows_home_and_words(qapp: QApplication) -> None:
    """The glossary's words (DOMAIN.md): no overlays, no Audio, Languages,
    Captions or Vocabulary pages - they're Home, the caption windows' own
    settings and Words now."""
    page = HelpPage(lambda: facts_with(True))
    every = [t for p in Problem for t in help_page.problem(p, "Video Player")]
    every += texts(page)
    joined = " ".join(every)
    # Home has no tick boxes: an app is added with "+" (135, 2026-11-07);
    # "Captions >" was the old page, Settings > Captions is today's (261)
    without = joined.replace("Settings > Captions >", "")
    for old in ("overlay", "on Audio", "Vocabulary", "Captions >", "on Languages"):
        assert old not in without, old
    for old in ("ticked", "tick an app", "tick up to", "you tick", "tick the app"):
        assert old not in joined, old
    assert "Home" in joined and "caption window" in joined


def test_dictation_key_is_in_keyboard_shortcuts(qapp: QApplication) -> None:
    page = settings_page()
    assert page.rows["keyboard_shortcuts"].isAncestorOf(page.dictation_key)


def test_help_opens_the_privacy_notice_and_tester_agreement(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = HelpPage(lambda: facts_with(True))
    names = ("help.privacy_notice", "help.tester_agreement")
    assert opened_by(page, names, monkeypatch) == [PRIVACY_NOTICE, TESTER_AGREEMENT]


# The ruled "What we keep" answer (1882; RULES #28, #60, the ruling of
# 2026-12-05): sharing as chosen, transcripts and recordings kept or
# deleted as chosen - not "only if you turn them on", not "until you quit".
# It names the Account page's own button, "Choose shared data" (910's name;
# main's 2030, carried by the forward merge of 0.1.17).
WHAT_WE_KEEP_PC = (
    "Only speech leaves this PC. Our server turns it into captions and "
    "translations and doesn't store them or the audio. Your transcripts and "
    "recordings stay on this PC, kept or deleted as you choose. We keep your "
    "account, your minutes, a record of each session (never what was said) "
    "and the words you look up, save or mark. You choose what's shared in "
    "Account > Choose shared data. The privacy notice has the rest."
)
WHAT_WE_KEEP_MAC = WHAT_WE_KEEP_PC.replace("this PC", "this Mac")
_UNTIL_YOU_QUIT = (
    "Only speech leaves this {machine}. Our server turns it into captions and "
    "translations and doesn't store them or the audio. Your transcript stays "
    "on this {machine} until you quit, unless you save it. We keep your account, "
    "your minutes, a record of each session (never what was said) and the "
    "words you look up, save or mark. "
)
# The sources the ruled answer replaced (1882), main's 2030 wording of the
# same answer, and 1882's first naming of the button: no catalogue keeps them.
OLD_WHAT_WE_KEEP = tuple(
    old.replace("{machine}", machine)
    for machine in ("PC", "Mac")
    for old in (
        _UNTIL_YOU_QUIT + "Usage statistics and word counts are shared only if "
        "you turn them on (Account > Choose what to share). The privacy notice "
        "has the rest.",
        _UNTIL_YOU_QUIT + "You choose what's shared in Account > Choose shared "
        "data. The privacy notice has the rest.",
        WHAT_WE_KEEP_PC.replace("this PC", "this {machine}").replace(
            "Choose shared data", "Choose what to share"
        ),
    )
)


ROOT = Path(__file__).resolve().parents[2]
INACTIVE = ("obsolete", "vanished")


def test_no_catalogue_keeps_the_old_what_we_keep() -> None:
    # polyglotic_en.ts holds English's plural forms only (translations/README.md)
    catalogues = sorted(
        path
        for path in (ROOT / "translations").glob("polyglotic_*.ts")
        if path.name != "polyglotic_en.ts"
    )
    assert len(catalogues) == 21
    for catalogue in catalogues:
        active = {}
        for message in ElementTree.parse(catalogue).iter("message"):
            translation = message.find("translation")
            if translation is None or translation.get("type") in INACTIVE:
                continue
            active[message.findtext("source")] = translation
        for old in OLD_WHAT_WE_KEEP:
            assert old not in active, catalogue.name
        for retired in (WHAT_WE_KEEP_PC, WHAT_WE_KEEP_MAC):
            assert retired not in active, catalogue.name


def test_help_opens_the_servers_status_page_beside_check_again(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Polyglotic-hq 563 (540's status page): whether the server is up,
    from outside the app, a click from the check."""
    page = HelpPage(lambda: facts_with(True))
    assert page.status_page.text() == "Server status"
    assert opened_by(page, ("help.status_page",), monkeypatch) == [
        "https://polyglotic.io/status/"
    ]
    page.close()
    page.deleteLater()


@pytest.mark.parametrize(
    ("platform", "restart"),
    [
        ("win32", "Quit from the tray"),
        ("darwin", "Quit from the menu bar"),
        ("linux", "Quit Polyglotic"),
    ],
)
def test_help_explains_how_to_recover_a_stopped_microphone(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, platform: str, restart: str
) -> None:
    monkeypatch.setattr(os_words, "on_a_mac", lambda: platform == "darwin")
    monkeypatch.setattr(os_words, "on_linux", lambda: platform == "linux")
    mic = SourceId("mic")
    facts = facts_with(False)
    facts = replace(
        facts,
        ticked=[Ticked(mic, "Microphone", "mic")],
        activity={mic: SourceActivity(facts.now - 1, stopped=True)},
    )
    page = HelpPage(lambda: facts)
    page.show()
    settle()
    assert "stopped hearing your microphone" in page.rows[Step.SOUND].text()
    assert page.fixes[Step.SOUND].isVisible()
    assert page.fixes[Step.SOUND].text().startswith(restart)


def test_a_help_topic_opens_and_closes(qapp: QApplication) -> None:
    topic = Topic("What we keep", "Speech is sent to our server.")
    topic.show()
    assert topic.text.isHidden() and topic.title.text().startswith("▸")
    topic.title.click()
    assert not topic.text.isHidden() and topic.title.text().startswith("▾")
    topic.title.click()
    assert topic.text.isHidden()
    topic.close()


@pytest.fixture
def pc(monkeypatch: pytest.MonkeyPatch) -> None:
    """The key's words and the box as on a PC, whatever this machine is
    (a Mac's: `test_dictation_key_on_a_mac`)."""
    monkeypatch.setattr(os_words, "on_a_mac", lambda: False)


def test_settings_hide_dictation_where_the_os_has_none(
    qapp: QApplication,
) -> None:
    """Hiding dictation leaves the other rows available."""
    page = settings_page()
    page.show_section("dictation")
    page.offer_dictation(False)
    assert page.dictation_card.isHidden()
    assert page.hold_keys.isHidden()
    assert not any(
        page.rows[key].isHidden() for key in ROW_ORDER if key != "recording_mode"
    )
    page.offer_dictation(True)
    assert not page.dictation_card.isHidden()
    assert not page.hold_keys.isHidden()


def test_settings_turn_dictation_on_and_choose_its_key(
    qapp: QApplication, pc: None
) -> None:
    """Dictation's card (polyglotic-hq 283): off until turned on; each change
    asked for as the settings name it; a key another program has said. Its
    language list and Australian spelling were retired (1663 U4)."""
    page = settings_page()
    page.show_section("dictation")
    page.show()
    settle()
    assert not page.dictation_on.switch.isChecked()
    assert page.dictation_key.text() == "Right Ctrl"  # polyglotic-hq 289
    assert page.dictation_on.detail.text().startswith("Hold Right Ctrl and speak")
    assert not hasattr(page, "dictation_language")  # it hears Detect
    assert not hasattr(page, "dictation_australian")
    assert page.dictation_key_note.isHidden()
    asked: list[dict[str, object]] = []
    page.dictation_changes.connect(asked.append)
    page.dictation_on.switch.click()
    assert asked == [{"dictation": True}]
    page.show_dictation(True, "pause", taken=True)
    assert page.dictation_key.text() == "Pause"
    assert page.dictation_on.detail.text().startswith("Hold Pause and speak")
    assert (
        page.dictation_key_note.text() == "Another program has Pause: choose another."
    )
    assert len(asked) == 1  # shown quietly: nothing asked again
    page.show_dictation(True, "pause", taken=False)
    assert page.dictation_key_note.isHidden()
    page.close()


def press(box: QWidget, key: Qt.Key, scan: int = 0, vk: int = 0) -> None:
    """A key going down and up in the box, as Qt would hand it over: no
    key is pressed on the PC."""
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(
            box, QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier, scan, vk, 0)
        )


def key_event(kind: QEvent.Type, key: Qt.Key, scan: int = 0, vk: int = 0) -> QKeyEvent:
    return QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier, scan, vk, 0)


def test_settings_say_when_the_os_doesnt_let_dictation_type(
    qapp: QApplication,
) -> None:
    """polyglotic-hq 438: a Mac without the Accessibility permission -
    Settings > Dictation says why nothing is typed and where to allow it,
    with a way to System Settings; asked again each time it shows, so it
    goes once the learner has given it. Windows asks nothing: never shown."""
    page = settings_page()
    page.show_section("dictation")
    page.show()
    settle()
    assert not page.typing_not_allowed.isVisible()  # no permission asked here
    allowed = [False]
    page.typing_allowed = lambda: allowed[0]
    page.hide()
    page.show()
    settle()
    assert page.typing_not_allowed.isVisible()
    words = " ".join(texts(page.typing_not_allowed))
    assert "Privacy & Security" in words and "Accessibility" in words
    opened: list[bool] = []
    page.typing_settings_wanted.connect(lambda: opened.append(True))
    page.typing_settings.click()
    assert opened == [True]
    allowed[0] = True  # given in System Settings meanwhile
    page.hide()
    page.show()
    settle()
    assert not page.typing_not_allowed.isVisible()
    allowed[0] = False  # taken away: dictation's sign says so, then Settings
    page.show_typing_permission()
    assert page.typing_not_allowed.isVisible()


def test_settings_dictation_key_is_pressed_in_a_box(
    qapp: QApplication, pc: None
) -> None:
    """polyglotic-hq 289: click the key, press the one you want - taken if
    nothing refuses it, refused with why if something does, Reset back to
    Right Ctrl; the dictation key let go meanwhile."""
    page = settings_page()
    page.show_section("dictation")
    page.show()
    settle()
    wanted: list[str] = []
    listening: list[bool] = []
    page.dictation_key_wanted.connect(wanted.append)
    page.dictation_key_listening.connect(listening.append)
    box = page.dictation_key

    def down(key: Qt.Key, scan: int = 0, vk: int = 0) -> None:
        QApplication.sendEvent(box, key_event(QEvent.Type.KeyPress, key, scan, vk))

    def up(key: Qt.Key, scan: int = 0, vk: int = 0) -> None:
        QApplication.sendEvent(box, key_event(QEvent.Type.KeyRelease, key, scan, vk))

    # Ctrl + Alt + D
    box.click()
    assert box.listening and listening == [True]
    assert box.text().startswith("Press a key or combination")
    down(Qt.Key.Key_Control, 0x1D)
    down(Qt.Key.Key_Alt, 0x38)
    down(Qt.Key.Key_D, 0x20, 0x44)
    assert not box.listening and listening == [True, False]
    assert wanted == ["ctrl+alt+d"]
    up(Qt.Key.Key_D)  # what's let go after isn't another key
    up(Qt.Key.Key_Alt)
    up(Qt.Key.Key_Control)
    assert wanted == ["ctrl+alt+d"]

    # Right Ctrl alone, by its side: down and up with nothing between
    page.show_dictation(True, "ctrl+alt+d")
    assert box.text() == "Ctrl + Alt + D"
    box.click()
    down(Qt.Key.Key_Control, 0x11D)
    up(Qt.Key.Key_Control, 0x11D)
    assert wanted[-1] == "right_ctrl"

    # A typing key is accepted for use in Polyglotic's windows.
    box.click()
    press(box, Qt.Key.Key_A, 0x1E, 0x41)
    assert wanted == ["ctrl+alt+d", "right_ctrl", "a"]
    assert page.dictation_key_note.isHidden()
    # one of the app's own hotkeys (Settings > App lists them): with Shift
    # on Linux (570)
    box.click()
    down(Qt.Key.Key_Control, 0x1D)
    down(Qt.Key.Key_Alt, 0x38)
    if sys.platform.startswith("linux"):
        down(Qt.Key.Key_Shift, 0x2A)
    down(Qt.Key.Key_L, 0x26, 0x4C)
    assert page.dictation_key_note.text() == (
        "That's one of Polyglotic's own hotkeys: choose another."
    )
    if sys.platform.startswith("linux"):
        up(Qt.Key.Key_Shift, 0x2A)
    up(Qt.Key.Key_Alt)
    up(Qt.Key.Key_Control)
    # Left Shift alone
    box.click()
    down(Qt.Key.Key_Shift, 0x2A)
    up(Qt.Key.Key_Shift, 0x2A)
    assert "only Right Ctrl or Ctrl + Win work" in page.dictation_key_note.text()
    # Punctuation is accepted and survives reloading the settings.
    box.click()
    press(box, Qt.Key.Key_Semicolon, 0x27, 0xBA)
    assert wanted[-1] == "semicolon" and page.dictation_key_note.isHidden()
    stored = AppSettings.from_stored({"dictation_key": wanted[-1]})
    assert stored.dictation_key == "semicolon"
    page.show_dictation(True, stored.dictation_key)
    assert box.text() == ";"
    assert page.dictation_on.detail.text() == (
        "Hold ; and speak in Polyglotic's windows. Let go to type."
    )
    # An unrecognized key still has its own message.
    box.click()
    press(box, Qt.Key.Key_unknown, 0, 0)
    assert page.dictation_key_note.text() == (
        "Polyglotic can't use that key: choose another."
    )
    box.click()
    press(box, Qt.Key.Key_Escape, 0x01, 0x1B)
    assert not box.listening and box.text() == ";"
    assert wanted == ["ctrl+alt+d", "right_ctrl", "a", "semicolon"]
    # F9, a key on its own, clears the note
    box.click()
    press(box, Qt.Key.Key_F9, 0x43, 0x78)
    assert wanted[-1] == "f9" and page.dictation_key_note.isHidden()

    # another program has it: the one before kept, and said so
    page.dictation_key_not_taken("f9")
    assert page.dictation_key_note.text() == ("Another program has F9: kept ;.")
    # Reset: back to Right Ctrl
    assert page.dictation_key_reset.isEnabled()
    page.dictation_key_reset.click()
    assert wanted[-1] == "right_ctrl"
    page.show_dictation(True, "right_ctrl")
    assert not page.dictation_key_reset.isEnabled()  # it's Right Ctrl already
    page.close()


def test_the_dictation_key_box_takes_tab_and_stops_when_left(
    qapp: QApplication,
) -> None:
    page = settings_page()
    page.show_section("dictation")
    page.show()
    settle()
    wanted: list[str] = []
    page.dictation_key_wanted.connect(wanted.append)
    box = page.dictation_key
    box.click()
    QApplication.sendEvent(
        box,
        QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.ControlModifier
        ),
    )
    # The box catches Tab before it moves the focus.
    assert not box.listening and wanted == ["tab"]
    assert page.dictation_key_note.isHidden()
    box.click()
    QApplication.sendEvent(box, QFocusEvent(QEvent.Type.FocusOut))
    assert not box.listening
    listening: list[bool] = []
    page.dictation_key_listening.connect(listening.append)
    box.click()
    page.show_section("look")  # its section hidden: it stops listening
    assert not box.listening and listening == [True, False]
    page.close()


def test_the_check_lines_words_start_in_one_column(qapp: QApplication) -> None:
    """✓ ✗ and – are each a different width: as the first characters of a
    line's own text they started its words 2 to 4 px apart from row to row
    (polyglotic-hq 376, 403). The mark has a column of its own."""
    page = HelpPage(lambda: facts_with(True))
    page.resize(760, 600)
    page.show()
    settle()
    marks = {page.marks[step].text() for step in Step}
    assert len(marks) >= 2  # more than one mark on show
    starts = {page.rows[step].mapTo(page, QPoint(0, 0)).x() for step in Step}
    assert len(starts) == 1
    (start,) = starts
    for step in Step:
        assert page.marks[step].geometry().right() < page.rows[step].geometry().left()
        if not page.fixes[step].isHidden():  # under the words, not the mark
            assert page.fixes[step].mapTo(page, QPoint(0, 0)).x() == start
        assert page.rows[step].accessibleName().startswith(page.marks[step].text())
    # (the autouse fixture deletes the page)


def test_help_names_only_the_hotkeys_that_work(qapp: QApplication) -> None:
    """polyglotic-hq 400 (found by 398): Help's Set up and its check said
    "Lock all (Ctrl+Alt+L)", "press Ctrl+Alt+P" and "Press Ctrl+Alt+H" in a
    build whose hotkeys did nothing (398's preview build registers none);
    now only the hotkeys that work are named - all or none in a passage."""
    now = time.monotonic()
    speech = {APP: SourceActivity(now - 300, now - 200, now - 1, now - 20)}
    no_captions = replace(facts_with(False), activity=speech, last_caption=None)
    paused = replace(no_captions, paused=True)
    hidden = replace(no_captions, overlays_hidden=True)
    facts = [paused]
    page = HelpPage(lambda: facts[0])
    page.show()
    settle()

    def said() -> str:
        return " ".join(f.text() for f in page.fixes.values())

    assert keys("Ctrl+Alt+P") in said()
    page.show_hotkeys([])  # none works
    assert keys("Ctrl+Alt+L")[:-1] not in said(), said()
    # Linux names Home alone: GNOME has no tray without an extension (571)
    in_menu = pc_mac_or_linux(" or in the tray menu", " or in the menu bar's menu", "")
    or_menu = pc_mac_or_linux(" or the tray menu", " or the menu bar's menu", "")
    assert f"Choose Resume on Home{in_menu}." in said()
    facts[0] = hidden
    page.check_again.click()
    assert keys("Ctrl+Alt+L")[:-1] not in said(), said()
    assert f"Use Hide all on Home{or_menu}." in said()

    page.show_hotkeys(["L", "H"])  # Pause captions' is another app's
    assert keys("Ctrl+Alt+P") not in said()
    assert keys("Press Ctrl+Alt+H") in said()
    every = {t for p in Problem for t in help_page.problem(p, "Video Player", ())}
    assert not any(keys("Ctrl+Alt+L")[:-1] in text for text in every)
    page.close()
    page.deleteLater()


def test_dictation_key_on_a_mac(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """polyglotic-hq 429: on a Mac the key is named as its menus write it
    (Qt's Ctrl is Command, its Meta Control: "right_ctrl" is Right ⌘), the
    box reads a Mac's key codes (Tab is 0x30, which is "0" on Windows), and
    a refusal names a Mac's keys."""
    monkeypatch.setattr(os_words, "on_a_mac", lambda: True)
    assert key_words("right_ctrl") == "Right ⌘"
    assert key_words("ctrl+win+d") == "⌃⌘D"
    assert key_words("ctrl+alt+shift+f9") == "⌥⇧⌘F9"
    page = settings_page()
    page.show_section("dictation")
    page.show()
    settle()
    assert page.dictation_key.text() == "Right ⌘"
    page.show_dictation(True, "f9")  # so Right ⌘ is a change
    wanted: list[str] = []
    page.dictation_key_wanted.connect(wanted.append)
    box = page.dictation_key

    def down(key: Qt.Key, vk: int) -> None:
        QApplication.sendEvent(box, key_event(QEvent.Type.KeyPress, key, 0, vk))

    def up(key: Qt.Key, vk: int) -> None:
        QApplication.sendEvent(box, key_event(QEvent.Type.KeyRelease, key, 0, vk))

    box.click()  # Right Command alone
    down(Qt.Key.Key_Control, 0x36)
    up(Qt.Key.Key_Control, 0x36)
    assert wanted == ["right_ctrl"]
    box.click()  # Control + Command + D
    down(Qt.Key.Key_Meta, 0x3B)
    down(Qt.Key.Key_Control, 0x37)
    down(Qt.Key.Key_D, 0x02)
    assert wanted[-1] == "ctrl+win+d"
    up(Qt.Key.Key_D, 0x02)
    up(Qt.Key.Key_Control, 0x37)
    up(Qt.Key.Key_Meta, 0x3B)
    box.click()  # Left Command alone: refused, said with a Mac's keys
    down(Qt.Key.Key_Control, 0x37)
    up(Qt.Key.Key_Control, 0x37)
    assert page.dictation_key_note.text() == (
        "On their own, only Right ⌘ or ⌃⌘ work: hold ⌘, ⌥ or ⇧ with a key."
    )
    box.click()  # Native 0x30 is Tab on a Mac.
    press(box, Qt.Key.Key_Tab, 0, 0x30)
    assert page.dictation_key_note.isHidden()
    assert wanted == ["right_ctrl", "ctrl+win+d", "tab"]
    # ⌃⌘L, the Mac's Lock hotkey (polyglotic-hq 428, 438): one of the app's
    # own - not "another program has it" once the OS refuses it
    box.click()
    down(Qt.Key.Key_Meta, 0x3B)
    down(Qt.Key.Key_Control, 0x37)
    down(Qt.Key.Key_L, 0x25)
    assert page.dictation_key_note.text() == (
        "That's one of Polyglotic's own hotkeys: choose another."
    )
    assert wanted == ["right_ctrl", "ctrl+win+d", "tab"]
    up(Qt.Key.Key_L, 0x25)
    up(Qt.Key.Key_Control, 0x37)
    up(Qt.Key.Key_Meta, 0x3B)
    # ⌥⌘L is Windows' combination, not the Mac's hotkey: free to take
    box.click()
    down(Qt.Key.Key_Alt, 0x3A)
    down(Qt.Key.Key_Control, 0x37)
    down(Qt.Key.Key_L, 0x25)
    assert wanted[-1] == "ctrl+alt+l"
    up(Qt.Key.Key_L, 0x25)
    up(Qt.Key.Key_Control, 0x37)
    up(Qt.Key.Key_Alt, 0x3A)
    page.close()


def test_settings_dictation_says_a_macs_keys_and_menu_bar(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """polyglotic-hq 451: on a Mac, Settings > Dictation's notes name a
    Mac's keys (Right ⌘, ⌃⌘E, ⌃ ⌥ ⌘) and its menu bar, not Right Ctrl, Win
    or the tray; the example combination is one the app takes; Windows'
    text is unchanged."""
    monkeypatch.setattr(os_words, "on_a_mac", lambda: False)  # Windows' first
    windows = settings_page()
    said = " ".join(texts(windows))
    assert (
        "Right Ctrl, F9, Ctrl + Alt + D… While dictation is on, the key you choose"
        in said
    )
    # the dictation-language row and its tray note are retired (1663 U4)
    assert "The tray's menu switches it too." not in said
    monkeypatch.setattr(os_words, "on_a_mac", lambda: True)
    page = settings_page()
    said = " ".join(texts(page))
    assert (
        "Right ⌘, F9, ⌃⌘E… While dictation is on, the key you choose is Polyglotic's,"
        " alone or with ⌃, ⌥ or ⌘; Right ⌘ alone still works in other apps."
    ) in said
    assert "The menu bar's menu switches it too." not in said
    assert not re.search(r"Right Ctrl|\bWin\b|\btray\b|Ctrl \+", said)
    example = DictationKey.parse("ctrl+win+e")
    assert example is not None and key_words(example) == "⌃⌘E"
    assert refusal(example) is None
