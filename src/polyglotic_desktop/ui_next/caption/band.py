"""Actions, widgets and layout of the caption control strip."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, QPointF, QRect, QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QMenu,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.os_words import hotkeys_here
from polyglotic_desktop.ui_next import audio_clips
from polyglotic_desktop.ui_next.caption import presentation
from polyglotic_desktop.ui_next.caption.canvas import (
    BAR_CONTRAST,
    GLYPH_PX,
    band_bottom_y,
    band_height,
)
from polyglotic_desktop.ui_next.caption.view_menu import menu_style
from polyglotic_desktop.ui_next.caption.widgets import (
    DESTINATIONS,
    STRIP_BUTTONS,
    STRIP_GAP_PX,
    MicButton,
    SourceTag,
    _CaptionAction,
    band_style,
    fit_glyph,
    laid_width,
)
from polyglotic_desktop.ui_next.caption.wording import (
    StripLabels,
    dropdown_label,
    language_chip_label,
    lock_tip,
    mic_button_tip,
)
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.above_all import CAPTION_TASKBAR
from polyglotic_desktop.ui_next.kit.glyphs import Glyph, icon
from polyglotic_desktop.ui_next.kit.languages import in_sentence
from polyglotic_desktop.ui_next.kit.line_actions import (
    key_tooltip,
    more_actions_text,
)
from polyglotic_desktop.ui_next.strip_tips import StripTips
from polyglotic_desktop.ui_next.usage import LOW_COLOUR, UsageRing
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.contrast import readable_on

if TYPE_CHECKING:
    from PySide6.QtGui import QAction, QMouseEvent

    from polyglotic_desktop.ui_next.caption_window import CaptionWindow


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


FEW_ROWS = 3
"""At this many text rows or fewer, A+ says how to get more."""

_KEEP_ORDER = (
    "record",
    "transcript",
    "saved_sentences",
    "mic",
    "lock",
    "view",
    *(("minimise",) if CAPTION_TASKBAR else ()),
    "report",
)
"""Secondary strip controls, highest keep priority first; excess folds into More."""

_OVERFLOW_MENU_ORDER = (
    "transcript",
    "saved_sentences",
    "mic",
    "view",
    "record",
    "lock",
    "report",
    "minimise",
)
"""Display order inside the overflow menu when controls are folded."""


class Band:
    def __init__(self, window: CaptionWindow) -> None:
        self.window = window
        assert isinstance(window, QWidget)
        self.parent = window
        self.controls: dict[str, _CaptionAction] = {}
        self._record_folded = False
        self._folded: list[str] = []
        self._overflow_menu: QMenu | None = None

    def timers(self, enter_ms: int, leave_ms: int) -> tuple[QTimer, QTimer]:
        self._band_in = QTimer(self.parent, singleShot=True, interval=enter_ms)
        self._band_in.timeout.connect(lambda: self.show(True))
        self._band_out = QTimer(self.parent, singleShot=True, interval=leave_ms)
        self._band_out.timeout.connect(self.window._band_left)
        return self._band_in, self._band_out

    def build(self, *, recording_available: bool) -> None:
        self._build_controls()
        self._build_band(recording_available=recording_available)

    def _action(
        self,
        name: str,
        text: str,
        tip: str = "",
        slot: Callable[[], object] | None = None,
        glyph: Glyph | None = None,
        checkable: bool = False,
    ) -> QAction:
        action = _CaptionAction(text, self.parent, glyph)
        action.setObjectName(f"caption_window.{name}")
        action.setToolTip(tip or text)
        action.setCheckable(checkable)
        if slot is not None:
            action.triggered.connect(slot)
        self.controls[name] = action
        return action

    def _flag(
        self, name: str, text: str, tip: str, emit: Callable[[bool], object]
    ) -> None:
        self._action(name, text, tip, checkable=True).triggered.connect(
            lambda on: emit(bool(on))
        )

    def _prep_strip_button(self, button: QToolButton, name: str) -> QToolButton:
        button.setObjectName(name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setMouseTracking(True)
        button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        return button

    def button(self, name: str) -> QToolButton:
        button = self.controls[name].button
        assert button is not None
        return button

    @property
    def buttons(self) -> dict[str, QToolButton]:
        """Strip buttons in display order."""
        return dict(self.strip_buttons())

    def strip_buttons(self) -> Iterator[tuple[str, QToolButton]]:
        return (
            (name, btn)
            for name in STRIP_BUTTONS
            if (btn := self.controls[name].button) is not None
        )

    def _build_controls(self) -> None:
        """Every control of the window, once each, as a named action
        (`controls`): the hover strip draws those named in STRIP, the
        settings popover the rest (`settings_popover.ROWS`)."""
        self._action(
            "links",
            _tr("Word links"),
            _tr("Word links"),
            glyph=Glyph.LINKS,
            checkable=True,
        ).triggered.connect(
            lambda on: self.window.links_wanted.emit(bool(on), self.window.readings())
        )
        self._action(
            "smaller",
            "A-",
            hotkeys_here(_tr("Smaller captions (Ctrl+wheel)")),
            lambda: self.window.step_text(-1),
        )
        self._action(
            "bigger",
            "A+",
            hotkeys_here(_tr("Bigger captions (Ctrl+wheel)")),
            lambda: self.window.step_text(1),
        )
        self._action(
            "translation_smaller",
            "A-",
            _tr("Smaller translation"),
            lambda: presentation.step_translation(self.window, -1),
        )
        self._action(
            "translation_bigger",
            "A+",
            _tr("Bigger translation"),
            lambda: presentation.step_translation(self.window, 1),
        )
        self._action(
            "translation_same",
            _tr("Match"),
            _tr("Set the translation size equal to the caption size"),
            self.window.match_translation_size,
        )
        presentation.sync_size_controls(self.window, self.controls)
        self._action(
            "lock",
            _tr("Lock all caption windows"),
            lock_tip(self.window.unlock_keys),
            self.window.lock_wanted.emit,
            glyph=Glyph.LOCK,
        )
        self._action(
            "settings",
            _tr("Settings"),
            _tr("Settings"),
            self.window.toggle_settings,
            glyph=Glyph.SETTINGS,
        )
        self._action(
            "minimise",
            _tr("Minimise"),
            slot=self.window.showMinimized,
            glyph=Glyph.MINIMISE,
        )
        self._action("stop", "", slot=self.window.stop_wanted.emit, glyph=Glyph.CLOSE)
        self._action(
            "report",
            _tr("Report a problem"),
            _tr("Report a problem"),
            self.window.report_wanted.emit,
            glyph=Glyph.REPORT,
        )
        self._flag(
            "start_like_this",
            _tr("Start new windows with these languages"),
            _tr(
                "New caption windows take this one's languages - what they "
                "speak too, not Detect"
            ),
            self.window.start_like_this_wanted.emit,
        )
        self._flag(
            "ask_set_up",
            _tr("Ask when a window opens"),
            _tr(
                "Each new caption window asks what its app speaks and what to "
                "translate into, until you choose Use as my default"
            ),
            self.window.ask_set_up_wanted.emit,
        )
        self._flag(
            "lyrics",
            _tr("Lyrics"),
            _tr(
                "Captions singing in music players whose spoken language is "
                "Detect. Their sound is sent even without speech, a few seconds at "
                "a time. Off: only speech is sent"
            ),
            self.window.lyrics_wanted.emit,
        )
        self._flag(
            "show_mic",
            _tr("Show my speech here"),
            _tr("Your mic is sent for your captions only while this is on"),
            self.window.set_show_mic,
        )
        self._flag(
            "on_top",
            _tr("Keep above other windows"),
            _tr("Off lets caption windows sit behind other apps like regular windows."),
            self.window.on_top_wanted.emit,
        )
        self._action(
            "all_settings",
            _tr("All caption settings…"),
            _tr(
                "Colours, font, word links and the rest - for every window, in Settings"
            ),
            self.window.all_settings_wanted.emit,
        )
        self._action(
            "copy_all",
            _tr("Copy all captions"),
            _tr("Every caption this window holds, with its time and translation"),
            self.window.copy_all,
        )
        self._action(
            "transcript",
            _tr("Side panel"),
            key_tooltip(
                _tr("Side panel"),
                self.window.local_keys.window_key_label(WindowAction.SIDE_PANEL),
            ),
            checkable=True,
            glyph=Glyph.SIDE_PANEL,
        ).triggered.connect(lambda _on=False: self.window._on_transcript_triggered())
        self._action(
            "saved_sentences",
            _tr("Open in Polyglotic"),
            key_tooltip(
                _tr("Open in Polyglotic"),
                self.window.local_keys.window_key_label(WindowAction.OPEN),
            ),
            self.window.saved_sentences_wanted.emit,
            glyph=Glyph.SHOW_IN_TRANSCRIPT,
        )
        self._action(
            "join",
            _tr("Join windows"),
            _tr("Every caption window side by side in one window"),
            self.window.join_wanted.emit,
        )

    def _build_band(self, *, recording_available: bool) -> None:
        band = self.widget = QWidget(self.parent)
        band.setObjectName("caption_window.band")
        band.setMouseTracking(True)  # the band's gaps pass the mouse to the window
        band.setStyleSheet(band_style(self.window.bar))
        row = QHBoxLayout(band)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(STRIP_GAP_PX)
        self.tag = SourceTag(band)
        self.tag.ink = self.window.bar
        self.tag.setMouseTracking(True)
        # the label takes what it needs, and is what shortens when it's narrow
        self.tag.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        row.addWidget(self.tag)
        chip = self.chip = self._prep_strip_button(
            QToolButton(band), "caption_window.band.languages"
        )
        chip.setProperty("chip", True)
        chip.clicked.connect(self.window.toggle_languages)
        row.addWidget(chip)
        self.record_button = audio_clips.RecordButton(band)
        self.record_button.label_changed.connect(self.window._fit_band)
        self.record_button.toggled.connect(lambda _: self.window.canvas.update())
        self.record_button.toggled.connect(self.window._wake)
        row.addWidget(self.record_button)
        self.record_button.setVisible(recording_available)
        row.addStretch(1)
        self.strip_labels = StripLabels.FULL
        # A hidden button measures the same style as the chip it sizes,
        # without changing any visible button's contents or focus.
        self._chip_probe = QToolButton(band)
        self._chip_probe.setProperty("chip", True)
        self._chip_probe.hide()
        self._chip_widths: dict[str, int] = {}
        self.mic_button = MicButton(band)
        self.mic_button.clicked.connect(lambda on: self.window.set_show_mic(bool(on)))
        row.addWidget(self.mic_button)
        self.usage_ring = UsageRing(band)
        row.addWidget(self.usage_ring)
        overflow = self.overflow_button = self._prep_strip_button(
            QToolButton(band), "caption_window.band.more"
        )
        overflow.setAccessibleName(more_actions_text())
        overflow.setToolTip(more_actions_text())
        overflow.clicked.connect(self._open_overflow)
        overflow.hide()
        for name in STRIP_BUTTONS:
            if name == "links":
                row.addWidget(self.window.local_view.button)
                continue
            if name == "settings":
                row.addWidget(overflow)
            action = self.controls[name]
            button = self._prep_strip_button(
                QToolButton(band), f"caption_window.band.{name}"
            )
            button.setDefaultAction(action)
            action.button = button
            row.addWidget(button)
        # the window is never active, so Qt never shows their tooltips
        self.tips = StripTips(self.parent)
        self.tips.watch(self.tag)
        self.tips.watch(self.window.local_view.button)
        self.tips.watch(overflow)
        for _, button in self.strip_buttons():
            self.tips.watch(button)
        self.tips.watch(self.chip)
        self.tips.watch(self.mic_button)
        self.tips.watch(self.usage_ring)
        self.tips.watch(self.record_button)

    def draw_glyphs(self) -> None:
        """Size strip icons for the active text scale and panel palette."""
        side, ink = style.px(GLYPH_PX), self.window.bar
        view_button = self.window.local_view.button
        view_button.ink = (ink.text, ink.text, ink.disabled)
        self.window.local_view.restyle()
        view_button.update()
        for action in self.controls.values():
            if (glyph := action.glyph) is not None:
                action.setIcon(icon(glyph, ink.text, side, disabled=ink.disabled))
                if action.button is not None:
                    fit_glyph(action.button, side)
        self.overflow_button.setIcon(
            icon(Glyph.MORE, ink.text, side, disabled=ink.disabled)
        )
        fit_glyph(self.overflow_button, side)
        if self._overflow_menu is not None:
            self._overflow_menu.setStyleSheet(menu_style(self.window.look.background))
        self.window._interactions.count_side_panel()
        self.chip.setIcon(icon(Glyph.LANGUAGES, ink.text, side, disabled=ink.disabled))
        self.chip.setIconSize(QSize(side, side))
        probe = self._chip_probe
        probe.setIcon(self.chip.icon())
        probe.setIconSize(self.chip.iconSize())
        probe.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        probe.ensurePolished()
        self.window._icon_chip_width = probe.sizeHint().width()
        self._chip_widths.clear()
        self.mic_button.set_ink(ink, side)
        self.usage_ring.set_ink(
            ink.text,
            ink.disabled,
            readable_on(LOW_COLOUR, self.window.look.background, BAR_CONTRAST),
            side,
        )
        if hasattr(self.window, "line_save_button"):
            self.window._interactions.draw_line_action_glyphs()

    def sync_controls(self) -> None:
        """The controls show the window's choices."""
        on = self.window.choices.show_mic
        self.controls["show_mic"].setChecked(on)
        self.controls["on_top"].setChecked(self.window.look.on_top)
        self.mic_button.setChecked(on)
        tip = mic_button_tip(on)
        self.mic_button.setToolTip(tip)
        self.mic_button.setAccessibleName(_tr("Show my speech here"))
        self.mic_button.setAccessibleDescription(tip)
        if not on:
            self.mic_button.show_level(None)
        self.window._popovers.show_links()
        stop = _tr("Stop captioning {app}").format(app=self.window.label.name)
        self.controls["stop"].setText(style.button_text(stop))
        self.controls["stop"].setToolTip(stop)
        self.record_button.set_source(self.window.label.name)
        # A screen reader says the action's words for each of the strip's
        # buttons, including the icons.
        for name, button in self.strip_buttons():
            button.setAccessibleName(self.controls[name].text())
        self.window._interactions.sync_side_panel_button(
            self.window._panel_button_label()
        )
        self.fit()
        self.window._popovers.refresh()

    def _strip_visibility(self) -> dict[str, bool]:
        """Destinations appear in separate windows or a joined first column."""
        host = self.window.host
        separate = host is None
        destinations = (
            host is None or not host.columns or host.columns[0] is self.window
        )
        return {
            # A column uses the joined window's lock at the right of the last.
            "lock": separate,
            **dict.fromkeys(DESTINATIONS, destinations),
            **({"minimise": separate} if CAPTION_TASKBAR else {}),
            "report": self.window.reporting,
        }

    def _secondary_widget(self, name: str) -> QWidget:
        if name == "view":
            return self.window.local_view.button
        if name == "mic":
            return self.mic_button
        if name == "record":
            return self.record_button
        return self.button(name)

    def _secondary_applicable(
        self, name: str, base_visible: dict[str, bool] | None = None
    ) -> bool:
        if name == "view":
            return True
        if name == "mic":
            return self.window.mic_offered()
        if name == "record":
            return self._record_folded or not self.record_button.isHidden()
        visible = self._strip_visibility() if base_visible is None else base_visible
        return visible.get(name, True)

    def _essential_width(self, *, include_overflow: bool) -> int:
        buttons: list[QWidget] = [self.button("settings"), self.button("stop")]
        if include_overflow:
            buttons.append(self.overflow_button)
        if not self.usage_ring.isHidden():
            buttons.append(self.usage_ring)
        return STRIP_GAP_PX + sum(laid_width(b) + STRIP_GAP_PX for b in buttons)

    def fit(self) -> None:
        action = self.controls["saved_sentences"]
        if (self.window.host or self.window).in_study:
            from polyglotic_desktop.ui_next.study_page import study_text

            destination = study_text("Pop out captions")
        else:
            destination = _tr("Open in Polyglotic")
        if action.text() != destination:
            action.setText(destination)
            self.button("saved_sentences").setAccessibleName(destination)
            self.window.sync_line_shortcuts()
        base_visible = self._strip_visibility()
        for name in ("settings", "stop"):
            self.button(name).setVisible(True)
        insets = self.window._panel_insets()
        left_pad = placement.CORNER_ZONE + insets.left
        right_pad = placement.CORNER_ZONE + insets.right
        room = self.window._host_controls_width()
        width = max(0, self.window.canvas.width() - left_pad - right_pad - room)
        target = self.window.choices.target
        languages = language_chip_label(self.window.choices.spoken_language, target)
        name = in_sentence(_tr("Languages: {languages}"), languages=languages)
        label = languages + " "
        chip_width = self._chip_width(label)
        full_buttons = self.buttons_width()
        secondary = [
            key for key in _KEEP_ORDER if self._secondary_applicable(key, base_visible)
        ]
        all_fit = width >= self.tag.dot_width + full_buttons
        kept: set[str] = set()
        folded: list[str] = []
        if all_fit:
            kept.update(secondary)
        else:
            used = self.tag.dot_width + self._essential_width(include_overflow=True)
            for key in secondary:
                need = laid_width(self._secondary_widget(key)) + STRIP_GAP_PX
                if used + need <= width:
                    kept.add(key)
                    used += need
                else:
                    folded.append(key)
        self._folded = folded
        for key in _KEEP_ORDER:
            widget = self._secondary_widget(key)
            show = key in kept
            if key == "record":
                if not show and not widget.isHidden():
                    self._record_folded = True
                    widget.setVisible(False)
                elif show and self._record_folded:
                    self._record_folded = False
                    widget.setVisible(True)
            elif widget.isHidden() == show:
                widget.setVisible(show)
        if "view" not in kept:
            self.window.local_view.dismiss()
        show_overflow = bool(folded)
        if self.overflow_button.isHidden() == show_overflow:
            self.overflow_button.setVisible(show_overflow)
        if not show_overflow:
            self.dismiss_overflow()
        chip_room = width - full_buttons
        self.tag.show_label(self.window.label)
        tag_room = self.tag.short_width()
        tag_whole = self.tag.whole_width()
        self.strip_labels = StripLabels.FULL
        if chip_room - chip_width < tag_whole:
            # Shorten the language before truncating the source name.
            #: Caption bar at a narrow width: only the translation language's code.
            short_language = (
                _tr("→ {code}").format(code=target.upper())
                if target
                else _tr("Original only")
            )
            label = short_language + " "
            chip_width = self._chip_width(label)
            self.strip_labels = StripLabels.SHORT
            if chip_room - chip_width < tag_room:
                self.strip_labels = StripLabels.ICONS
                chip_width = self.window._icon_chip_width
        icons = self.strip_labels is StripLabels.ICONS
        self.tag.show_dot(icons)
        self.tag.setMinimumWidth(self.tag.dot_width if icons else tag_room)
        chip = self.chip
        popover = self.window._popovers.languages
        visible = not icons or chip_room - self.tag.dot_width >= chip_width
        if chip.accessibleName() != name:
            chip.setAccessibleName(name)
            chip.setToolTip(name)
        chip.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly
            if icons
            else Qt.ToolButtonStyle.ToolButtonTextOnly
        )
        chip.setText(
            ""
            if icons
            else dropdown_label(label, popover is not None and popover.isVisible())
        )
        chip.setFixedWidth(chip_width)
        overflow_changed = chip.isHidden() == visible
        chip.setVisible(visible)
        # inside the corner zones and panel shadow insets, so every edge still resizes
        self.widget.setGeometry(
            self.window.canvas.x() + left_pad,
            self.window.canvas.y() + insets.top + placement.EDGE_ZONE - 1,
            width,
            band_height() - placement.EDGE_ZONE,
        )
        layout = self.widget.layout()
        assert layout is not None
        layout.activate()
        if popover is not None and popover.isVisible():
            popover.follow_anchor(self.chip_anchor(chip))
        for popover in (
            self.window._popovers.popover,
            self.window._popovers.bar_controls,
        ):
            if popover is not None and popover.isVisible():
                popover.follow_anchor(self.settings_anchor())
                if overflow_changed:
                    popover.refresh()
        if self.window.band_shown:
            self.window._layout.place_overlays()

    def buttons_width(self) -> int:
        """Room for all applicable strip buttons and gaps (excluding overflow)."""
        base_visible = self._strip_visibility()
        secondary = [
            self._secondary_widget(name)
            for name in _KEEP_ORDER
            if self._secondary_applicable(name, base_visible)
        ]
        return self._essential_width(include_overflow=False) + sum(
            laid_width(widget) + STRIP_GAP_PX for widget in secondary
        )

    @property
    def overflow_opened(self) -> bool:
        return self._overflow_menu is not None and self._overflow_menu.isVisible()

    def dismiss_overflow(self) -> None:
        if self._overflow_menu is not None:
            self._overflow_menu.close()

    def _open_view_from_overflow(self) -> None:
        self.window.local_view._open()
        popup = self.window.local_view._menu
        if popup is not None and popup.isVisible():
            popup.open_under(self.overflow_button)

    def _populate_overflow_menu(self, menu: QMenu) -> None:
        menu.clear()
        folded = set(self._folded)
        for name in _OVERFLOW_MENU_ORDER:
            if name not in folded:
                continue
            if name == "view":
                item = menu.addAction(
                    self.window.local_view.button.accessibleName().replace("&", "&&")
                )
                item.setObjectName("caption_window.band.more.view")
                item.triggered.connect(self._open_view_from_overflow)
                continue
            if name in ("mic", "record"):
                is_mic = name == "mic"
                btn: QToolButton = self.mic_button if is_mic else self.record_button
                label = (
                    self.controls["show_mic"].text()
                    if is_mic
                    else btn.toolTip() or btn.text()
                )
                item = menu.addAction(label.replace("&", "&&"))
                item.setCheckable(True)
                item.setChecked(btn.isChecked())
                item.setEnabled(btn.isEnabled())
                item.triggered.connect(lambda _on=False, b=btn: b.click())
            else:
                src = self.controls[name]
                item = menu.addAction(src.icon(), src.text().replace("&", "&&"))
                item.setCheckable(src.isCheckable())
                item.setChecked(src.isChecked())
                item.setEnabled(src.isEnabled())
                item.triggered.connect(lambda _on=False, a=src: a.trigger())
            item.setObjectName(f"caption_window.band.more.{name}")

    def _open_overflow(self) -> None:
        if not self._folded:
            return
        if self._overflow_menu is None:
            self._overflow_menu = QMenu(self.overflow_button)
            self._overflow_menu.setObjectName("caption_window.band.more_menu")
        self._overflow_menu.setStyleSheet(menu_style(self.window.look.background))
        self._overflow_menu.setLayoutDirection(self.overflow_button.layoutDirection())
        self._populate_overflow_menu(self._overflow_menu)
        rect = self.overflow_button.rect()
        at = (
            rect.bottomRight()
            if self.overflow_button.isRightToLeft()
            else rect.bottomLeft()
        )
        self._overflow_menu.popup(self.overflow_button.mapToGlobal(at))

    def _chip_width(self, label: str) -> int:
        if label not in self._chip_widths:
            probe = self._chip_probe
            probe.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            widths = []
            for opened in (False, True):
                probe.setText(dropdown_label(label, opened))
                widths.append(probe.sizeHint().width())
            self._chip_widths[label] = max(widths)
        return self._chip_widths[label]

    def settings_anchor(self) -> QRect:
        return self.chip_anchor(self.button("settings"))

    def chip_anchor(self, chip: QToolButton) -> QRect:
        if chip.isHidden():
            chip = self.button("settings")
        return QRect(chip.mapToGlobal(QPoint()), chip.size())

    def on_label(self, event: QMouseEvent) -> bool:
        """A click on the strip's label (the app's name)."""
        if not self.window.band_shown:
            return False
        at = self.tag.mapFrom(self.parent, event.position().toPoint())
        return self.tag.rect().contains(at)

    def band_bottom(self) -> int:
        """Where its captions start under the hover band (the set-up's top)."""
        return band_bottom_y(self.window.look.background)

    def show(self, shown: bool) -> None:
        shown = shown and not self.window.locked
        if shown == self.window.band_shown:
            return
        self.window.band_shown = shown
        if shown:
            self.fit()  # the theme as it is now
        self.widget.setVisible(shown)
        if self.window.kept_notice.isVisible() or (
            self.window.host is not None and self.window.host.kept_notice.isVisible()
        ):
            self.widget.hide()
        if shown:
            self.widget.raise_()
            self.tip_text_size()
        else:
            self.dismiss_overflow()
            self.window._popovers.close_settings()
        self.window._layout.place_overlays()
        if self.widget.isVisible() and not self.window._pressed():
            point = QPointF(self.parent.mapFromGlobal(self.window.pointer()))
            if self.window._over_band(point):
                self.window._hover(point)
        self.window.canvas.update()
        self.window._wake()

    def leave(self) -> None:
        if self.window._popovers.settings_open or self.overflow_opened:
            self._band_out.start()
            return
        if (
            not self.window.locked
            and self.parent.isVisible()
            and self.window.caption_rect().contains(
                self.parent.mapFromGlobal(self.window.pointer())
            )
        ):
            self.window.hovered = True
            if not self.window._still_over.isActive():
                self.window._still_over.start()
            return
        if self.chip.isVisible():
            self.fit()  # its arrow down again
        self.window.hovered = False
        self.show(False)

    def tip_text_size(self) -> None:
        few = self.window.canvas.rows_that_fit() <= FEW_ROWS
        self.controls["bigger"].setToolTip(
            _tr("Drag the top edge for more lines")
            if few
            else hotkeys_here(_tr("Bigger captions (Ctrl+wheel)"))
        )

    def _chrome_width(self) -> int:
        insets = self.window._panel_insets()
        return (
            self.tag.dot_width + 2 * placement.CORNER_ZONE + insets.left + insets.right
        )

    def full_strip_least(self) -> int:
        """Room for the dot, language icon, all applicable strip buttons, and corners."""
        return (
            self._chrome_width() + self.buttons_width() + self.window._icon_chip_width
        )

    def strip_least(self) -> int:
        """Room for the dot, essential controls, overflow button, and corners."""
        return self._chrome_width() + self._essential_width(include_overflow=True)
