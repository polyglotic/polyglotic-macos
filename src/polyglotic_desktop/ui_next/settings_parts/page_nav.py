"""Summaries, search indexing, and section navigation helpers for SettingsPage."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

import shiboken6
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.listening.display import JapaneseReading, WordLinks
from polyglotic_desktop.core.listening.hotkeys import DICTATE
from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ui_next.kit.controls import Segmented
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.panels import ReadingLinesPanel
from polyglotic_desktop.ui_next.settings_finder import (
    index_elsewhere,
    index_hotkeys,
    search_words,
)
from polyglotic_desktop.ui_next.settings_groups import (
    focus_home_control,
    language_label_summary,
)

ROW_ORDER = (
    "app_language",
    "light_dark",
    "text_size",
    "caption_contrast",
    "language_label",
    "word_links",
    "keep_sessions",
    "recording_mode",
    "keyboard_shortcuts",
)
"""Stable row names used by settings links and capture tools."""
_GROUP_SPECS: dict[str, tuple[Glyph, tuple[str, ...]]] = {
    "languages": (Glyph.LANGUAGES, ("app_language",)),
    "look": (
        Glyph.LOOK,
        ("light_dark", "text_size", "caption_contrast", "language_label"),
    ),
    "words": (Glyph.WORDS, ("word_links",)),
    "sessions": (Glyph.HISTORY, ("keep_sessions", "recording_mode")),
    "keys": (Glyph.KEYS, ("keyboard_shortcuts",)),
}
GROUPS = tuple(_GROUP_SPECS)
_GROUP_ICONS = {k: icon for k, (icon, _) in _GROUP_SPECS.items()}
_GROUP_ROWS = {k: rows for k, (_, rows) in _GROUP_SPECS.items()}
_ROW_TO_GROUP = {key: group for group, rows in _GROUP_ROWS.items() for key in rows}
IN_ROWS = {
    "app": "look",
    "appearance": "look",
    "hotkeys": "keyboard_shortcuts",
    "dictation": "keyboard_shortcuts",
    "shortcuts": "keyboard_shortcuts",
    "links": "word_links",
    "captions": "word_links",
    "learning": "word_links",
    "speech": "listening",
}
"""Old section names mapped to the row that now holds them."""
DETAILS = frozenset({"readings"})
SETTINGS_GROUP_GAP = tunable(
    "settings.group_gap_px",
    8,
    "px",
    (4, 40),
    source="Vertical spacing between top-level accordion sections in Settings",
)
ARRIVED_LIT_SEC = tunable(
    "settings.arrived_row_lit",
    1.8,
    "seconds",
    (0.5, 10.0),
    source="Highlight duration after landing on a Settings row (1.8 s)",
)


def _combo_items(combo: QComboBox) -> str:
    return " ".join(combo.itemText(i) for i in range(combo.count()))


def _set_shown(widget: QWidget, visible: bool) -> None:
    """Change explicit visibility only when needed, avoiding eager layout polish."""
    if widget.isHidden() == visible:
        widget.setVisible(visible)


if TYPE_CHECKING:
    from PySide6.QtWidgets import QComboBox, QWidget

    from polyglotic_desktop.ui_next.settings_page import SettingsPage


def _tr(text: str) -> str:
    return QApplication.translate("Settings", text)


def selected(control: Segmented) -> str:
    button = control.button_for(control.value())
    return button.text() if button is not None else ""


def contrast_words(page: SettingsPage) -> str:
    value = page.caption_contrast.value()
    return (
        _tr("Softer contrast")
        if value < 0
        else _tr("Crisper contrast")
        if value > 0
        else _tr("Standard contrast")
    )


def readings_active(page: SettingsPage) -> bool:
    look = page._look.value
    return bool(look.reading_lines) or (
        look.japanese_reading is not JapaneseReading.OFF
    )


def languages_summary(page: SettingsPage) -> str:
    if page.language_picker.currentData():
        language = page.language_picker.currentText()
    else:
        language = pc_or_mac(
            _tr("Language like this PC"), _tr("Language like this Mac")
        )
    parts = [language]
    if page.mandarin_card is not None:
        parts.append(
            _tr("Chinese: {script}").format(script=page.mandarin_card.mandarin_words())
        )
    parts.append(_tr("Readings on") if readings_active(page) else _tr("Readings off"))
    return " · ".join(parts)


def look_summary(page: SettingsPage) -> str:
    if page.window_theme.value() == "system":
        theme = pc_or_mac(_tr("Theme like this PC"), _tr("Theme like this Mac"))
    else:
        theme = selected(page.window_theme)
    size = {
        "smaller": _tr("Smaller text"),
        "normal": _tr("Normal text"),
        "larger": _tr("Larger text"),
        "largest": _tr("Largest text"),
    }.get(str(page.text_size.value()), selected(page.text_size))
    return " · ".join(
        part
        for part in (
            theme,
            size,
            contrast_words(page),
            language_label_summary(page._look.value.language_label),
        )
        if part
    )


def words_summary(page: SettingsPage) -> str:
    look = page._look.value
    if look.word_links is WordLinks.OFF or look.word_link_coverage is LinkChoice.OFF:
        return _tr("Word links · Off")
    style_words = selected(page.word_links.word_links)
    if look.word_link_coverage is LinkChoice.PAST_KNOWN:
        return _tr("Word links · {value} · Beyond your level").format(value=style_words)
    return _tr("Word links · {value}").format(value=style_words)


def refresh_group_summaries(page: SettingsPage) -> None:
    if page._finder.field.text().strip():
        return
    values = {
        "languages": languages_summary(page),
        "look": look_summary(page),
        "words": words_summary(page),
        "sessions": page.keep_for.currentText(),
        "keys": _tr("Dictation on")
        if page.dictation_on.switch.isChecked()
        else _tr("Dictation off"),
    }
    if page.audio_clips.recording_available:
        clipping = (
            _tr("Clipping on")
            if page.audio_clips.clipping.switch.isChecked()
            else _tr("Clipping off")
        )
        values["sessions"] += f" · {clipping}"
    for group, text in values.items():
        page._sections[group].set_summary(text)
    page.readings_sub.set_summary(
        _tr("Readings on") if readings_active(page) else _tr("Readings off")
    )


def index_settings(page: SettingsPage) -> None:
    values: dict[str, Callable[[], str]] = {
        "app_language": page.language_picker.currentText,
        "light_dark": partial(selected, page.window_theme),
        "text_size": partial(selected, page.text_size),
        "caption_contrast": partial(contrast_words, page),
        "language_label": page.language_label.currentText,
        "word_links": partial(selected, page.word_links.word_links),
        "keep_sessions": page.keep_for.currentText,
    }
    aliases = search_words()
    terms = {
        k: _combo_items(c)
        for k, c in (
            ("app_language", page.language_picker),
            ("language_label", page.language_label),
            ("keep_sessions", page.keep_for),
        )
    }
    terms["recording_mode"] = page.audio_clips.manage.text()
    for key, words in aliases.items():
        terms[key] = f"{terms.get(key, '')} {words}".strip()
    terms["word_links"] += f" {_tr('New words')} {aliases['new_words']}"
    if page.audio_clips.recording_available:
        terms["recording_mode"] += f" {page.audio_clips.clipping.switch.text()}"
    add = page._finder.add
    groups = page._group_names

    def entry(
        key: str,
        title: str,
        group: str,
        available: QWidget | None = None,
        value: Callable[[], str] | None = None,
    ) -> None:
        add(
            key,
            title,
            groups[group],
            page.show_section,
            available=available,
            value=value,
            terms=terms.get(key, ""),
        )

    for group, keys in _GROUP_ROWS.items():
        for key in keys:
            card = page.rows[key]
            entry(key, card.accessibleName(), group, card, values.get(key))
    entry("readings", _tr("Readings"), "languages")
    index_elsewhere(page._finder, aliases, partial(go_elsewhere, page))
    entry(
        "start_at_sign_in",
        page.start_at_sign_in.switch.text(),
        "look",
        page.start_at_sign_in,
    )
    entry(
        "caption_on_top",
        page.caption_on_top.switch.text(),
        "look",
        page.caption_on_top,
    )
    entry("notices", page.notices.text(), "look", page.notices)
    entry(
        "delete_history", page.delete_history.text(), "sessions", page.history_storage
    )
    entry("link_limits", _tr("Per-language link limits"), "words")
    entry(
        "side_panel_tab",
        _tr("Side panel"),
        "sessions",
        value=page.sessions_extras.side_panel_tab.currentText,
    )
    entry(
        "open_transcript_on_close",
        _tr("Open the transcript when a caption window closes"),
        "sessions",
    )
    entry("sessions_own_speech", _tr("Your own speech"), "sessions")
    if page.mandarin_card is not None:
        mc = page.mandarin_card
        entry(
            "mandarin_script",
            _tr("Show Mandarin in"),
            "languages",
            mc.mandarin_script,
            mc.mandarin_words,
        )
    index_hotkeys(
        page._finder,
        groups["keys"],
        page.hotkeys_card,
        lambda: (
            page.dictation_key.text()
            if page.dictation_on.switch.isChecked()
            else _tr("Dictation off")
        ),
        page.show_section,
        aliases["keyboard_shortcuts"],
    )


def go_elsewhere(page: SettingsPage, destination: str, key: str) -> None:
    if destination == "caption_settings":
        page._finder.field.clear()
        page.open_caption_settings_wanted.emit()
        return
    if destination == "sessions":
        page._finder.field.clear()
        page.show_section("sessions")
        return
    window = page.window()
    if isinstance(window, MainWindow):
        page._finder.field.clear()
        window.go_to(destination)
        if destination == "home" and (home := window.pages.get("home")) is not None:
            focus_home_control(home, key)


def focus_search(page: SettingsPage) -> None:
    page.verticalScrollBar().setValue(0)
    page._finder.field.setFocus(Qt.FocusReason.ShortcutFocusReason)
    page._finder.field.selectAll()


def stop_key_listening(page: SettingsPage) -> None:
    page.dictation_key.stop()
    for entry in (
        *page.hotkeys_card.lines.values(),
        *page.hotkeys_card.local.values(),
    ):
        entry.box.stop()


def ensure_reading(page: SettingsPage) -> None:
    if page.reading is None:
        page.reading = ReadingLinesPanel(
            page._look, notes=True, japanese_readings=page._japanese_readings
        )
        if page.reading.title is not None:
            page.reading.title.hide()
        page.readings_sub.add_widget(page.reading)


def _activate(widget: QWidget) -> None:
    if (layout := widget.layout()) is not None:
        layout.activate()


def ensure_header_visible(page: SettingsPage, header: QWidget) -> None:
    for section in page._sections.values():
        _activate(section)
    _activate(page.rows_box)
    if (inner := page.widget()) is not None:
        _activate(inner)
        inner.adjustSize()
    page.ensureWidgetVisible(header)


def toggle_group(page: SettingsPage, group: str) -> None:
    if page._current == group:
        open_group(page, "", reset_scroll=False)
        light(page, None)
        return
    open_group(page, group, reset_scroll=False)
    if page.isVisible() and group in page._sections:
        ensure_header_visible(page, page._sections[group].header)


def show_section(page: SettingsPage, key: str) -> None:
    if key in DETAILS:
        open_group(page, "languages", reset_scroll=False)
        page.readings_sub.set_expanded(True)
        if page.reading is not None:
            land(page, page.reading)
        return
    key = IN_ROWS.get(key, key)
    if (group := _ROW_TO_GROUP.get(key)) is not None:
        open_group(page, group, reset_scroll=False)
        if group == "words":
            page.word_links.expand_sub("word_links_style")
        return land(page, page.rows[key])
    if key.startswith("hotkey."):
        target = hotkey_target(page, key.removeprefix("hotkey."))
        open_group(page, "keys", reset_scroll=False)
        return land(page, target)
    ex = page.sessions_extras
    direct: dict[str, tuple[str, QWidget | None]] = {
        "start_at_sign_in": ("look", page.start_at_sign_in.switch),
        "notices": ("look", page.notices),
        "delete_history": ("sessions", page.delete_history),
        "mandarin_script": ("languages", page.mandarin_card),
        "listening": ("sessions", page.listening_card),
        "link_limits": ("words", page.word_links.link_limits_row),
        "side_panel_tab": ("sessions", ex.side_panel_row),
        "open_transcript_on_close": ("sessions", ex.open_on_close_row),
        "sessions_own_speech": ("sessions", ex.own_speech_row),
    }
    if (hit := direct.get(key)) is not None:
        open_group(page, hit[0], reset_scroll=False)
        if key == "link_limits":
            page.word_links.expand_sub("link_limits")
        if hit[1] is not None:
            land(page, hit[1])
        return
    if key in page._sections:
        open_group(page, key, reset_scroll=False)
        if key == "words" and not page.word_links.expanded_sub():
            page.word_links.expand_sub("word_links_style")
        if page.isVisible():
            ensure_header_visible(page, page._sections[key].header)
        return
    open_group(page, "")


def hotkey_target(page: SettingsPage, name: str) -> QWidget:
    card = page.hotkeys_card
    if (entry := card.lines.get(name) or card.local.get(name)) is not None:
        return entry.box
    if name == "line_keys":
        return card.line_switch.switch
    if name == DICTATE:
        return page.dictation_key
    return card.fixed_shortcuts if name.startswith("fixed.") else card


def open_group(page: SettingsPage, group: str, *, reset_scroll: bool = True) -> None:
    page._landing = None
    if page._current == "keys" and group != "keys":
        stop_key_listening(page)
    page._current = group
    if group == "sessions":
        if page._make_never_keep is not None:
            column = page.rows["keep_sessions"].column
            column.insertWidget(
                column.indexOf(page.history_storage), page._make_never_keep()
            )
            page._make_never_keep = None
        page._refresh_history_storage()
    page._finder.field.clear()
    show_content(page)
    if reset_scroll:
        page.verticalScrollBar().setValue(0)
        page._heading.setFocus(Qt.FocusReason.OtherFocusReason)


def show_content(page: SettingsPage, searching: bool = False) -> None:
    group = page._current
    page._heading.setText(_tr("Settings"))
    for key, section in page._sections.items():
        section.set_expanded(key == group)
    _set_shown(page.rows_box, not searching)
    if not searching:
        refresh_group_summaries(page)


def land(page: SettingsPage, row: QWidget) -> None:
    if not page.isVisible():
        page._landing = row
        return
    page._landing = None
    if (inner := page.widget()) is None:
        return
    for sub in (page.word_links.style_sub, page.word_links.limits_sub):
        if sub is not None and sub.is_expanded():
            sub.body_layout.activate()
            _activate(sub)
    widget: QWidget | None = row
    while widget is not None and widget is not inner:
        _activate(widget)
        widget = widget.parentWidget()
    _activate(inner)
    if row.focusPolicy() != Qt.FocusPolicy.NoFocus:
        row.setFocus(Qt.FocusReason.OtherFocusReason)
    y = row.mapTo(page.viewport(), QPoint(0, 0)).y()
    if not 0 <= y < page.viewport().height():
        page.verticalScrollBar().setValue(row.mapTo(inner, QPoint(0, 0)).y())
    light(page, row_of(page, row))
    page._unlight.start(round(ARRIVED_LIT_SEC.value * 1000))


def row_of(page: SettingsPage, target: QWidget) -> QWidget | None:
    found: QWidget | None = target
    while found is not None and found is not page:
        if found.property("settingsRow"):
            return found
        found = found.parentWidget()
    return None


def light(page: SettingsPage, row: QWidget | None) -> None:
    for each, on in ((page._lit, False), (row, True)):
        if each is not None and shiboken6.isValid(each):
            each.setProperty("lit", on)
            each.style().unpolish(each)
            each.style().polish(each)
            each.update()
    page._lit = row
