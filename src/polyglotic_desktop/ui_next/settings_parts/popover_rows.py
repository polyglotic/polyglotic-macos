"""Row builders for SettingsPopover."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QWidget,
)

from polyglotic_desktop.ui_next.caption import presentation
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import (
    INSET,
    SwitchButton,
    TickButton,
    enable_dropdown_hover,
)
from polyglotic_desktop.ui_next.kit.form import column as form_column
from polyglotic_desktop.ui_next.kit.form import fill, named, segmented
from polyglotic_desktop.ui_next.kit.languages import (
    language_name,
    not_offered_note,
    target_languages,
)
from polyglotic_desktop.ui_next.settings_parts.popover_style import (
    LIST_HEIGHT,
    SizeSlider,
    WheelFreeSlider,
    _Follows,
    app_choice_text,
    app_choice_tip,
)
from polyglotic_desktop.ui_next.spoken_list import SpokenLanguageList
from polyglotic_desktop.ui_next.views.caption_window import (
    FINE_STEP,
    ORIGINAL_ONLY,
    TRANSLATION_SIZES,
)
from polyglotic_desktop.ui_next.views.captions import CAPTION_TEXT_SIZES

if TYPE_CHECKING:
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QSlider, QVBoxLayout

    from polyglotic_desktop.ui_next.settings_popover import SettingsPopover


def _tr(text: str) -> str:
    return QApplication.translate("SettingsPopover", text)


def make_button(
    pop: SettingsPopover,
    action: QAction,
    parent: QWidget | None = None,
    segment: bool = False,
    switch: bool = False,
) -> QPushButton:
    """A button for `action` showing its words, check state, and enabled state."""
    ink = pop._palette().ink
    owner = parent or pop
    button: QPushButton = (
        SwitchButton(owner, ink) if switch else TickButton(owner, ink[:2])
    )
    named(
        button,
        f"settings_popover.{action.objectName()}",
        segment=segment,
        tick=action.isCheckable() and not segment and not switch,
        switch=switch,
        **({} if segment or switch else {"kind": "ghost"}),
    )
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    _Follows(button, action)
    button.clicked.connect(lambda: action.trigger())
    return button


def make_wide(
    pop: SettingsPopover, action: QAction, switch: bool = False
) -> QPushButton:
    return make_button(pop, action, switch=switch)


def _row(pop: SettingsPopover) -> tuple[QWidget, QVBoxLayout]:
    row = QWidget(pop)
    return row, form_column(row, spacing=3)


def _list(
    parent: QWidget, name: str, chosen: Callable[[QListWidgetItem], None] | None = None
) -> QListWidget:
    found = named(QListWidget(parent), spoken=name)
    found.setMaximumHeight(style.px(LIST_HEIGHT))
    found.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
    enable_dropdown_hover(found)
    if chosen is not None:
        found.itemClicked.connect(chosen)
        found.itemActivated.connect(chosen)
    found.hide()
    return found


def _note(text: str, parent: QWidget) -> QLabel:
    note = named(QLabel(text, parent), note=True)
    note.setWordWrap(True)
    note.setContentsMargins(0, 4, 0, 2)
    return note


def make_divider(pop: SettingsPopover) -> QFrame:
    rule = named(QFrame(pop), "settings_popover.actions_divider")
    rule.setFixedHeight(1)
    rule.setStyleSheet(f"background: {pop._palette().line}; border: none;")
    return rule


def _bar_row(pop: SettingsPopover, switch: bool) -> QPushButton:
    if switch:
        button: QPushButton = named(SwitchButton(pop, pop._palette().ink), switch=True)
        button.setCheckable(True)
        button.clicked.connect(lambda on: pop._window.set_show_mic(bool(on)))
    else:
        button = named(QPushButton(pop), kind="ghost")
        button.clicked.connect(
            lambda: pop._window.toggle_languages(keyboard=pop.keyboard)
        )
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def _language_row(pop: SettingsPopover) -> QWidget:
    row, column, pop.language = _value_row(
        pop, _tr("Translate into"), "language_button", pop._toggle_languages
    )
    pop.language.setToolTip(
        _tr("The language this window's captions are translated into")
    )
    pop.languages = named(
        _list(row, _tr("Translate into"), pop._language_chosen),
        "settings_popover.languages",
    )
    for code, name in (
        (ORIGINAL_ONLY, _tr("Original only (no translation)")),
        *((str(c), language_name(str(c))) for c in target_languages()),
    ):
        item = QListWidgetItem(name)
        item.setData(Qt.ItemDataRole.UserRole, code)
        pop.languages.addItem(item)
    column.addWidget(pop.languages)
    pop.not_offered = _note(not_offered_note(), row)
    pop.not_offered.hide()
    column.addWidget(pop.not_offered)
    return row


def _spoken_row(pop: SettingsPopover) -> QWidget:
    row, column, pop.spoken = _value_row(
        pop, _tr("Spoken language"), "spoken_button", pop._toggle_spoken
    )
    pop.spoken.setToolTip(
        _tr(
            "What this app's speech is in. Detect finds the language each "
            "time someone speaks, and handles mixed talk. Name it and every "
            "caption is heard as that language: short or mumbled speech is "
            "never taken for another."
        )
    )
    pop.spoken_choices = named(
        SpokenLanguageList(
            row,
            searchable=False,
            recent=lambda: pop._window.recent_spoken(),
            dim=pop._palette().dim,
        ),
        "settings_popover.spoken_choices",
    )
    pop.spoken_choices.chosen.connect(pop._spoken_chosen)
    column.addWidget(pop.spoken_choices)
    pop.spoken_fallback = named(
        _note(
            _tr("Heard as Detect for now: another window hears a different language"),
            row,
        ),
        "settings_popover.spoken_fallback",
    )
    pop.spoken_fallback.setToolTip(
        _tr(
            "This server takes one spoken language for every window, so "
            "while the windows name different ones, every app is detected. "
            "Your choice is kept."
        )
    )
    pop.spoken_fallback.hide()
    column.addWidget(pop.spoken_fallback)
    return row


def _lyrics_row(pop: SettingsPopover) -> QWidget:
    row, column = _row(pop)
    column.setSpacing(0)
    column.addWidget(make_wide(pop, pop.owner.controls["lyrics"], switch=True))
    note = _note(_tr("Caption singing too: the music is sent while it plays"), row)
    note.setContentsMargins(0, 0, 0, 2)
    column.addWidget(note)
    return row


def _second_row(pop: SettingsPopover) -> QWidget:
    row, column = _row(pop)
    pop.second_title = QLabel(row)
    pop.second_title.setWordWrap(True)
    pop.second = named(QPushButton(row), "settings_popover.second_button", segment=True)
    pop.second.setCursor(Qt.CursorShape.PointingHandCursor)
    pop.second.clicked.connect(pop._toggle_second)
    line = pop.second_line = fill(QHBoxLayout(), pop.second, 1)
    line.setContentsMargins(INSET - 1, 0, 0, 0)
    pop.second_choices = named(
        _list(row, _tr("Lines already in this window's language"), pop._second_chosen),
        "settings_popover.second_choices",
    )
    fill(column, pop.second_title, line, pop.second_choices)
    return row


def _value_row(
    pop: SettingsPopover, title: str, name: str, toggle: Callable[[], None]
) -> tuple[QWidget, QVBoxLayout, QPushButton]:
    row, column = _row(pop)
    chip = named(QPushButton(row), f"settings_popover.{name}", segment=True)
    chip.setCursor(Qt.CursorShape.PointingHandCursor)
    chip.clicked.connect(toggle)
    column.addLayout(fill(QHBoxLayout(), QLabel(title), 1, chip))
    return row, column, chip


def _app_row(pop: SettingsPopover) -> QWidget:
    row, column, pop.app = _value_row(
        pop, _tr("Source"), "app_button", lambda: toggle_apps(pop)
    )
    pop.app.setToolTip(_tr("The app this window captions - pick another here"))
    pop.apps = named(_list(row, _tr("Source")), "settings_popover.apps")
    pop.apps.itemClicked.connect(lambda item: app_chosen(pop, item))
    column.addWidget(pop.apps)
    pop.no_app = _note(_tr("Don't see your app? Play some sound in it."), row)
    pop.no_app.hide()
    column.addWidget(pop.no_app)
    return row


def toggle_apps(pop: SettingsPopover) -> None:
    if pop.apps.isHidden():
        list_apps(pop)
    pop.apps.setVisible(pop.apps.isHidden())
    pop.refresh()


def list_apps(pop: SettingsPopover) -> None:
    pop.apps.clear()
    current = pop._window.key
    for choice in pop._window.app_choices():
        item = QListWidgetItem(app_choice_text(choice))
        item.setData(Qt.ItemDataRole.UserRole, choice.name)
        item.setToolTip(app_choice_tip(choice))
        pop.apps.addItem(item)
        item.setSelected(choice.name == current)


def app_chosen(pop: SettingsPopover, item: QListWidgetItem) -> None:
    pop.apps.hide()
    name = str(item.data(Qt.ItemDataRole.UserRole))
    if name != pop._window.key:
        pop._window.app_wanted.emit(name)
    pop.refresh()


def _sized(
    pop: SettingsPopover,
    title: str,
    names: tuple[str, str],
    said: tuple[str, str],
    slider: QSlider,
    trailing: QWidget | None = None,
) -> tuple[QWidget, QLabel]:
    row, column = _row(pop)
    heading = QLabel(title, row)
    if trailing is not None:
        header = fill(QHBoxLayout(), heading, 1, trailing)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        column.addLayout(header)
    else:
        column.addWidget(heading)
    smaller, bigger = (
        named(make_button(pop, pop.owner.controls[n], row, True), spoken=s)
        for n, s in zip(names, said, strict=True)
    )
    slider.setParent(row)
    slider.setAccessibleName(title)
    line = fill(QHBoxLayout(), smaller, slider, bigger)
    line.setContentsMargins(INSET - 1, 0, 0, 0)
    line.setSpacing(6)
    line.setStretch(1, 1)
    column.addLayout(line)
    return row, heading


def _size_slider(
    pop: SettingsPopover, sizes: tuple[float, float], name: str, index: int
) -> SizeSlider:
    slider = named(SizeSlider(*sizes, FINE_STEP, pop), name)
    slider.valueChanged.connect(
        lambda _: presentation.choose_size(pop._window, index, slider.chosen())
    )
    return slider


def _text_size_row(pop: SettingsPopover) -> QWidget:
    pop.text_slider = _size_slider(
        pop, CAPTION_TEXT_SIZES, "settings_popover.text_size_slider", 0
    )
    row, pop.text_size = _sized(
        pop,
        _tr("Caption size"),
        ("smaller", "bigger"),
        (_tr("Smaller caption size"), _tr("Bigger caption size")),
        pop.text_slider,
    )
    return row


def _translation_size_row(pop: SettingsPopover) -> QWidget:
    pop.translation_slider = _size_slider(
        pop, TRANSLATION_SIZES, "settings_popover.translation_size_slider", 1
    )
    pop.translation_match = named(
        make_button(pop, pop.owner.controls["translation_same"], pop, True),
        spoken=_tr("Match translation size to caption size"),
    )
    row, pop.translation_size = _sized(
        pop,
        _tr("Translation size"),
        ("translation_smaller", "translation_bigger"),
        (_tr("Smaller translation size"), _tr("Bigger translation size")),
        pop.translation_slider,
        trailing=pop.translation_match,
    )
    return row


def _panel_row(pop: SettingsPopover) -> QWidget:
    row, column = _row(pop)
    column.setSpacing(0)
    column.addWidget(QLabel(_tr("Panel"), row))
    pop.panel = segmented(
        [("dark", _tr("Dark")), ("light", _tr("Light")), ("app", _tr("Match the app"))],
        spoken=_tr("Panel"),
        initial=pop.owner.look.panel,
        on_change=pop.owner.panel_wanted.emit,
    )
    for button in pop.panel.buttons:
        button.setProperty("segment", True)
    column.addWidget(pop.panel)
    return row


def _opacity_row(pop: SettingsPopover) -> QWidget:
    row, column = _row(pop)
    pop.opacity_label = QLabel(row)
    pop.opacity_slider = named(
        WheelFreeSlider(Qt.Orientation.Horizontal, row),
        "settings_popover.opacity_slider",
        _tr("Panel: how solid"),
    )
    pop.opacity_slider.setRange(0, 100)
    pop.opacity_slider.valueChanged.connect(
        lambda percent: pop.owner.opacity_wanted.emit(percent / 100)
    )
    line = fill(QHBoxLayout(), pop.opacity_slider)
    line.setContentsMargins(INSET - 1, 0, 0, 0)
    fill(column, pop.opacity_label, line)
    return row


def _switch_row(key: str) -> Callable[[SettingsPopover], QWidget]:
    return lambda pop: make_wide(pop, pop.owner.controls[key], switch=True)


ROW_BUILDERS: dict[str, Callable[[SettingsPopover], QWidget]] = {
    "bar_languages": lambda pop: _bar_row(pop, False),
    "bar_mic": lambda pop: _bar_row(pop, True),
    "language": _language_row,
    "spoken": _spoken_row,
    "lyrics": _lyrics_row,
    "second": _second_row,
    "app": _app_row,
    "start_like_this": _switch_row("start_like_this"),
    "ask_set_up": _switch_row("ask_set_up"),
    "text_size": _text_size_row,
    "translation_size": _translation_size_row,
    "panel": _panel_row,
    "opacity": _opacity_row,
    "on_top": _switch_row("on_top"),
}
