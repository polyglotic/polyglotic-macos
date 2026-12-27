"""Settings and language controls for caption windows and joined columns.

Passive on Windows/macOS so opening never steals focus from a fullscreen app;
Linux uses a focusable window. Keyboard shortcuts always request focus.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QPainter
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractSlider,
    QApplication,
    QLayout,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QWidget,
)

from polyglotic_desktop.dialog_widgets import single_shot_weak
from polyglotic_desktop.ports.system import KeyState  # theirs: the OS's
from polyglotic_desktop.ui_next.caption import presentation
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.above_all import POPOVERS_TAKE_THE_KEYBOARD
from polyglotic_desktop.ui_next.kit.controls import SwitchButton, TickButton
from polyglotic_desktop.ui_next.kit.form import column as form_column
from polyglotic_desktop.ui_next.kit.languages import language_name, target_languages
from polyglotic_desktop.ui_next.settings_parts import popover_rows
from polyglotic_desktop.ui_next.settings_parts.popover_style import (
    ACCENT,
    ACTION_ROWS,
    BAR_ROWS,
    COLUMN_ROWS,
    DARK_PALETTE,
    DIM,
    FLAGS,
    GAP,
    INK,
    KEYBOARD_BAR_ROWS,
    KEYBOARD_FLAGS,
    LANGUAGE_ROWS,
    LIGHT_PALETTE,
    LINE,
    LIST_HEIGHT,
    POLL_MS,
    REGULAR_FLAGS,
    REGULAR_KEYBOARD_FLAGS,
    ROWS,
    SURFACE,
    TEXT,
    WIDTH,
    WINDOW_ROWS,
    SizeSlider,
    WheelFreeSlider,
    _chip_text,
    _Follows,
    _is_light_panel,
    _PopoverPalette,
    _style,
    app_choice_text,
    app_choice_tip,
    beside,
    second_text,
    second_tip,
    second_title,
    size_badge,
)
from polyglotic_desktop.ui_next.spoken_list import HEADING
from polyglotic_desktop.ui_next.spoken_list import chip_text as spoken_chip_text

if TYPE_CHECKING:
    from PySide6.QtCore import QObject
    from PySide6.QtGui import QAction, QPaintEvent, QShowEvent
    from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel

    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow
    from polyglotic_desktop.ui_next.kit.controls import Segmented
    from polyglotic_desktop.ui_next.spoken_list import SpokenLanguageList

__all__ = [
    "ACCENT",
    "ACTION_ROWS",
    "BAR_ROWS",
    "COLUMN_ROWS",
    "DARK_PALETTE",
    "DIM",
    "FLAGS",
    "GAP",
    "INK",
    "KEYBOARD_BAR_ROWS",
    "KEYBOARD_FLAGS",
    "LANGUAGE_ROWS",
    "LIGHT_PALETTE",
    "LINE",
    "LIST_HEIGHT",
    "POLL_MS",
    "POPOVERS_TAKE_THE_KEYBOARD",
    "ROWS",
    "SURFACE",
    "TEXT",
    "WIDTH",
    "WINDOW_ROWS",
    "KeyState",
    "SettingsPopover",
    "SizeSlider",
    "WheelFreeSlider",
    "_Follows",
    "_PopoverPalette",
    "_style",
    "app_choice_text",
    "app_choice_tip",
    "beside",
    "second_text",
    "second_tip",
    "second_title",
    "size_badge",
]


def _tr(text: str) -> str:
    return QApplication.translate("SettingsPopover", text)


class SettingsPopover(QWidget):
    """Settings popover for a caption window, joined column, or joined window."""

    if TYPE_CHECKING:
        language: QPushButton
        languages: QListWidget
        not_offered: QLabel
        spoken: QPushButton
        spoken_choices: SpokenLanguageList
        spoken_fallback: QLabel
        second_title: QLabel
        second: QPushButton
        second_line: QHBoxLayout
        second_choices: QListWidget
        app: QPushButton
        apps: QListWidget
        no_app: QLabel
        text_slider: SizeSlider
        text_size: QLabel
        translation_slider: SizeSlider
        translation_match: QPushButton
        translation_size: QLabel
        panel: Segmented
        opacity_label: QLabel
        opacity_slider: WheelFreeSlider

    def __init__(
        self,
        window: CaptionWindow | JoinedWindow,
        keys: KeyState | None = None,
        rows: tuple[str, ...] = ROWS,
    ) -> None:
        self._always_on_top = window.look.on_top
        super().__init__(
            window,  # its own window, owned by the caption window: goes with it
            self._flags_for(POPOVERS_TAKE_THE_KEYBOARD, self._always_on_top),
        )
        self.takes_the_keyboard = POPOVERS_TAKE_THE_KEYBOARD
        self._had_the_keyboard = False
        self._remapping = False
        if not self.takes_the_keyboard:
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        # Keep tool window visible on macOS while the captioned app is active.
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.owner = window
        self.setObjectName("settings_popover")
        self.setFont(style.ui_font())
        self._sheet = _style(self._palette())
        self.setStyleSheet(self._sheet)
        self.width_at_100 = WIDTH
        self.from_left = rows == LANGUAGE_ROWS
        self.setFixedWidth(style.px(self.width_at_100))
        self.keys = keys
        self.keyboard = False
        self._anchor = QRect()
        self._poll = QTimer(self, interval=POLL_MS)
        self._poll.timeout.connect(self._look_at_keys)
        self.rows: dict[str, QWidget] = {}
        self.actions_divider: QFrame | None = None
        column = form_column(self, margins=(12, 12, 12, 12), spacing=6)
        has_settings = False
        for name in rows:
            if name in ACTION_ROWS:
                if has_settings and self.actions_divider is None:
                    self.actions_divider = popover_rows.make_divider(self)
                    column.addWidget(self.actions_divider)
                row: QWidget = popover_rows.make_wide(self, self.owner.controls[name])
            else:
                has_settings = True
                row = (
                    popover_rows.ROW_BUILDERS[name](self)
                    if name in popover_rows.ROW_BUILDERS
                    else getattr(self, f"_{name}_row")()
                )
            row.setObjectName(f"settings_popover.{name}")
            self.rows[name] = row
            column.addWidget(row)
        self._switches = tuple(self.findChildren(SwitchButton))
        self._ticks = tuple(self.findChildren(TickButton))

    def _button(
        self,
        action: QAction,
        parent: QWidget | None = None,
        segment: bool = False,
        switch: bool = False,
    ) -> QPushButton:
        return popover_rows.make_button(
            self, action, parent=parent, segment=segment, switch=switch
        )

    def _wide(self, action: QAction, switch: bool = False) -> QPushButton:
        return popover_rows.make_button(self, action, switch=switch)

    _note = staticmethod(popover_rows._note)

    def _toggle_apps(self) -> None:
        popover_rows.toggle_apps(self)

    def _app_chosen(self, item: QListWidgetItem) -> None:
        popover_rows.app_chosen(self, item)

    def _palette(self) -> _PopoverPalette:
        light = _is_light_panel(self.owner.look.background)
        return LIGHT_PALETTE if light else DARK_PALETTE

    def _apply_theme(self) -> None:
        palette = self._palette()
        self.setStyleSheet(self._sheet)
        if self.actions_divider is not None:
            self.actions_divider.setStyleSheet(
                f"background: {palette.line}; border: none;"
            )
        for switch in self._switches:
            switch.ink = palette.ink
            switch.update()
        for tick in self._ticks:
            tick.ink = palette.ink[:2]
            tick.update()
        if hasattr(self, "spoken_choices"):
            self.spoken_choices.dim = palette.dim
            if self.spoken_choices.items is not None:
                dim = QColor(palette.dim)
                for index in range(self.spoken_choices.items.count()):
                    item = self.spoken_choices.items.item(index)
                    if item.data(Qt.ItemDataRole.UserRole + 1) == HEADING:
                        item.setForeground(dim)
        self.update()

    def _sync_theme(self, *, force: bool = False) -> bool:
        if not force and not self.isVisible():
            return False
        sheet = _style(self._palette())
        if sheet == self._sheet:
            return False
        self._sheet = sheet
        self._apply_theme()
        return True

    def showEvent(self, event: QShowEvent) -> None:
        if self._sync_theme(force=True):  # Set-up shows directly, without open_beside.
            self._fit()
        super().showEvent(event)

    # -- what it shows -------------------------------------------------------------------

    def _show_text_sizes(self) -> None:
        window = self._window
        per_language = window.language_sizes is not None
        codes = window.size_languages() if per_language else ()
        rows = (
            (
                "text_size",
                self.text_size,
                self.text_slider,
                _tr("Caption size"),
                window.view.text_size,
            ),
            (
                "translation_size",
                self.translation_size,
                self.translation_slider,
                _tr("Translation size"),
                window.choices.translation_size,
            ),
        )
        self.translation_match.setVisible(not per_language)
        for index, (name, heading, slider, title, fallback) in enumerate(rows):
            visible = (
                index < len(codes)
                if per_language
                else index == 0 or window.choices.target is not None
            )
            self.rows[name].setVisible(visible)
            if visible:
                if per_language:
                    title = language_name(codes[index])
                value = presentation.size_readout(window, index, fallback)
                slider.setAccessibleName(title)
                slider.show_size(value)
                badge = size_badge(value)
                heading.setText(
                    f"{title}  <span style='color:{self._palette().dim}'>{badge}</span>"
                )

    @property
    def _window(self) -> CaptionWindow:
        return cast("CaptionWindow", self.owner)

    def refresh(self) -> None:
        """Sync control labels, values, and visibility to the owning window."""
        if self.isVisible():
            self._sync_theme()
        for name, row_widget in (
            ("spoken", self._show_spoken),
            ("second", self._show_second),
            ("text_size", self._show_text_sizes),
        ):
            if name in self.rows:
                row_widget()
        if "lyrics" in self.rows:
            self.rows["lyrics"].setVisible(self._window.offers_lyrics)
        if "language" in self.rows:
            target = self._window.choices.target
            value = language_name(str(target)) if target else _tr("Original only")
            self.language.setText(_chip_text(value, self.languages.isVisible()))
            chosen = self._window.choices.translate_into
            for index in range(self.languages.count()):
                item = self.languages.item(index)
                item.setSelected(item.data(Qt.ItemDataRole.UserRole) == chosen)
            self.not_offered.setHidden(self.languages.isHidden())
        if "panel" in self.rows:
            self.panel.set_value(self.owner.look.panel)
        if "opacity" in self.rows:
            percent = round(self.owner.look.opacity * 100)
            with QSignalBlocker(self.opacity_slider):
                self.opacity_slider.setValue(percent)
            dim = self._palette().dim
            self.opacity_label.setText(
                f"{_tr('How solid')}  <span style='color:{dim}'>{percent}%</span>"
            )
        if "app" in self.rows:
            self.rows["app"].setVisible(bool(self._window.app_choices()))
            self.app.setText(_chip_text(self._window.label.name, self.apps.isVisible()))
            self.no_app.setHidden(self.apps.isHidden())
        if "join" in self.rows:
            self.rows["join"].setVisible(self._window.windows > 1)
        if "bar_languages" in self.rows:
            chip = self._window.chip
            row = cast(QPushButton, self.rows["bar_languages"])
            value = chip.accessibleName()
            row.setText(style.button_text(value))
            row.setAccessibleName(value)
            row.setVisible(self.keyboard or chip.isHidden())
        if "bar_mic" in self.rows:
            mic_row = cast(QPushButton, self.rows["bar_mic"])
            on = self._window.choices.show_mic
            mic_row.setText(style.button_text(_tr("Show my speech here")))
            mic_row.setChecked(on)
            mic_row.setAccessibleName(_tr("Show my speech here"))
            tip = self._window.mic_button.toolTip()
            mic_row.setToolTip(tip)
            mic_row.setAccessibleDescription(tip)
            mic_row.setVisible(self._window.mic_offered())
        self._fit()

    def _show_spoken(self) -> None:
        spoken = self._window.choices.spoken_language
        value = spoken_chip_text(spoken)
        self.spoken.setText(_chip_text(value, self.spoken_choices.isVisible()))
        self.spoken_choices.set_current(spoken)
        self.spoken_fallback.setVisible(self._window.spoken_fallback)

    def _show_second(self) -> None:
        target = self._window.choices.target
        spoken = self._window.choices.spoken
        shown = target is not None and spoken in (None, target)
        self.rows["second"].setVisible(shown)
        if target is None:
            self.second_choices.hide()
            return
        name = language_name(target)
        self.second_title.setText(second_title(name))
        self.second.setToolTip(second_tip(name))
        second = self._window.second_languages.get(target)
        value = second_text(second)
        self.second.setText(_chip_text(value, self.second_choices.isVisible()))
        for index in range(self.second_choices.count()):
            item = self.second_choices.item(index)
            item.setSelected(item.data(Qt.ItemDataRole.UserRole) == (second or ""))

    def _toggle_spoken(self) -> None:
        if self.spoken_choices.isHidden():
            self.spoken_choices.open(self._window.choices.spoken_language)
        else:
            self.spoken_choices.close_list()
        self.refresh()

    def _spoken_chosen(self, code: str | None) -> None:
        from polyglotic_desktop.ui_next.caption import presentation

        self.spoken_choices.close_list()
        presentation.choose_bar_language(self._window, "spoken_language", code or "")
        self.refresh()

    def _toggle_list(self, widget: QListWidget) -> None:
        show = widget.isHidden()
        widget.setVisible(show)
        if show and (selected := widget.selectedItems()):
            widget.scrollToItem(selected[0])
        self.refresh()

    def _toggle_second(self) -> None:
        if self.second_choices.isHidden():
            self._list_seconds()
        self._toggle_list(self.second_choices)

    def _list_seconds(self) -> None:
        """Leave as they are, then every language but the window's own."""
        self.second_choices.clear()
        target = self._window.choices.target
        choices = [("", _tr("Leave as they are"))] + [
            (str(code), language_name(str(code)))
            for code in target_languages()
            if code != target
        ]
        for code, name in choices:
            item = QListWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, code)
            self.second_choices.addItem(item)

    def _second_chosen(self, item: QListWidgetItem) -> None:
        self.second_choices.hide()
        self._window.set_second(str(item.data(Qt.ItemDataRole.UserRole)))
        self.refresh()

    def _toggle_languages(self) -> None:
        self._toggle_list(self.languages)

    def _language_chosen(self, item: QListWidgetItem) -> None:
        from polyglotic_desktop.ui_next.caption import presentation

        self.languages.hide()
        presentation.choose_bar_language(
            self._window, "translate_into", str(item.data(Qt.ItemDataRole.UserRole))
        )
        self.refresh()

    # -- opening, placing, closing ---------------------------------------------------------

    @staticmethod
    def _flags_for(takes_focus: bool, on_top: bool) -> Qt.WindowType:
        if takes_focus:
            return KEYBOARD_FLAGS if on_top else REGULAR_KEYBOARD_FLAGS
        return FLAGS if on_top else REGULAR_FLAGS

    def set_always_on_top(self, on_top: bool) -> None:
        """Match the caption window's regular vs always-on-top stacking mode."""
        self._always_on_top = on_top
        takes_focus = self.keyboard or self.takes_the_keyboard
        target = self._flags_for(takes_focus, on_top)
        if self.windowFlags() == target:
            return
        was_visible = self.isVisible()
        pos = self.pos()
        if takes_focus:
            self._remapping = True
            self._had_the_keyboard = False
            single_shot_weak(50, self, SettingsPopover._clear_remapping)
        if was_visible:
            self.hide()
        self.setWindowFlags(target)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, not takes_focus)
        if was_visible:
            self.move(pos)
            self.show()
            if takes_focus:
                self.raise_()
                self.activateWindow()

    def _clear_remapping(self) -> None:
        self._remapping = False

    def open_beside(self, anchor: QRect, *, keyboard: bool = False) -> None:
        """Show beside `anchor`. A shortcut can explicitly request focus."""
        on_top = self.owner.look.on_top
        if keyboard != self.keyboard or on_top != self._always_on_top:
            self.keyboard = keyboard
            self._always_on_top = on_top
            takes_focus = keyboard or self.takes_the_keyboard
            self.setWindowFlags(self._flags_for(takes_focus, on_top))
            self.setAttribute(
                Qt.WidgetAttribute.WA_ShowWithoutActivating, not takes_focus
            )
        self._anchor = QRect(anchor)
        self._sync_theme(force=True)
        for opened in ("languages", "apps", "spoken_choices", "second_choices"):
            if hasattr(self, opened):
                getattr(self, opened).hide()
        self.refresh()
        self.show()
        if self.takes_the_keyboard:
            self._had_the_keyboard = False
            self.raise_()
            self.activateWindow()
        if keyboard:
            if not self.takes_the_keyboard:
                self.activateWindow()
            for child in self.findChildren(QWidget):
                if (
                    child.isVisibleTo(self)
                    and child.focusPolicy() == Qt.FocusPolicy.StrongFocus
                ):
                    child.setFocus(Qt.FocusReason.ShortcutFocusReason)
                    break
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        if self.keys is not None:
            self.keys("escape")
            self.keys("mouse")
            self._poll.start()

    def follow_anchor(self, anchor: QRect) -> None:
        if self._anchor != anchor:
            self._anchor = anchor
            self._put()

    def _fit(self) -> None:
        layout = self.layout()
        assert layout is not None
        for each in self.findChildren(QWidget):
            each.updateGeometry()
            if isinstance(each, (QAbstractButton, QAbstractItemView, QAbstractSlider)):
                each.setFocusPolicy(
                    Qt.FocusPolicy.StrongFocus
                    if self.keyboard
                    else Qt.FocusPolicy.NoFocus
                )
        for laid in self.findChildren(QLayout):
            laid.invalidate()
        layout.activate()
        width = max(style.px(self.width_at_100), layout.minimumSize().width())
        self.setFixedWidth(width)
        height = self.heightForWidth(width)
        self.resize(width, height if height > 0 else self.sizeHint().height())
        self._put()

    def _put(self) -> None:
        if self._anchor.isNull():
            return
        area = self.owner.area_at(self._anchor)
        size = (self.width(), self.height())
        clear_of = None
        if self.takes_the_keyboard:
            window = self.owner.window()
            clear_of = QRect(window.mapToGlobal(QPoint(0, 0)), window.size())
        self.move(beside(self._anchor, size, area, self.from_left, clear_of))

    def hideEvent(self, event: object) -> None:
        self._poll.stop()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)

    def _outside(self, pos: QPoint) -> bool:
        return not self.frameGeometry().contains(pos) and not self._anchor.contains(pos)

    def _look_at_keys(self) -> None:
        keys = self.keys
        if keys is None or not self.isVisible():
            return
        if keys("escape") or (keys("mouse") and self._outside(QCursor.pos())):
            self.close()

    def event(self, event: QEvent) -> bool:
        kind = event.type()
        if self.takes_the_keyboard and kind == QEvent.Type.WindowActivate:
            self._had_the_keyboard = True
        elif (
            self.takes_the_keyboard
            and kind == QEvent.Type.WindowDeactivate
            and self._had_the_keyboard
            and self.isVisible()
        ):
            self._had_the_keyboard = False
            if self._remapping:
                self._remapping = False
            else:
                self.close()
        return super().event(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind == QEvent.Type.KeyPress:
            key = getattr(event, "key", lambda: None)()
            if key == Qt.Key.Key_Escape:
                self.close()
                return (
                    self.keyboard
                    and isinstance(watched, QWidget)
                    and (watched is self or self.isAncestorOf(watched))
                )
            if (
                self.keyboard
                and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and isinstance(watched, (QAbstractButton, QListWidget))
                and self.isAncestorOf(watched)
            ):
                if isinstance(watched, QAbstractButton):
                    watched.click()
                elif (item := watched.currentItem()) is not None:
                    watched.itemActivated.emit(item)
                return True
        elif kind == QEvent.Type.MouseButtonPress and isinstance(watched, QWidget):
            inside = watched is self or self.isAncestorOf(watched)
            position = getattr(event, "globalPosition", None)
            at = position().toPoint() if position is not None else QCursor.pos()
            if not inside and self._outside(at):
                self.close()
        return False

    def paintEvent(self, event: QPaintEvent) -> None:
        palette = self._palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(palette.line))
        painter.setBrush(QColor(palette.surface))
        painter.drawRoundedRect(
            QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 10, 10
        )
        painter.end()
