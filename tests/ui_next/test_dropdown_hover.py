"""Consistent, high-visibility hover highlights on dropdowns and list popups."""

from __future__ import annotations

import re
from dataclasses import asdict

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QListView
from tests.ui_next.test_caption_window import window_of

from polyglotic_desktop.ui.theme import THEMES
from polyglotic_desktop.ui_next.caption.view_menu import menu_style, popover_style
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import Combo
from polyglotic_desktop.ui_next.language_picker import LanguagePicker
from polyglotic_desktop.ui_next.panel_glass import panel_stylesheet
from polyglotic_desktop.ui_next.settings_popover import (
    DARK_PALETTE,
    LANGUAGE_ROWS,
    LIGHT_PALETTE,
    SettingsPopover,
    _style,
)
from polyglotic_desktop.ui_next.spoken_list import HEADING, SpokenLanguageList
from polyglotic_desktop.ui_next.views.caption_window import LIGHT_PANEL, CaptionLook


def _alpha_of(css_value: str) -> float:
    match = re.search(r"rgba\([^,]+,[^,]+,[^,]+,\s*([0-9.]+)\)", css_value)
    assert match is not None, f"expected rgba(...) in {css_value!r}"
    return float(match.group(1))


def test_popover_qss_has_distinct_hover_and_keeps_headings_flat() -> None:
    for palette, min_alpha in ((DARK_PALETTE, 0.14), (LIGHT_PALETTE, 0.10)):
        sheet = _style(palette)
        assert "SettingsPopover QListWidget::item:hover:!selected" in sheet
        assert "SettingsPopover QListWidget::item:selected:hover" in sheet
        assert "SettingsPopover QListWidget::item:disabled:hover" in sheet
        assert f"background: {palette.hover};" in sheet
        assert palette.hover != palette.checked
        assert _alpha_of(palette.hover) >= min_alpha


def test_app_qss_has_combo_and_list_hover_distinct_from_selected() -> None:
    light = asdict(THEMES["margin"].light)
    for tokens, min_alpha in ((style.MARGIN_DARK, 0.12), (light, 0.09)):
        sheet = style.stylesheet(style.Theme(tokens))
        assert "QComboBox QAbstractItemView::item:hover:!selected" in sheet
        assert "QComboBox QAbstractItemView::item:disabled:hover" in sheet
        assert "QListWidget::item:hover:!selected" in sheet
        assert "QListWidget::item:disabled:hover" in sheet
        hover_match = re.search(
            r"QComboBox QAbstractItemView::item:hover:!selected\s*\{\s*background:\s*([^;]+);",
            sheet,
        )
        assert hover_match is not None
        hover_bg = hover_match.group(1).strip()
        assert hover_bg != tokens["SURFACE_2"]
        assert hover_bg != tokens["SURFACE_3"]
        assert hover_bg != tokens["MARKER"]
        assert _alpha_of(hover_bg) >= min_alpha


def test_panel_glass_and_view_menu_hover_rules() -> None:
    for bg, min_alpha in ((CaptionLook().background, 0.14), (LIGHT_PANEL, 0.09)):
        menu_qss = menu_style(bg)
        pop_qss = popover_style(bg)
        menu_hover = re.search(
            r"QMenu::item:selected\s*\{\s*background:\s*([^;]+);", menu_qss
        )
        pop_hover = re.search(
            r"QFrame\.vm-radio:hover\s*\{\s*background:\s*([^;]+);", pop_qss
        )
        pop_sel = re.search(
            r'QFrame\.vm-radio\[selected="true"\]\s*\{\s*background:\s*([^;]+);',
            pop_qss,
        )
        assert menu_hover is not None and _alpha_of(menu_hover.group(1)) >= min_alpha
        assert pop_hover is not None and _alpha_of(pop_hover.group(1)) >= min_alpha
        assert pop_sel is not None and pop_hover.group(1) != pop_sel.group(1)

    light = asdict(THEMES["margin"].light)
    for tokens, look in (
        (style.MARGIN_DARK, CaptionLook().with_panel("dark", True)),
        (light, CaptionLook().with_panel("light", False)),
    ):
        theme = style.Theme(tokens)
        sheet = panel_stylesheet(theme, look=look, docked=True)
        assert "QComboBox QAbstractItemView::item:hover:!selected" in sheet
        assert "QComboBox QAbstractItemView::item:disabled:hover" in sheet


def _assert_hover_tracking(view: object) -> None:
    from PySide6.QtWidgets import QAbstractItemView

    assert isinstance(view, QAbstractItemView)
    assert view.hasMouseTracking() is True
    assert view.testAttribute(Qt.WidgetAttribute.WA_Hover) is True
    viewport = view.viewport()
    assert viewport is not None
    assert viewport.hasMouseTracking() is True
    assert viewport.testAttribute(Qt.WidgetAttribute.WA_Hover) is True


def test_dropdown_views_enable_hover_tracking_and_keep_headings_disabled(
    qapp: QApplication,
) -> None:
    combo = Combo()
    combo.addItems(["One", "Two"])
    combo.setView(QListView(combo))
    _assert_hover_tracking(combo.view())

    picker = LanguagePicker([("en", "English"), ("ja", "日本語")], "en")
    _assert_hover_tracking(picker.languages)
    picker.close()

    spoken = SpokenLanguageList(picker, searchable=False)
    spoken.open(None)
    assert spoken.items is not None
    _assert_hover_tracking(spoken.items)
    headings = [
        spoken.items.item(i)
        for i in range(spoken.items.count())
        if spoken.items.item(i).data(Qt.ItemDataRole.UserRole + 1) == HEADING
    ]
    assert headings
    assert all(not (item.flags() & Qt.ItemFlag.ItemIsEnabled) for item in headings)

    window = window_of(qapp, captions=0)
    try:
        lang_pop = SettingsPopover(window, rows=LANGUAGE_ROWS)
        _assert_hover_tracking(lang_pop.languages)
        _assert_hover_tracking(lang_pop.second_choices)
        assert lang_pop.spoken_choices is not None

        settings_pop = SettingsPopover(window)
        _assert_hover_tracking(settings_pop.apps)
    finally:
        window.close()
        window.deleteLater()
        picker.deleteLater()
        combo.deleteLater()
