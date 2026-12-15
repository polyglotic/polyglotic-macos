"""The consent screen and deleting learning data (offscreen): regional usage
defaults, the current choices shown from settings,
what the service needs explained but not asked; deleting on this PC is a
choice of its own."""

import logging
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree

import pytest
from PySide6.QtCore import QLocale, QRect, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QLabel,
    QPushButton,
)
from tests.budget_judge import sampled, within

from polyglotic_desktop.core.shared.papers import (
    PRIVACY_NOTICE,
    TESTER_AGREEMENT,
    TESTER_AGREEMENT_VERSION,
)
from polyglotic_desktop.main import (
    ConsentDialog as ProductionConsentDialog,
)
from polyglotic_desktop.main import (
    first_run_from_os_region,
    usage_statistics_country,
    window_theme,
)
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.platform.linux import categories as linux_apps
from polyglotic_desktop.platform.macos import categories as macos_apps
from polyglotic_desktop.platform.windows import categories as windows_apps
from polyglotic_desktop.ports.consent import Agreement, ConsentChoice
from polyglotic_desktop.ui.delete_learning import DeleteLearningDialog
from polyglotic_desktop.ui.interface_language import ENGLISH, OFFERED, formats, install
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.consent import (
    ConsentDialog,
    agreement_needed,
    usage_on_by_default,
)
from polyglotic_desktop.ui_next.consent import (
    ConsentDialog as LegacyConsentDialog,
)
from polyglotic_desktop.ui_next.os_words import pc_or_mac

SCREENSHOTS = Path(__file__).resolve().parents[2] / "build" / "screenshots"


def test_legacy_consent_import_uses_current_dialog(qapp: QApplication) -> None:
    """Startup and the compatibility import both reach the current dialog."""
    assert LegacyConsentDialog is ConsentDialog
    assert ProductionConsentDialog is ConsentDialog
    assert ConsentDialog.__module__ == "polyglotic_desktop.ui_next.consent"
    dialog = ProductionConsentDialog()
    try:
        assert dialog.objectName() == "ConsentDialog"
    finally:
        dialog.close()


def test_every_choice_is_off_until_the_user_says_yes(qapp: QApplication) -> None:
    dialog = ConsentDialog()
    boxes = dialog.findChildren(QCheckBox)
    assert [b.objectName() for b in boxes] == [
        "consent.usage",
        "consent.crashes",
        "consent.exposures",
        "consent.word_gaps",
        "consent.agreement",
    ]
    assert [b.text() for b in boxes] == [
        "Usage statistics",
        "Crash reports",
        "Share how often you hear words",
        "Help improve the dictionaries",
        "I agree to the tester agreement.",
    ]
    assert not any(b.isChecked() for b in boxes)
    assert dialog.choices() == (False, False, False, False)
    dialog.exposures.setChecked(True)
    assert dialog.choices() == (False, False, True, False)


@pytest.mark.row(82)
@pytest.mark.parametrize("country", ["AU", "US", "NZ"])
def test_fresh_profiles_share_usage_in_the_three_default_countries(
    qapp: QApplication, country: str
) -> None:
    assert usage_on_by_default(country)
    assert ConsentDialog(country=country).choices() == (True, False, False, True)


@pytest.mark.row(82)
@pytest.mark.parametrize("country", ["CA", "DE", "GB", "CH", "JP", None])
def test_fresh_profiles_do_not_share_usage_in_any_other_region(
    qapp: QApplication, country: str | None
) -> None:
    assert not usage_on_by_default(country)
    assert ConsentDialog(country=country).choices() == (False, False, False, False)


def test_settings_show_the_choices_so_far(qapp: QApplication) -> None:
    current = ConsentChoice("id", datetime(2026, 11, 4, tzinfo=UTC), True, False, True)
    assert ConsentDialog(current, country="DE").choices() == (True, False, True, False)

    opted_out = ConsentChoice(
        "0.1.13-choice", datetime(2026, 11, 26, tzinfo=UTC), False, True, False
    )
    assert ConsentDialog(opted_out, country="US").choices() == (
        False,
        True,
        False,
        False,
    )


@pytest.mark.row(82)
@pytest.mark.parametrize(
    ("locale_name", "expected"), [("en_AU", True), ("de_DE", False)]
)
def test_first_run_wires_the_os_region_to_the_usage_choice(
    qapp: QApplication,
    caplog: pytest.LogCaptureFixture,
    locale_name: str,
    expected: bool,
) -> None:
    """The startup boundary, not only the dialog, chooses the regional default."""
    caplog.set_level(logging.INFO, logger="polyglotic_desktop.main")
    country = usage_statistics_country(None, lambda: QLocale(locale_name))

    assert country is not None
    assert ConsentDialog(country=country).choices()[0] is expected
    assert "usage-statistics default country source: OS region" in caplog.messages
    assert all(country not in message for message in caplog.messages)


@pytest.mark.parametrize(
    ("locale_name", "expected"), [("en_AU", True), ("de_DE", False)]
)
def test_startup_passes_the_os_region_to_first_run(
    qapp: QApplication,
    locale_name: str,
    expected: bool,
) -> None:
    """The startup seam hands the OS region to the real first-run choice."""

    def first_run_choice(country: str | None) -> object:
        return ConsentDialog(country=country).choices()[0]

    usage = first_run_from_os_region(
        None, first_run_choice, lambda: QLocale(locale_name)
    )

    assert usage is expected


def test_existing_choice_does_not_read_the_os_region() -> None:
    existing = ConsentChoice(
        "0.1.13-choice", datetime(2026, 11, 26, tzinfo=UTC), False, False, False
    )
    reads = 0

    def read_region() -> QLocale:
        nonlocal reads
        reads += 1
        return QLocale("en_US")

    assert usage_statistics_country(existing, read_region) is None
    assert reads == 0


AGREED = Agreement(TESTER_AGREEMENT_VERSION, datetime(2026, 11, 16, 9, tzinfo=UTC))


def test_no_further_without_the_yes_to_the_agreement(
    qapp: QApplication,
) -> None:
    """polyglotic-hq 185: Continue waits for the yes, and the other way out
    is Quit. The screen names no age (the user, 2026-11-11): the papers do."""
    dialog = ConsentDialog(clock=lambda: AGREED.at)
    texts = [label.text() for label in dialog.findChildren(QLabel)]
    shown = texts + [box.text() for box in dialog.findChildren(QCheckBox)]
    assert not any("or older" in text for text in shown)
    assert dialog.asks and not dialog.ok.isEnabled()
    assert dialog.quit.text() == "Quit Polyglotic"
    assert dialog.agreement() is None
    assert dialog.agree is not None
    # its words are never cut off: a check box doesn't wrap, so it has the
    # dialog's width to itself (cut by the button beside it, 185's pictures)
    dialog.show()
    dialog.resize(dialog.minimumWidth(), dialog.height())
    qapp.processEvents()
    assert dialog.agree.width() >= dialog.agree.sizeHint().width()
    dialog.close()
    dialog.agree.setChecked(True)
    assert dialog.ok.isEnabled()
    assert dialog.agreement() is None  # given with Continue (polyglotic-hq 250)
    dialog.ok.click()
    assert dialog.agreement() == AGREED
    dialog.agree.setChecked(False)
    assert not dialog.ok.isEnabled() and dialog.agreement() is None


def test_the_papers_open_in_the_browser(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(
        QDesktopServices, "openUrl", lambda url: opened.append(url.toString())
    )
    dialog = ConsentDialog()
    for name in ("consent.privacy_notice", "consent.tester_agreement"):
        button = dialog.findChild(QPushButton, name)
        assert button is not None
        button.click()
    assert opened == [PRIVACY_NOTICE, TESTER_AGREEMENT]


def test_enter_on_the_first_screen_never_opens_the_browser(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first screen opens with the focus on "Read the privacy notice":
    a keyboard user's Enter - to go on - opened the browser (polyglotic-hq
    203). Enter goes to Continue, which waits for the yes; Space on the
    focused button still opens the page."""
    opened: list[str] = []
    monkeypatch.setattr(
        QDesktopServices, "openUrl", lambda url: opened.append(url.toString())
    )
    dialog = ConsentDialog()
    dialog.show()
    button = dialog.findChild(QPushButton, "consent.privacy_notice")
    assert button is not None
    button.setFocus()
    qapp.processEvents()
    QTest.keyClick(button, Qt.Key.Key_Return)
    assert opened == [] and dialog.isVisible()  # Continue waits for the yes
    assert dialog.agree is not None
    dialog.agree.setChecked(True)
    button.setFocus()
    QTest.keyClick(button, Qt.Key.Key_Return)
    assert opened == [] and dialog.result() == QDialog.DialogCode.Accepted
    QTest.keyClick(button, Qt.Key.Key_Space)
    assert opened == [PRIVACY_NOTICE]


class ShortScreen:
    """A screen's work area: 1920 x 1080 at 150 %, the taskbar left out."""

    def availableGeometry(self) -> QRect:
        return QRect(0, 0, 1280, 672)


@pytest.mark.parametrize("size", ["smaller", "normal", "largest"])
def test_the_first_screen_fits_a_150_percent_laptop_with_continue_in_view(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, size: str
) -> None:
    """At 150 % on a 1920 x 1080 laptop the first screen was 721 px tall
    with 672 px above the taskbar: Continue sat under the taskbar, and
    there's no going on without it (polyglotic-hq 203). The explanation and
    choices scroll now; the yes and Continue stay in view, nothing is cut -
    at each of the app's text sizes (Normal, the default, is 1.3: 524)."""
    style.use_app_text_size(size)
    dialog = ConsentDialog()
    dialog.setStyleSheet(style.stylesheet(window_theme()))
    monkeypatch.setattr(dialog, "screen", lambda: ShortScreen())
    dialog.show()
    qapp.processEvents()
    qapp.processEvents()
    assert dialog.height() + 40 <= 672  # with Windows' title bar
    assert dialog.agree is not None
    for shown in (dialog.agree, dialog.ok):
        bottom = shown.mapTo(dialog, shown.rect().bottomLeft()).y()
        assert shown.isVisible() and bottom <= dialog.height()
    wrapped = [found for found in dialog.body.findChildren(QLabel) if found.wordWrap()]
    cut = [
        found.accessibleName()
        for found in wrapped
        if found.heightForWidth(found.width()) > found.height()
    ]
    assert cut == []  # scrolled to, never cut off
    dialog.close()


class TallScreen:
    def availableGeometry(self) -> QRect:
        return QRect(0, 0, 1920, 1040)


TALL_SIZES = [("smaller", 1.0), ("normal", 1.0), ("normal", 1.1)]
"""The app's text sizes, and Windows': at Normal (1.3) and Windows' 110 %
the text is wider still - as Linux's fonts are at Normal, where the first
screen scrolled in CI (polyglotic-hq 524) - and the screen grows wider
rather than scroll (`ConsentDialog._fit`, `WIDEST`)."""


@pytest.mark.parametrize(("size", "windows"), TALL_SIZES)
def test_on_a_tall_screen_nothing_scrolls(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, size: str, windows: float
) -> None:
    """At the app's default text size too (polyglotic-hq 524: at 1.3 its
    fixed 520 px scrolled the first screen on a 1920 x 1080 screen): its
    least width grows with its text (`TextDialog.set_least_width`), and it
    grows wider before it scrolls."""
    style.use_app_text_size(size)
    style.use_text_scale(windows)
    dialog = ConsentDialog()
    dialog.setStyleSheet(style.stylesheet(window_theme()))
    monkeypatch.setattr(dialog, "screen", lambda: TallScreen())
    dialog.show()
    qapp.processEvents()
    qapp.processEvents()
    assert not dialog.scroll_area.verticalScrollBar().isVisible()
    assert dialog.scroll_area.height() >= dialog.body.heightForWidth(
        dialog.body.width()
    )
    dialog.close()


def test_first_run_data_has_three_blocks_while_history_is_off(
    qapp: QApplication,
) -> None:
    dialog = ConsentDialog(country="US")
    assert dialog.step.text() == "Step 2 of 3"
    headings = [
        label.text()
        for label in dialog.findChildren(QLabel)
        if label.objectName() == "BlockTitle"
    ]
    assert headings == [
        "Sent to caption",
        "Kept by Polyglotic",
        "You choose what to share",
    ]
    assert not any(
        label.accessibleName() == "kept_here"
        for label in dialog.body.findChildren(QLabel)
    )
    assert dialog.usage.isChecked()  # RULES #29's existing regional default
    dialog.close()


@pytest.mark.row(82)
@pytest.mark.parametrize("is_mac", [False, True], ids=["pc", "mac"])
def test_first_run_data_has_the_kept_block_while_history_is_on(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, is_mac: bool
) -> None:
    monkeypatch.setattr("polyglotic_desktop.os_words.on_a_mac", lambda: is_mac)
    dialog = ConsentDialog(country="US", history_enabled=True)
    headings = [
        label.text()
        for label in dialog.findChildren(QLabel)
        if label.objectName() == "BlockTitle"
    ]
    assert headings == [
        "Sent to caption",
        "Kept by Polyglotic",
        pc_or_mac("Kept on this PC", "Kept on this Mac"),
        "You choose what to share",
    ]
    kept = next(
        label
        for label in dialog.body.findChildren(QLabel)
        if label.accessibleName() == "kept_here"
    )
    assert kept.text() == (KEPT_HERE_MAC if is_mac else KEPT_HERE_PC)
    dialog.close()


KEPT_HERE_PC = (
    "Your words and kept sessions, with their audio, stay on this PC until you "
    "delete them. Change how long sessions are kept, or turn keeping off, in "
    "Settings."
)
KEPT_HERE_MAC = KEPT_HERE_PC.replace("on this PC", "on this Mac")
OLD_KEPT_HERE = (
    (
        "Your words and kept captions stay here until you delete them. "
        "Session audio is kept when you press Record. "
        "Saved captions keep an audio clip by default. Change these in Settings."
    ),
    (
        "Your sessions' captions and translations, until you delete them. "
        "Audio only from clips you record. You can change this in Settings."
    ),
)
TRANSLATIONS = Path(__file__).resolve().parents[2] / "translations"


@pytest.mark.row(82)
@pytest.mark.parametrize("is_mac", [False, True], ids=["pc", "mac"])
def test_kept_here_says_words_and_transcripts_until_deleted_and_recordings_only_kept(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, is_mac: bool
) -> None:
    monkeypatch.setattr("polyglotic_desktop.os_words.on_a_mac", lambda: is_mac)
    dialog = ConsentDialog(country="US", history_enabled=True)
    try:
        titles = [
            label.text()
            for label in dialog.findChildren(QLabel)
            if label.objectName() == "BlockTitle"
        ]
        assert ("Kept on this Mac" if is_mac else "Kept on this PC") in titles
        kept = next(
            label
            for label in dialog.body.findChildren(QLabel)
            if label.accessibleName() == "kept_here"
        )
        assert kept.text() == (KEPT_HERE_MAC if is_mac else KEPT_HERE_PC)
    finally:
        dialog.close()


@pytest.mark.parametrize("is_mac", [False, True], ids=["pc", "mac"])
def test_consent_says_kept_sessions_keep_their_audio_and_not_press_record(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, is_mac: bool
) -> None:
    monkeypatch.setattr("polyglotic_desktop.os_words.on_a_mac", lambda: is_mac)
    dialog = ConsentDialog(country="US", history_enabled=True)
    try:
        kept = next(
            label
            for label in dialog.body.findChildren(QLabel)
            if label.accessibleName() == "kept_here"
        )
        text = kept.text()
        assert "press Record" not in text
        assert "kept sessions, with their audio" in text
        assert text == (KEPT_HERE_MAC if is_mac else KEPT_HERE_PC)
    finally:
        dialog.close()


def test_kept_here_text_is_translated_in_every_catalogue() -> None:
    # English's catalogue holds only the plural forms (`tools.i18n`): the
    # English words are the source itself
    catalogues = sorted(
        path
        for path in TRANSLATIONS.glob("polyglotic_*.ts")
        if path.name != "polyglotic_en.ts"
    )
    assert len(catalogues) == 21
    for catalogue in catalogues:
        sources = {
            "".join(source.itertext())
            for source in ElementTree.parse(catalogue).iter("source")
        }
        assert KEPT_HERE_PC in sources, catalogue.name
        assert KEPT_HERE_MAC in sources, catalogue.name
        for old in OLD_KEPT_HERE:
            assert old not in sources, catalogue.name


@pytest.mark.row(82)
@pytest.mark.timing
def test_first_run_data_next_answers_within_one_interface_slot(
    qapp: QApplication,
) -> None:
    dialog = ConsentDialog(country="US")
    assert dialog.agree is not None
    dialog.agree.setChecked(True)
    within(budgets.SLOT, lambda: sampled(qapp, [dialog.ok.click] * 3))
    dialog.close()


@pytest.mark.parametrize(("size", "windows"), TALL_SIZES)
def test_on_a_tall_screen_no_scroll_bar_flashes_at_the_first_paint(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, size: str, windows: float
) -> None:
    """269 and 278 saw it on real windows: the screen first painted with a
    scroll bar over its text - cutting words at the right and the
    explanation's last line - until a later layout pass took the bar away.
    It all fits, so no bar from the first paint on."""
    from PySide6.QtCore import QEvent, QObject

    style.use_app_text_size(size)
    style.use_text_scale(windows)
    dialog = ConsentDialog()
    dialog.setStyleSheet(style.stylesheet(window_theme()))
    monkeypatch.setattr(dialog, "screen", lambda: TallScreen())
    at_first_paint: list[bool] = []

    class FirstPaint(QObject):
        def eventFilter(self, watched: QObject, event: QEvent) -> bool:
            painted = watched is dialog and event.type() == QEvent.Type.Paint
            if painted and not at_first_paint:
                bar = dialog.scroll_area.verticalScrollBar()
                at_first_paint.append(bar.isVisible())
            return False

    watcher = FirstPaint()
    dialog.installEventFilter(watcher)
    dialog.show()
    qapp.processEvents()
    qapp.processEvents()
    assert at_first_paint == [False]
    dialog.removeEventFilter(watcher)
    dialog.close()


def test_asked_again_only_for_new_words_of_the_agreement(qapp: QApplication) -> None:
    at = datetime(2026, 11, 4, tzinfo=UTC)
    assert agreement_needed(None)  # the first run
    assert agreement_needed(ConsentChoice("a", at, True, False, False))  # before 185
    older = Agreement("tester-2026-11-05", at)
    assert agreement_needed(ConsentChoice("a", at, True, False, False, older))
    given = ConsentChoice("a", at, True, False, False, AGREED)
    assert not agreement_needed(given)
    # from Account: when, and no box to tick again
    dialog = ConsentDialog(given)
    assert not dialog.asks and dialog.agree is None and dialog.ok.isEnabled()
    assert dialog.findChild(QPushButton, "consent.quit") is None
    texts = " ".join(label.text() for label in dialog.findChildren(QLabel))
    assert "You agreed to the tester agreement on" in texts
    assert dialog.agreement() is None  # nothing new: the exchange keeps the old


def test_what_the_service_needs_is_explained_not_asked(qapp: QApplication) -> None:
    dialog = ConsentDialog()
    texts = " ".join(label.text() for label in dialog.findChildren(QLabel))
    for words in ("never stored", "never its name", "aren't optional", "delete"):
        assert words in texts
    # why learning data is kept, as the privacy notice says (project 041):
    # saved words and statuses sync; lookups aren't synced, they're kept to
    # learn how people learn
    assert (
        "saved words and word statuses follow you to another "
        + pc_or_mac("PC", "computer")
    ) in texts
    assert "your lookups show us how people learn" in texts
    # the server keeps a Windows version only with feedback the user sends
    assert "Windows version" not in texts
    if os.environ.get("POLYGLOTIC_SCREENSHOTS"):  # with QT_QPA_FONTDIR for glyphs
        SCREENSHOTS.mkdir(parents=True, exist_ok=True)
        dialog.setStyleSheet(style.stylesheet(window_theme()))  # as shown
        dialog.exposures.setChecked(True)
        dialog.show()
        dialog.adjustSize()
        qapp.processEvents()
        dialog.grab().save(str(SCREENSHOTS / "consent.png"))
        dialog.close()


def test_deleting_on_this_pc_is_a_separate_choice_off_until_ticked(
    qapp: QApplication,
) -> None:
    dialog = DeleteLearningDialog()
    assert not dialog.delete_on_this_pc()
    dialog.on_this_pc.setChecked(True)
    assert dialog.delete_on_this_pc()


def test_deleting_says_every_language_goes_from_the_server_and_this_pc(
    qapp: QApplication,
) -> None:
    # `learning_delete` names no language: the server deletes every
    # language's learning data; this PC's copy is per language (project 043)
    # and every open language's file is emptied (DECISIONS #135, 306) - not
    # "for the language you're learning now", which with two open was
    # ambiguous.
    dialog = DeleteLearningDialog()
    texts = " ".join(label.text() for label in dialog.findChildren(QLabel))
    assert "in every language you learn" in texts
    box = dialog.on_this_pc.text()
    assert "in every language you're learning" in box
    assert "learning now" not in box


def test_usage_statistics_say_which_app_names_are_shared(qapp: QApplication) -> None:
    """None: usage statistics carry the kind of app, never its name
    (polyglotic-hq DECISIONS.md #304, 2026-12-05, replacing #30's known app
    names; decision 0309), and the dialog says so."""
    dialog = ConsentDialog(None)
    text = " ".join(label.text() for label in dialog.findChildren(QLabel))
    assert "the kind of app you listen to (a browser, a video, a game or music)" in text
    assert "never an app's name" in text
    for named in ("well-known", "Chrome", "Spotify", "Steam"):
        assert named not in text


def _usage_text() -> tuple[str, str]:
    dialog = ConsentDialog(None)
    try:
        (usage,) = [
            label
            for label in dialog.findChildren(QLabel)
            if label.accessibleName() == "usage.detail"
        ]
        return dialog.usage.text(), usage.text()
    finally:
        dialog.close()


def _app_labels_in(text: str) -> list[str]:
    labels = {label for _, label in windows_apps._KNOWN.values()}
    for platform in (linux_apps, macos_apps):
        labels.update(label for _, label, _ in platform._KNOWN_APPS.values())
    # Some apps are offered before playback even without a known executable.
    for platform in (linux_apps, macos_apps, windows_apps):
        labels.update(app.title for app in platform.COMMON_APPS)
    # ASCII boundaries exclude Arc in Archives but let labels touch
    # Japanese text. A trailing + in Disney+ isn't a word character.
    return sorted(
        name
        for name in labels
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.ASCII)
    )


def test_usage_check_catches_local_labels_without_matching_parts_of_words() -> None:
    text = "ArchivesでSafariを使用。Rhythmbox, Disney+, Honkai: Star Rail."
    assert _app_labels_in(text) == [
        "Disney+",
        "Honkai: Star Rail",
        "Rhythmbox",
        "Safari",
    ]


def test_the_usage_choice_names_no_app_in_any_language(qapp: QApplication) -> None:
    """Check the usage checkbox and its explanation as rendered (#304)."""
    choices = {ENGLISH: _usage_text()}
    for language in sorted(set(OFFERED) - {ENGLISH}):
        installed = install(qapp, language)
        try:
            assert f"polyglotic_{language}.qm" in [
                Path(t.filePath()).name for t in installed
            ]
            choices[language] = _usage_text()
        finally:
            for translator in installed:
                qapp.removeTranslator(translator)
            QLocale.setDefault(formats(ENGLISH, QLocale.system()))
        assert choices[language][1] != choices[ENGLISH][1], (
            f"{language}: not translated"
        )

    named: dict[str, list[str]] = {}
    for language, (title, detail) in choices.items():
        if found := _app_labels_in(f"{title}\n{detail}"):
            named[language] = found
    assert named == {}


def test_what_the_service_needs_is_shown_in_full(qapp: QApplication) -> None:
    """The intro paragraph is nine lines at the dialog's width; Qt's size
    hint for wrapped text guessed a shorter dialog and cut it off (135,
    2026-11-07)."""
    dialog = ConsentDialog()
    dialog.setStyleSheet(style.stylesheet(window_theme()))
    dialog.show()
    qapp.processEvents()
    qapp.processEvents()
    wrapped = [found for found in dialog.findChildren(QLabel) if found.wordWrap()]
    assert "needed" in [found.accessibleName() for found in wrapped]
    cut = {
        found.accessibleName(): (found.height(), found.heightForWidth(found.width()))
        for found in wrapped
        if found.heightForWidth(found.width()) > found.height()
    }
    dialog.close()
    assert cut == {}


def test_deleting_says_how_many_copies_set_aside_go_with_it(
    qapp: QApplication,
) -> None:
    """Polyglotic-hq 207: the copies set aside after damage hold the same
    data, and go with it - said only when there are some."""
    dialog = DeleteLearningDialog(set_aside=2)
    assert dialog.set_aside is not None
    assert dialog.set_aside.text() == (
        "This also deletes the 2 copies of your learning data set aside on this "
        + pc_or_mac("PC", "Mac")
        + " when it was found damaged."
    )
    one = DeleteLearningDialog(set_aside=1)
    assert one.set_aside is not None and "the 1 copy of" in one.set_aside.text()
    assert DeleteLearningDialog().set_aside is None


def test_the_copies_set_aside_are_said_to_go_only_while_this_pc_is_ticked(
    qapp: QApplication,
) -> None:
    """Polyglotic-hq 223: unticked, nothing on this PC is deleted, the copies
    set aside included - so "This also deletes the 1 copy..." shows only
    while "Also delete it from this PC" is ticked (QA saw it promised with
    the box unticked)."""
    dialog = DeleteLearningDialog(set_aside=1)
    dialog.setStyleSheet(style.stylesheet(window_theme()))
    dialog.resize(865, dialog.heightForWidth(865))
    dialog.show()
    qapp.processEvents()
    line = dialog.set_aside
    assert line is not None
    assert not dialog.delete_on_this_pc() and not line.isVisible()
    dialog.on_this_pc.setChecked(True)
    qapp.processEvents()
    assert line.isVisible()
    # the dialog grew for it: nothing above it squeezed (QA saw the title cut)
    for label in dialog.findChildren(QLabel):
        if label.isVisible() and label.wordWrap():
            assert label.height() >= label.heightForWidth(label.width()), label.text()
    dialog.on_this_pc.setChecked(False)
    qapp.processEvents()
    assert not line.isVisible()
    dialog.close()


def test_nothing_runs_on_a_dialog_deleted_before_its_first_fit(
    qapp: QApplication,
) -> None:
    """The dialog fits itself a moment after it's shown. One deleted before
    that moment must not be fitted: the timer's call on a deleted dialog
    raised inside a later test's wait (polyglotic-hq 277: Linux's checks
    failed on main in test_look_drag.py and test_settings_handoff.py)."""
    import shiboken6

    dialog = ConsentDialog()
    dialog.show()  # asks for a fit, and to be kept on screen, once events are handled
    shiboken6.delete(dialog)
    QTest.qWait(20)  # pytest-qt fails the test if a call raised in here
