"""Actions, widgets and layout of the caption control strip."""

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QPoint, QPointF, QRect, QSize, Qt, QTimer, SignalInstance
from PySide6.QtGui import QAction, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.ui_next import audio_clips, style
from polyglotic_desktop.ui_next.above_all import CAPTION_TASKBAR
from polyglotic_desktop.ui_next.caption.canvas import (
    BAR_CONTRAST,
    GLYPH_PX,
    BarInk,
    Canvas,
    PanelInsets,
    band_bottom_y,
    band_height,
)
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
from polyglotic_desktop.ui_next.glyphs import Glyph, icon
from polyglotic_desktop.ui_next.languages import in_sentence
from polyglotic_desktop.ui_next.line_actions import LocalKeys, key_tooltip
from polyglotic_desktop.ui_next.os_words import hotkeys_here
from polyglotic_desktop.ui_next.strip_tips import KeptNoticeBar, StripTips
from polyglotic_desktop.ui_next.usage import LOW_COLOUR, UsageRing
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, WindowChoices
from polyglotic_desktop.ui_next.views.contrast import readable_on

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption.popovers import Popovers
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


class _Commands(Protocol):
    local_keys: LocalKeys
    unlock_keys: str

    def readings(self) -> tuple[str, ...]: ...
    def step_text(self, steps: int) -> None: ...
    def step_translation(self, steps: int) -> None: ...
    def match_translation_size(self) -> None: ...
    def _sync_translation_size(self) -> None: ...
    def toggle_settings(self, *, keyboard: bool = False) -> None: ...
    def showMinimized(self) -> None: ...
    def set_show_mic(self, on: bool) -> None: ...
    def copy_all(self) -> None: ...
    def _on_transcript_triggered(self) -> None: ...
    @property
    def links_wanted(self) -> SignalInstance: ...
    @property
    def lock_wanted(self) -> SignalInstance: ...
    @property
    def stop_wanted(self) -> SignalInstance: ...
    @property
    def report_wanted(self) -> SignalInstance: ...
    @property
    def start_like_this_wanted(self) -> SignalInstance: ...
    @property
    def ask_set_up_wanted(self) -> SignalInstance: ...
    @property
    def lyrics_wanted(self) -> SignalInstance: ...
    @property
    def all_settings_wanted(self) -> SignalInstance: ...
    @property
    def saved_sentences_wanted(self) -> SignalInstance: ...
    @property
    def join_wanted(self) -> SignalInstance: ...


class _Window(_Commands, Protocol):
    canvas: Canvas
    look: CaptionLook
    label: SourceLabel
    choices: WindowChoices
    host: "JoinedWindow | None"
    hovered: bool
    locked: bool
    band_shown: bool
    reporting: bool
    kept_notice: KeptNoticeBar
    pointer: Callable[[], QPoint]
    _icon_chip_width: int
    _popovers: "Popovers"

    @property
    def bar(self) -> BarInk: ...
    @property
    def in_study(self) -> bool: ...
    def toggle_languages(self, *, keyboard: bool = False) -> None: ...
    def _wake(self) -> None: ...
    def _count_side_panel(self) -> None: ...
    def _draw_line_action_glyphs(self) -> None: ...
    def _sync_side_panel_button(self) -> None: ...
    def sync_line_shortcuts(self) -> None: ...
    def _panel_insets(self) -> PanelInsets: ...
    def _host_controls_width(self) -> int: ...
    def mic_offered(self) -> bool: ...
    def _place_overlays(self) -> None: ...
    def _pressed(self) -> bool: ...
    def _over_band(self, pos: QPointF) -> bool: ...
    def _hover(self, pos: QPointF) -> None: ...
    def _band_left(self) -> None: ...
    def _fit_band(self) -> None: ...


FEW_ROWS = 3
"""At this many text rows or fewer, A+ says how to get more."""


class Band:
    def __init__(self, window: _Window) -> None:
        self.window = window
        assert isinstance(window, QWidget)
        self.parent = window
        self.controls: dict[str, _CaptionAction] = {}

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

    def button(self, name: str) -> QToolButton:
        button = self.controls[name].button
        assert button is not None
        return button

    @property
    def buttons(self) -> dict[str, QToolButton]:
        """Strip buttons in display order."""
        return dict(self.strip_buttons())

    def strip_buttons(self) -> Iterator[tuple[str, QToolButton]]:
        return ((name, self.button(name)) for name in STRIP_BUTTONS)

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
            lambda: self.window.step_translation(-1),
        )
        self._action(
            "translation_bigger",
            "A+",
            _tr("Bigger translation"),
            lambda: self.window.step_translation(1),
        )
        self._action(
            "translation_same",
            _tr("Match"),
            _tr("Set the translation size equal to the caption size"),
            self.window.match_translation_size,
        )
        self.window._sync_translation_size()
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
        self._action(
            "start_like_this",
            _tr("Start new windows with these languages"),
            _tr(
                "New caption windows take this one's languages - what they "
                "speak too, not Detect"
            ),
            checkable=True,
        ).triggered.connect(
            lambda on: self.window.start_like_this_wanted.emit(bool(on))
        )
        self._action(
            "ask_set_up",
            _tr("Ask when a window opens"),
            _tr(
                "Each new caption window asks what its app speaks and what to "
                "translate into, until you choose Use as my default"
            ),
            checkable=True,
        ).triggered.connect(lambda on: self.window.ask_set_up_wanted.emit(bool(on)))
        self._action(
            "lyrics",
            _tr("Lyrics"),
            _tr(
                "Captions singing in music players whose spoken language is "
                "Detect. Their sound is sent even without speech, a few seconds at "
                "a time. Off: only speech is sent"
            ),
            checkable=True,
        ).triggered.connect(lambda on: self.window.lyrics_wanted.emit(bool(on)))
        self._action(
            "show_mic",
            _tr("Show my speech here"),
            _tr("Your mic is sent for your captions only while this is on"),
            checkable=True,
        ).triggered.connect(lambda on: self.window.set_show_mic(bool(on)))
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
        chip = self.chip = QToolButton(band)
        chip.setObjectName("caption_window.band.languages")
        chip.setProperty("chip", True)
        chip.setCursor(Qt.CursorShape.PointingHandCursor)
        chip.setMouseTracking(True)
        chip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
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
        for name in STRIP_BUTTONS:
            action = self.controls[name]
            button = QToolButton(band)
            button.setObjectName(f"caption_window.band.{name}")
            button.setDefaultAction(action)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setMouseTracking(True)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            action.button = button
            row.addWidget(button)
        # the window is never active, so Qt never shows their tooltips
        self.tips = StripTips(self.parent)
        self.tips.watch(self.tag)
        for _, button in self.strip_buttons():
            self.tips.watch(button)
        self.tips.watch(self.chip)
        self.tips.watch(self.mic_button)
        self.tips.watch(self.usage_ring)
        self.tips.watch(self.record_button)

    def draw_glyphs(self) -> None:
        """The strip's icon buttons' icons, at the text size now and in its
        panel's colours, each as wide as its glyph was (`glyphs.text_width`)."""
        side = style.px(GLYPH_PX)
        ink = self.window.bar
        for action in self.controls.values():
            if (glyph := action.glyph) is not None:
                action.setIcon(icon(glyph, ink.text, side, disabled=ink.disabled))
                if action.button is not None:
                    fit_glyph(action.button, side)
        self.window._count_side_panel()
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
            self.window._draw_line_action_glyphs()

    def sync_controls(self) -> None:
        """The controls show the window's choices."""
        on = self.window.choices.show_mic
        self.controls["show_mic"].setChecked(on)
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
        self.window._sync_side_panel_button()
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
        for name, visible in self._strip_visibility().items():
            self.button(name).setVisible(visible)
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
        self.mic_button.setVisible(self.window.mic_offered())
        chip_room = width - self.buttons_width()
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
            self.window._place_overlays()

    def buttons_width(self) -> int:
        """Room for the fixed buttons and chip gaps. A joined window measures
        each column before it fits, using destinations for its current host."""
        visible = self._strip_visibility()
        return STRIP_GAP_PX + sum(
            laid_width(button) + STRIP_GAP_PX
            for name, button in (
                *self.strip_buttons(),
                ("mic", self.mic_button),
                ("usage", self.usage_ring),
                ("record", self.record_button),
            )
            if visible.get(name, not button.isHidden())
        )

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
            self.window._popovers.close_settings()
        self.window._place_overlays()
        if self.widget.isVisible() and not self.window._pressed():
            point = QPointF(self.parent.mapFromGlobal(self.window.pointer()))
            if self.window._over_band(point):
                self.window._hover(point)
        self.window.canvas.update()
        self.window._wake()

    def leave(self) -> None:
        if self.window._popovers.settings_open:
            self._band_out.start()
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

    def strip_least(self) -> int:
        """Room for the dot, all chip icons and fixed buttons, and the corners."""
        insets = self.window._panel_insets()
        return (
            self.tag.dot_width
            + self.buttons_width()
            + self.window._icon_chip_width
            + 2 * placement.CORNER_ZONE
            + insets.left
            + insets.right
        )
