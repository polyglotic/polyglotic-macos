"""Row builders, retention constants, and notices dialog for SettingsPage."""

from collections.abc import Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QPlainTextEdit,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.listening.dictation_keys import DEFAULT_KEY
from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ui_next.audio_clips import ClipSettings
from polyglotic_desktop.ui_next.explain import DescribedCombo, InfoButton
from polyglotic_desktop.ui_next.explain import tip_control as _tip_control
from polyglotic_desktop.ui_next.hotkeys_card import HoldKeysCard, HotkeysCard
from polyglotic_desktop.ui_next.kit.controls import (
    INSET,
    Card,
    Row,
    SwitchRow,
    label,
)
from polyglotic_desktop.ui_next.kit.dictation_key import KeyBox, key_words
from polyglotic_desktop.ui_next.kit.form import (
    card,
    column,
    fill,
    follow,
    ghost,
    line,
    named,
    note,
    segmented,
    title_line,
)
from polyglotic_desktop.ui_next.kit.list_chrome import action_button
from polyglotic_desktop.ui_next.settings_groups import (
    LanguageLabelCard,
    interface_language_note,
)
from polyglotic_desktop.ui_next.views.tone import CONTRAST_RANGE

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.settings_page import SettingsPage

KEEP_FOR = (KeepFor.FOREVER, KeepFor.ASK, KeepFor.NEVER)
"""Keep sessions' choices, in History's order."""
CONTRAST_PAGE_STEP = tunable(
    "settings.contrast_page_step",
    10,
    "units",
    (1, 50),
    source="Caption contrast's page step: a tenth of each side of CONTRAST_RANGE",
)


def _tr(text: str) -> str:
    return QApplication.translate("Settings", text)


def keep_for_words(choice: KeepFor) -> str:
    """Keep sessions' choice in History's own words (one wording, two places)."""
    return {
        KeepFor.FOREVER: QApplication.translate("HistoryPage", "Until you delete them"),
        KeepFor.ASK: QApplication.translate("HistoryPage", "Ask before quitting"),
        KeepFor.DAYS_30: QApplication.translate("HistoryPage", "Change"),
        KeepFor.DAYS_7: QApplication.translate("HistoryPage", "Change"),
        KeepFor.NEVER: QApplication.translate("HistoryPage", "Don't keep"),
    }[choice]


def keep_for_note(choice: KeepFor) -> str:
    """Describe the selected retention period beside the open list."""
    return {
        KeepFor.FOREVER: _tr(
            "Nothing expires: every session, with its audio, stays in History "
            "until you delete it. This row shows the space they use."
        ),
        KeepFor.ASK: _tr(
            "Sessions and their audio are kept while Polyglotic runs. When you "
            "quit, you choose whether History keeps them."
        ),
        KeepFor.NEVER: _tr(
            "New sessions and their audio aren't kept unless you press Keep on "
            "one. You're asked about the ones already kept."
        ),
    }.get(choice, "")


class NoticesDialog(QDialog):
    """The third-party notices, read-only."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("NoticesDialog")
        self.setWindowTitle(_tr("Third-party notices"))
        self.resize(640, 520)
        view = named(QPlainTextEdit(text), "notices.text", _tr("Third-party notices"))
        view.setReadOnly(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        fill(QVBoxLayout(self), view, buttons)


def app_language_row(
    page: "SettingsPage", languages: Sequence[tuple[str, str]]
) -> Card:
    row = Card(_tr("App language"))
    language_line(page, row, languages)
    return row


def build_app_details(page: "SettingsPage") -> Card:
    row = named(Card(), "settings.app_details", settingsRow=True)
    page.start_at_sign_in = SwitchRow(
        _tr("Start Polyglotic when you sign in to your computer"),
        "",
        "settings.start_at_sign_in",
    )
    page.start_at_sign_in.switch.toggled.connect(page.start_at_sign_in_chosen)
    page.start_at_sign_in.setHidden(True)
    row.add(page.start_at_sign_in)
    page.notices = action_button(
        _tr("Third-party notices"),
        "settings.notices",
        clicked=page._show_notices,
        hidden=True,
    )
    words = QWidget()
    about_title = label(_tr("About"), "Faint")
    page.version = note("", "settings.version", "Dim", hidden=True)
    machine = note(
        _tr("Captions and translations are made by machine and can be wrong."),
        "settings.machine_note",
        "Dim",
    )
    fill(column(words), about_title, page.version, machine)
    about = named(QWidget(), "settings.about")
    about_line = line(words)
    about_line.add_stretch()
    about_line.addWidget(page.notices)
    about.setLayout(about_line)
    if page._work_with_us is not None:
        tell_us = ghost("", "settings.tell_us")
        tell_us.setDefaultAction(page._work_with_us)
        prompt = label(_tr("Want to help build Polyglotic?"), "Faint")
        row.add(line(prompt, tell_us, spacing=4))
    row.add(about)
    return row


def light_dark_row(page: "SettingsPage") -> Card:
    row = Card(_tr("Light or dark"), _tr("A few parts change at the next start."))
    theme_choices = [
        ("system", pc_or_mac(_tr("Like this PC"), _tr("Like this Mac"))),
        ("light", _tr("Light")),
        ("dark", _tr("Dark")),
    ]
    page.window_theme = segmented(
        theme_choices,
        "settings.window_theme",
        _tr("Light or dark"),
        on_change=page.window_theme_chosen.emit,
    )
    title_line(row, page.window_theme)
    look = page._look
    panel_choices = [
        ("dark", _tr("Dark")),
        ("light", _tr("Light")),
        ("app", _tr("Match the app")),
    ]
    page.caption_panel = segmented(
        panel_choices,
        "settings.caption_panel",
        _tr("Caption windows"),
        initial=look.value.panel,
        on_change=look.set_panel,
    )
    follow(page, look.subscribe, lambda: page.caption_panel.set_value(look.value.panel))
    panel_line = line(label(_tr("Caption windows"), "CardTitle"))
    panel_line.add_stretch()
    panel_line.add_widget(page.caption_panel)
    hint = note(
        _tr("Every caption window's panel. Also in each window's settings."), role="Dim"
    )
    hint.setContentsMargins(INSET, 0, INSET, 0)
    row.add(panel_line)
    row.add(hint)
    page.caption_on_top = SwitchRow(
        _tr("Keep above other windows"),
        _tr("Off lets caption windows sit behind other apps like regular windows."),
        "settings.caption_on_top",
    )
    page.caption_on_top.switch.set_quietly(look.value.on_top)
    page.caption_on_top.switch.toggled.connect(page.caption_on_top_chosen)
    follow(
        page,
        look.subscribe,
        lambda: page.caption_on_top.switch.set_quietly(look.value.on_top),
    )
    row.add(page.caption_on_top)
    return row


def text_size_row(page: "SettingsPage") -> Card:
    row = Card(
        _tr("App text size"),
        _tr(
            "Menus, buttons, this window and word cards. Captions keep their own size: A- and A+ on each caption window and transcript."
        ),
    )
    choices = [
        ("smaller", _tr("Smaller")),
        ("normal", _tr("Normal")),
        ("larger", _tr("Larger")),
        ("largest", _tr("Largest")),
    ]
    page.text_size = segmented(
        choices,
        "settings.text_size",
        _tr("Text size"),
        initial="normal",
        on_change=page.text_size_chosen.emit,
    )
    title_line(row, page.text_size)
    page.open_caption_settings = action_button(
        QApplication.translate("Hotkeys", "Open a caption window's controls"),
        "settings.open_caption_settings",
        kind="small",
        tip=_tr("On each caption window's settings menu"),
        clicked=page.open_caption_settings_wanted,
    )
    title_line(row, page.open_caption_settings)
    return row


def contrast_row(page: "SettingsPage") -> Card:
    row = Card(_tr("Caption contrast"))
    look = page._look
    slider = page.caption_contrast = named(
        QSlider(Qt.Orientation.Horizontal),
        "settings.caption_contrast",
        _tr("Caption contrast"),
    )
    slider.setRange(*CONTRAST_RANGE)
    slider.setPageStep(CONTRAST_PAGE_STEP.value)
    slider.setValue(look.value.contrast)
    slider.valueChanged.connect(look.set_contrast)
    tip = _tr(
        "Adjusts how strongly captions stand out, from {low} (softer) to {high} (crisper). Default: Standard ({default})."
    ).format(
        low=CONTRAST_RANGE[0], high=CONTRAST_RANGE[1], default=sum(CONTRAST_RANGE) // 2
    )
    page.contrast_info = InfoButton(tip, "settings.contrast_info")
    title_line(row, slider, expand=True, info=page.contrast_info)

    def sync() -> None:
        with QSignalBlocker(slider):
            slider.setValue(look.value.contrast)

    follow(page, look.subscribe, sync)
    return row


def language_label_row(page: "SettingsPage") -> Card:
    row = LanguageLabelCard(page._look)
    page.language_label = row.combo
    return row


def keys_row(page: "SettingsPage") -> Card:
    page.dictation_card = dictation_card(page)
    page.hotkeys_card = hotkeys = HotkeysCard()
    hotkeys.hotkey_wanted.connect(page.hotkey_wanted)
    hotkeys.hotkey_scope_wanted.connect(page.hotkey_scope_wanted)
    hotkeys.reset_wanted.connect(page.hotkeys_reset)
    hotkeys.listening.connect(page.hotkey_listening)
    page.hold_keys = HoldKeysCard()
    page.hold_keys.dictation_wanted.connect(
        lambda: page.ensureWidgetVisible(page.dictation_card)
    )
    return card(_tr("Keyboard shortcuts"), page.dictation_card, hotkeys, page.hold_keys)


def dictation_card(page: "SettingsPage") -> Card:
    page._key_taken_shown = False
    row = Card(
        _tr("Dictation (preview)"),
        _tr(
            "Hold a key and speak; let go, and it's typed where your cursor is. While your own speech is captioned, dictation shows in that caption window too and uses its spoken language. Otherwise it listens only while you hold the key."
        ),
    )
    page.dictation_on = SwitchRow(
        _tr("Dictation"), page._hold_words(str(DEFAULT_KEY)), "settings.dictation"
    )
    page.dictation_on.switch.toggled.connect(
        lambda on: page.dictation_changes.emit({"dictation": on})
    )
    page.dictation_key = key_box_ctl = KeyBox(
        str(DEFAULT_KEY), "settings.dictation_key"
    )
    key_box_ctl.pressed_key.connect(page._dictation_key_pressed)
    key_box_ctl.listening_changed.connect(page.dictation_key_listening)
    page.dictation_key_reset = reset = action_button(
        _tr("Reset"),
        "settings.dictation_key_reset",
        clicked=lambda: page._dictation_key_pressed(str(DEFAULT_KEY)),
    )
    _tip_control(reset, _tr("Back to {key}").format(key=key_words(DEFAULT_KEY)))
    key_box = QWidget()
    fill(QHBoxLayout(key_box), key_box_ctl, reset)
    key_row = key_box.layout()
    assert isinstance(key_row, QHBoxLayout)
    key_row.setContentsMargins(0, 0, 0, 0)
    key_row.setSpacing(8)
    key_row.setStretch(0, 1)
    key_label = _tr("Key")
    key_hint = pc_or_mac(
        _tr(
            "Click, then press the key or combination you want to hold: Right Ctrl, F9, Ctrl + Alt + D… While dictation is on, the key you choose is Polyglotic's, alone or with Ctrl, Alt or Win; Right Ctrl alone still works in other programs."
        ),
        # a Mac's keys as its menus write them (key_words); the example is one macOS leaves free
        _tr(
            "Click, then press the key or combination you want to hold: Right ⌘, F9, ⌃⌘E… While dictation is on, the key you choose is Polyglotic's, alone or with ⌃, ⌥ or ⌘; Right ⌘ alone still works in other apps."
        ),
    )
    page.dictation_key_note = note("", "settings.dictation_key_note", hidden=True)
    for item in (
        page.dictation_on,
        Row(key_label, key_hint, key_box),
        page.dictation_key_note,
        typing_permission(page),
    ):
        row.add(item)
    return row


def typing_permission(page: "SettingsPage") -> QWidget:
    page.typing_not_allowed = named(QWidget(), "settings.typing_not_allowed")
    #: macOS System Settings' own names: keep them as the Mac shows them
    msg = note(
        _tr(
            "Polyglotic isn't allowed to type into other apps, so nothing you say is typed. In System Settings, open Privacy & Security, then Accessibility, and turn on Polyglotic."
        )
    )
    page.typing_settings = action_button(
        _tr("Open System Settings"),
        "settings.typing_settings",
        clicked=page.typing_settings_wanted,
    )
    rows = fill(column(page.typing_not_allowed, spacing=8), msg)
    rows.addWidget(page.typing_settings, 0, Qt.AlignmentFlag.AlignLeft)
    page.typing_not_allowed.hide()
    return page.typing_not_allowed


def keep_sessions_row(page: "SettingsPage") -> Card:
    row = Card(_tr("Keep sessions"))
    combo = page.keep_for = named(
        DescribedCombo(), "settings.keep_for", _tr("Keep sessions")
    )
    for choice in KEEP_FOR:
        combo.add_choice(keep_for_words(choice), choice, keep_for_note(choice))
    combo.activated.connect(lambda _i: page.keep_for_chosen.emit(combo.currentData()))
    info_text = pc_or_mac(
        _tr(
            "Kept sessions and their audio stay on this PC only. Nothing in History is sent to us or anyone else."
        ),
        _tr(
            "Kept sessions and their audio stay on this Mac only. Nothing in History is sent to us or anyone else."
        ),
    )
    page.keep_info = InfoButton(info_text, "settings.keep_info")
    title_line(row, combo, expand=True, info=page.keep_info)
    page.history_restart_note = note(_tr("From the next start"), hidden=True)
    page._history_usage, page._history_deleting = None, False
    page.history_storage, page.history_delete_question = QWidget(), QWidget()
    storage = column(page.history_storage)
    page.history_usage = note("", "settings.history_usage")
    page.delete_history = action_button(
        _tr("Delete all history…"),
        "settings.delete_history",
        clicked=page._ask_delete_history,
    )
    storage.addWidget(page.history_usage)
    storage.addWidget(page.delete_history, 0, Qt.AlignmentFlag.AlignLeft)
    page.history_delete_text = note("")
    page.history_delete_cancel = action_button(
        _tr("Cancel"),
        "settings.delete_history.cancel",
        clicked=page._cancel_delete_history,
    )
    page.history_delete_accept = action_button(
        _tr("Delete all"),
        "settings.delete_history.confirm",
        kind="danger",
        clicked=page._confirm_delete_history,
    )
    actions = line(page.history_delete_cancel, page.history_delete_accept, inset=False)
    actions.add_stretch()
    fill(column(page.history_delete_question), page.history_delete_text, actions)
    storage.addWidget(page.history_delete_question)
    page.history_delete_question.hide()
    page.history_storage.hide()
    page.history_delete_finished.connect(page._finish_delete_history)
    row.add(page.history_restart_note)
    row.add(page.history_storage)
    return row


def recording_row(page: "SettingsPage") -> Card:
    page.audio_clips = ClipSettings()
    return page.audio_clips


def language_line(
    page: "SettingsPage", row: Card, languages: Sequence[tuple[str, str]]
) -> None:
    picker = page.language_picker = named(
        DescribedCombo(), "settings.language_picker", _tr("The app's language")
    )
    picker.view().setAccessibleName(_tr("The app's language"))
    picker.view().window().setMinimumSize(1, 1)
    page.language_info = InfoButton(
        _tr(
            "Menus, buttons and help - not your captions. It changes the next time Polyglotic starts."
        ),
        "settings.language_info",
    )
    items = [("", pc_or_mac(_tr("Like this PC"), _tr("Like this Mac"))), *languages]
    for code, name in items:
        picker.add_choice(name, code, interface_language_note(code))
    picker.currentIndexChanged.connect(page._language_picked)
    title_line(row, picker, expand=True, info=page.language_info)
    page.language_later = note(
        _tr("From the next start"), "settings.language_later", hidden=True
    )
    page.language_restart = action_button(
        _tr("Restart now"),
        "settings.language_restart",
        kind="primary",
        clicked=page.language_restart_wanted,
        hidden=True,
    )
    page.language_defer = action_button(
        _tr("Later"),
        "settings.language_defer",
        kind="quiet",
        clicked=page._defer_language_restart,
        hidden=True,
    )
    row.add(
        line(
            page.language_later, page.language_restart, page.language_defer, inset=False
        )
    )
    page.language_draft = note(_tr("Machine draft"), "settings.language_draft")
    page.language_draft_info = InfoButton(
        _tr("No native speaker has checked the app's text in this language yet."),
        "settings.language_draft_info",
    )
    page.language_wrong = ghost(
        _tr("Tell us what reads wrong"), "settings.language_wrong"
    )
    page.language_wrong.clicked.connect(page.translation_feedback_wanted)
    row.add(
        line(
            page.language_draft,
            page.language_draft_info,
            page.language_wrong,
            inset=False,
        )
    )
    page.show_draft(False)
