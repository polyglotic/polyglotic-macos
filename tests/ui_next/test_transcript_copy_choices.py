"""A transcript line's right-click Copy choices (polyglotic-hq 333): the
line as Copy all writes it, what was said alone, or its translation alone
- the text that lands on the clipboard for each. A real window,
offscreen."""

from collections.abc import Callable, Iterator
from datetime import datetime
from functools import partial

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication
from tests.ui_next.made_up import EN, finished_updates

from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ui.recorded_captions import APP, MIC
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.languages import language_name, target_languages
from polyglotic_desktop.ui_next.toast import hide_toast, toast_text
from polyglotic_desktop.ui_next.transcript_window import FOLD_BELOW, TranscriptWindow
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import ORIGINAL_ONLY
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.transcript import Transcript, TranscriptChoices

DISCORD = SourceLabel("Discord", "#4dd0e1")


@pytest.fixture
def window(qapp: QApplication) -> Iterator[TranscriptWindow]:
    QGuiApplication.clipboard().setText("before")
    transcript = Transcript(APP, EN, mic=MIC)
    for update in finished_updates(4):
        transcript.apply(update)
    shown = TranscriptWindow("Discord.exe", transcript, DISCORD, TranscriptChoices())
    shown.animate = False
    shown.resize(900, 600)
    shown.show()
    qapp.processEvents()
    yield shown
    shown.close()
    shown.deleteLater()
    qapp.processEvents()


def menu_texts(window: TranscriptWindow) -> list[str]:
    menu = window.list.line_menu(window.transcript.lines[1])
    try:
        return [action.text() for action in menu.actions()]
    finally:
        menu.deleteLater()


def choose(window: TranscriptWindow, text: str) -> str:
    """The second line's menu item `text`, chosen: what was copied."""
    menu = window.list.line_menu(window.transcript.lines[1])
    try:
        next(a for a in menu.actions() if a.text() == text).trigger()
    finally:
        menu.deleteLater()
    return QGuiApplication.clipboard().text()


def test_a_lines_menu_offers_the_three_copies(window: TranscriptWindow) -> None:
    """And no "Looks wrong?" (polyglotic-hq 339)."""
    assert menu_texts(window) == [
        "Copy",
        "Copy what was said",
        "Copy the translation",
    ]


def test_each_copy_puts_its_own_text_on_the_clipboard(
    window: TranscriptWindow,
) -> None:
    line = window.transcript.lines[1]
    [caption] = window.transcript.captions.captions_of([line])
    at = caption.started_at.astimezone(datetime.now().astimezone().tzinfo)
    translation = caption.translation(EN)
    assert choose(window, "Copy") == (
        f"[{at:%H:%M:%S}] {caption.original}\n    English: {translation}\n"
    )
    assert choose(window, "Copy what was said") == caption.original
    assert choose(window, "Copy the translation") == translation


def test_original_only_has_no_translation_to_copy(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    window.transcript.set_language(None, None)
    qapp.processEvents()
    assert "Copy the translation" not in menu_texts(window)
    [caption] = window.transcript.captions.captions_of([window.transcript.lines[1]])
    assert choose(window, "Copy what was said") == caption.original


def said_after(do: Callable[[], object]) -> str:
    """What shows in the themed toast after `do`: "" if none."""
    hide_toast()
    do()
    return toast_text()


def test_each_copy_says_copied(window: TranscriptWindow, qapp: QApplication) -> None:
    """The transcript's menu copies show the themed "Copied to clipboard"
    toast (polyglotic-hq 950); Copy all on the strip says "✓ Copied" on
    itself for a moment, as the lookup card's Copy does."""
    for text in ("Copy", "Copy what was said", "Copy the translation"):
        assert said_after(partial(choose, window, text)) == "Copied to clipboard", text
    button = window.buttons["copy"]
    width = button.width()
    button.click()
    qapp.processEvents()
    assert button.text() == "✓ Copied" and button.width() >= width
    assert QGuiApplication.clipboard().text() == window.text()
    window._copied_shown.timeout.emit()
    qapp.processEvents()
    assert button.text() == "Copy all"
    window.resize(FOLD_BELOW - 1, window.height())
    qapp.processEvents()
    more = window.buttons["more"].menu()
    assert more is not None
    copy_all = next(a for a in more.actions() if a.text() == "Copy all")
    assert said_after(copy_all.trigger) == "Copied to clipboard"


def test_the_deferred_language_button_opens_on_first_click(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    """A deferred menu stays unbuilt while mapping, builds once, and tracks follows."""
    assert not window.grab().isNull()
    assert window.buttons["language"].menu() is None

    languages: list[str] = []
    window.language_wanted.connect(languages.append)

    expected_labels = [
        "Original only (no translation)",
        *(language_name(str(code)) for code in target_languages()),
    ]
    opened: list[tuple[bool, list[str], bool]] = []

    def choose_japanese() -> None:
        menu = window.buttons["language"].menu()
        assert menu is not None
        opened.append(
            (
                menu.isVisible(),
                [action.text() for action in menu.actions()],
                window.language_actions["en"].isChecked(),
            )
        )
        window.language_actions["ja"].trigger()
        menu.hide()

    QTimer.singleShot(0, choose_japanese)
    window.buttons["language"].click()
    qapp.processEvents()

    first_menu = window.buttons["language"].menu()
    assert first_menu is not None
    assert opened == [(True, expected_labels, True)]
    assert languages == ["ja"]

    window.follow(DISCORD, "ja", False, window.list.you)
    qapp.processEvents()
    assert languages == ["ja"]
    assert window.translate_into == "ja"
    assert window.buttons["language"].text() == "JA ▾"
    assert window.language_actions["ja"].isChecked()
    assert not window.language_actions[ORIGINAL_ONLY].isChecked()
    assert not window.language_actions["en"].isChecked()

    reopened_same: list[tuple[bool, bool]] = []

    def choose_original() -> None:
        menu = window.buttons["language"].menu()
        reopened_same.append(
            (menu is first_menu, menu is not None and menu.isVisible())
        )
        window.language_actions[ORIGINAL_ONLY].trigger()
        assert menu is not None
        menu.hide()

    QTimer.singleShot(0, choose_original)
    window.buttons["language"].click()
    qapp.processEvents()

    assert reopened_same == [(True, True)]
    assert languages == ["ja", ORIGINAL_ONLY]

    window.follow(DISCORD, ORIGINAL_ONLY, False, window.list.you)
    qapp.processEvents()
    assert languages == ["ja", ORIGINAL_ONLY]
    assert window.translate_into == ORIGINAL_ONLY
    assert window.buttons["language"].text() == "Original only ▾"
    assert window.language_actions[ORIGINAL_ONLY].isChecked()
    assert not window.language_actions["ja"].isChecked()
    assert window.buttons["language"].menu() is first_menu
    assert not window.grab().isNull()


def test_transcript_language_button_follows_caption_window_choices(
    qapp: QApplication,
) -> None:
    """Real Transcripts + CaptionWindows wiring preserves choices across follows."""

    class Store:
        def __init__(self) -> None:
            self.values: dict[str, object] = {}

        def load(self) -> dict[str, object]:
            return dict(self.values)

        def save(self, values: object) -> None:
            assert isinstance(values, dict)
            self.values = dict(values)

    store = Store()
    areas = [Rect(0, 0, 1920, 1040)]
    windows = CaptionWindows(store, MIC, lambda: areas)
    windows.set_labels({APP: DISCORD}, "You")
    transcripts = Transcripts(windows, store, areas=lambda: areas)
    windows.set_captioned([("Discord.exe", APP)])
    try:
        transcripts.show("Discord.exe")
        shown = transcripts.shown["Discord.exe"]
        qapp.processEvents()
        assert not shown.grab().isNull()
        assert shown.buttons["language"].menu() is None

        requests: list[str] = []
        shown.language_wanted.connect(requests.append)

        def choose_ja() -> None:
            menu = shown.buttons["language"].menu()
            assert menu is not None and menu.isVisible()
            shown.language_actions["ja"].trigger()
            menu.hide()

        QTimer.singleShot(0, choose_ja)
        shown.buttons["language"].click()
        qapp.processEvents()

        first_menu = shown.buttons["language"].menu()
        assert first_menu is not None
        assert requests == ["ja"]
        assert windows.windows["Discord.exe"].choices.translate_into == "ja"
        assert shown.translate_into == "ja"
        assert shown.language_actions["ja"].isChecked()
        assert not shown.language_actions[ORIGINAL_ONLY].isChecked()

        # Following the group's language again keeps the recorded choice intact.
        transcripts.follow()
        qapp.processEvents()
        assert requests == ["ja"]
        assert windows.windows["Discord.exe"].choices.translate_into == "ja"
        assert shown.language_actions["ja"].isChecked()

        def choose_original() -> None:
            menu = shown.buttons["language"].menu()
            assert menu is first_menu and menu.isVisible()
            shown.language_actions[ORIGINAL_ONLY].trigger()
            menu.hide()

        QTimer.singleShot(0, choose_original)
        shown.buttons["language"].click()
        qapp.processEvents()

        assert requests == ["ja", ORIGINAL_ONLY]
        assert windows.windows["Discord.exe"].choices.translate_into == ORIGINAL_ONLY
        assert shown.translate_into == ORIGINAL_ONLY
        assert shown.buttons["language"].text() == "Original only ▾"
        assert shown.language_actions[ORIGINAL_ONLY].isChecked()
        assert not shown.language_actions["ja"].isChecked()

        transcripts.follow()
        qapp.processEvents()
        assert requests == ["ja", ORIGINAL_ONLY]
        assert windows.windows["Discord.exe"].choices.translate_into == ORIGINAL_ONLY
        assert shown.language_actions[ORIGINAL_ONLY].isChecked()
        assert shown.buttons["language"].menu() is first_menu
    finally:
        transcripts.close()
        windows.close()


def test_a_selection_copied_from_its_menu_says_so_and_ctrl_c_doesnt(
    window: TranscriptWindow,
) -> None:
    listed = window.list
    listed.select_all()
    menu = listed.menu_at(0)
    assert menu is not None
    try:
        copy = next(a for a in menu.actions() if a.text() == "Copy")
        assert said_after(copy.trigger) == "Copied to clipboard"
    finally:
        menu.deleteLater()
    assert said_after(listed.copy_selection) == ""  # bare copy_selection()
    assert said_after(listed.copy_by_key) == "Copied to clipboard"  # Ctrl+C's
