"""Host caption windows as resizable columns.

Reparent the existing windows so joining and separating preserve each
source's captions, scroll position and choices. The host owns placement,
dividers and shared controls. Show it without activation so the foreground
app keeps the keyboard until the learner interacts with a column.

Never log caption text.
"""

import logging
import math
from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QCursor,
    QEnterEvent,
    QKeyEvent,
    QMouseEvent,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.caption_window import (
    BAND_IN_MS,
    BAND_OUT_MS,
    GLYPH_PX,
    MIN_PANEL,
    NOTICE_GAP,
    STILL_OVER_MS,
    BarInk,
    CaptionWindow,
    _Drag,
    band_bottom_y,
    band_height,
    band_style,
    bar_ink,
    fit_glyph,
    fit_notice,
    least_size,
    lock_tip,
    notice_style,
    panel_insets,
    restore_minimised,
    say_resized,
    work_areas,
)
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.above_all import (
    CAPTION_TASKBAR,
    CaptionTopLevel,
    set_click_through,
)
from polyglotic_desktop.ui_next.kit.glyphs import Glyph, icon
from polyglotic_desktop.ui_next.kit.resize_handle import (
    CURSORS,
    GRIP,
    PanelResizeCursor,
)
from polyglotic_desktop.ui_next.settings_popover import (
    WINDOW_ROWS,
    KeyState,
    SettingsPopover,
)
from polyglotic_desktop.ui_next.strip_tips import (
    KeptNoticeBar,
    NoticeLabel,
    StripTips,
)
from polyglotic_desktop.ui_next.system_move import SystemMoveMixin
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, JoinedChoices
from polyglotic_desktop.ui_next.views.placement import Edge, Preset, Rect, Size

CONTROLS = ("lock", "settings", "minimise") if CAPTION_TASKBAR else ("lock", "settings")
"""The window's controls at the right of the band, left to right."""
GLYPHS = {"lock": Glyph.LOCK, "settings": Glyph.MORE, "minimise": Glyph.MINIMISE}
"""Use More to distinguish window settings from the last
column's settings."""
GAP = 10
"""Pixels between the last column's strip and the window's controls."""

log = logging.getLogger(__name__)


def _tr(text: str) -> str:
    return QApplication.translate("JoinedWindow", text)


class JoinedWindow(SystemMoveMixin, CaptionTopLevel):
    """The caption windows as one: a column each (`columns`), in order."""

    changed = Signal()
    """Its place changed: saved."""
    separate_wanted = Signal()
    lock_wanted = Signal()
    all_settings_wanted = Signal()
    panel_wanted = Signal(str)
    opacity_wanted = Signal(float)
    on_top_wanted = Signal(bool)

    def __init__(
        self,
        choices: JoinedChoices,
        areas: Callable[[], list[Rect]] = work_areas,
        keys: KeyState | None = None,
    ) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        # macOS hides tool windows whenever the app is inactive.
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.setObjectName("joined_window")
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setFont(style.ui_font())
        self.setWindowTitle(_tr("Captions"))
        self.setMouseTracking(True)
        self.choices, self.keys, self._areas = choices, keys, areas
        self.columns: list[CaptionWindow] = []
        self.locked = self.band_shown = False
        self.popover: SettingsPopover | None = None
        self.resize_hint: PanelResizeCursor | None = None
        self._drag: _Drag | None = None
        # (divider index, press screen x, column shares)
        self._divider: tuple[int, float, tuple[float, ...]] | None = None
        self._build_controls()
        self._build_bar()
        self.notice = NoticeLabel(self)
        self.notice.setObjectName("joined_window.notice")
        self.notice.setStyleSheet(notice_style())
        self.notice.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.notice.hide()
        self.kept_notice = KeptNoticeBar(
            self,
            "joined_window",
            "",
            "",
            "",
            notice_style(),
            self._restore_after_kept_notice,
        )
        self.kept_change, self.kept_ok = self.kept_notice.change, self.kept_notice.ok
        self._styled_for: tuple[BarInk, float] | None = (
            self._ink(),
            style.text_scale(),
        )
        self._band_in = QTimer(self, singleShot=True, interval=BAND_IN_MS)
        self._band_in.timeout.connect(lambda: self.show_bands(True))
        self._band_out = QTimer(self, singleShot=True, interval=BAND_OUT_MS)
        self._band_out.timeout.connect(self._band_left)
        self._still_over = QTimer(self, interval=STILL_OVER_MS)
        self._still_over.timeout.connect(self._check_still_over)
        self.pointer: Callable[[], QPoint] = QCursor.pos

    @property
    def dragging(self) -> bool:
        return self._drag is not None or self._divider is not None

    def _shares(self) -> tuple[float, ...]:
        """Use the dragged widths, or keep columns as equal as their strips allow."""
        shares = self.choices.shares
        count = len(self.columns)
        if len(shares) == count:
            return shares
        if count < 2:
            return ()
        width = self.caption_rect().width()
        minimums = [
            max(placement.MIN_COLUMN, self._column_least(c)) for c in self.columns
        ]
        if max(minimums) * count <= width or sum(minimums) > width:
            return ()
        # The screen can fit all the strips, but equal columns would hide
        # a chip. Reserve space for the widest strips, then split the rest.
        remaining = width
        widths = minimums.copy()
        widest_first = sorted(range(count), key=minimums.__getitem__, reverse=True)
        for reserved, index in enumerate(widest_first):
            widths[index] = max(minimums[index], remaining // (count - reserved))
            remaining -= widths[index]
        return tuple(pixels / width for pixels in widths)

    # -- its columns ----------------------------------------------------------------------

    def set_columns(self, windows: list[CaptionWindow]) -> None:
        """Host `windows` as columns; detach removed ones (not shown)."""
        with spans.span("joined_window.columns"):
            leaving = [w for w in self.columns if w not in windows]
            self.columns = list(windows)
            for window in leaving:
                if window.host is self:
                    window.set_host(None)
                panel = window._side_panel
                window.set_side_panel_open(panel is not None and not panel.isHidden())
            for window in windows:
                window.set_host(self, notify=False)
                window.set_locked(self.locked)
                window.set_side_panel_open(self._side_panel_open)
            if not windows:
                self._stop_band_timers()
                self.close_settings()
                self.band_shown = False
                self.bar.hide()
                self.notice.hide()
                self.dismiss_kept_notice()
                return
            self._widen()
            if (self._ink(), style.text_scale()) != self._styled_for:
                self.restyle()
            else:
                self._keep_minimum()
                self.lay_out()
            for window in windows:
                window.show()
                window.host_changed()

    def set_side_panel_open(self, shown: bool) -> None:
        super().set_side_panel_open(shown)
        for column in self.columns:
            column.set_side_panel_open(shown)

    def remove(self, window: CaptionWindow) -> None:
        """A column whose window is closing goes, as it is: no window of its
        own is made for it."""
        if window in self.columns:
            self.columns.remove(window)
            window.host = None

    def lay_out(self) -> None:
        """Lay out the full-height caption columns and their overlays."""
        caption = self.caption_rect()
        for (x, width), column in zip(
            placement.columns(caption.width(), len(self.columns), self._shares()),
            self.columns,
            strict=True,
        ):
            column.setGeometry(caption.x() + x, caption.y(), width, caption.height())
        self._place_bar()
        self.place_notice()

    def _caption_place(self) -> Rect:
        return self._place()

    def controls_width(self, column: CaptionWindow) -> int:
        """The room its controls take on `column`'s strip: on the last
        column's, at the right."""
        if not self.columns or self.columns[-1] is not column:
            return 0
        return self.bar.sizeHint().width() + 4

    def follow_alpha(self) -> None:
        """Faded as its least faded column: shown while any column is."""
        self._alpha = max((c.alpha for c in self.columns), default=1.0)
        if not self.in_study and not math.isclose(
            self._alpha, self.windowOpacity(), abs_tol=0.002
        ):
            self.setWindowOpacity(self._alpha)

    # -- the controls ---------------------------------------------------------------------

    def _stop_band_timers(self) -> None:
        for timer in (self._band_in, self._band_out, self._still_over):
            timer.stop()

    def _action(
        self,
        name: str,
        text: str,
        slot: Callable[[], object] | None = None,
        tip: str = "",
    ) -> QAction:
        action = QAction(text, self)
        action.setObjectName(f"joined_window.{name}")
        action.setToolTip(tip or text)
        if slot is not None:
            action.triggered.connect(slot)
        self.controls[name] = action
        return action

    def _build_controls(self) -> None:
        """Build named actions for the band and settings popover."""
        self.controls: dict[str, QAction] = {}
        self._action(
            "lock",
            _tr("Lock all windows"),
            self.lock_wanted.emit,
            lock_tip("Ctrl+Alt+L"),
        )
        self._action(
            "settings",
            _tr("This window"),
            self.toggle_settings,
            _tr("This window: Separate windows, all caption settings"),
        )
        self._action("minimise", _tr("Minimise"), self.showMinimized)
        self._action(
            "all_settings",
            _tr("All caption settings…"),
            self.all_settings_wanted.emit,
            _tr(
                "Colours, font, word links, timing and the rest - for every "
                "window, in Settings"
            ),
        )
        self._action(
            "separate",
            _tr("Separate windows"),
            self.separate_wanted.emit,
            _tr("Each app's caption window back at its own place"),
        )
        on_top = self._action(
            "on_top",
            _tr("Keep above other windows"),
            tip=_tr(
                "Off lets caption windows sit behind other apps like regular windows."
            ),
        )
        on_top.setCheckable(True)
        on_top.setChecked(self.look.on_top)
        on_top.triggered.connect(lambda checked: self.on_top_wanted.emit(bool(checked)))
        self._sync_controls()

    def _build_bar(self) -> None:
        bar = self.bar = QWidget(self)
        bar.setObjectName("joined_window.controls")
        bar.setMouseTracking(True)
        bar.setStyleSheet(band_style(self._ink()))
        row = QHBoxLayout(bar)
        row.setContentsMargins(GAP, 0, 0, 0)
        row.setSpacing(3)
        self.buttons: dict[str, QToolButton] = {}
        self.tips = StripTips(self)  # never active, so Qt won't show native tooltips
        for name in CONTROLS:
            button = QToolButton(bar)
            button.setObjectName(f"joined_window.band.{name}")
            button.setDefaultAction(self.controls[name])
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setMouseTracking(True)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.setAccessibleName(self.controls[name].text())
            self.buttons[name] = button
            self.tips.watch(button)
            row.addWidget(button)
        self._draw_glyphs()
        bar.adjustSize()
        bar.hide()

    def _sync_controls(self) -> None:
        if "on_top" in self.controls:
            self.controls["on_top"].setChecked(self.look.on_top)
        if self.popover is not None and self.popover.isVisible():
            self.popover.refresh()

    def _ink(self) -> BarInk:
        """Its controls' colours: on its columns' panel (one look for all)."""
        return bar_ink(self.look.background)

    @property
    def look(self) -> CaptionLook:
        return self.columns[0].look if self.columns else CaptionLook()

    def refresh_settings(self) -> None:
        self._sync_controls()

    def restyle(self) -> None:
        """Restyle controls at the current text scale and column panel ink."""
        ink = self._ink()
        self._styled_for = (ink, style.text_scale())
        self.bar.setStyleSheet(band_style(ink))
        self.notice.setStyleSheet(notice_style())
        self.kept_notice.setStyleSheet(notice_style())
        self._draw_glyphs()
        self.bar.adjustSize()
        self._keep_minimum()
        self.lay_out()

    def _draw_glyphs(self) -> None:
        side, ink = style.px(GLYPH_PX), self._ink()
        for name in self.buttons:
            self.controls[name].setIcon(icon(GLYPHS[name], ink.text, side))
            fit_glyph(self.buttons[name], side)

    def _place_bar(self) -> None:
        size = self.bar.sizeHint()
        caption = self.caption_rect()
        insets = panel_insets(self.look.background)
        self.bar.setGeometry(
            caption.right() + 1 - placement.CORNER_ZONE - insets.right - size.width(),
            caption.y() + insets.top + placement.EDGE_ZONE - 1,
            size.width(),
            band_height() - placement.EDGE_ZONE,
        )
        if self.bar.isVisible():
            self.bar.raise_()

    def place_notice(self) -> None:
        """The notice line, once, over the window's top band."""
        if self.notice.isVisible():
            caption = self.caption_rect()
            fit_notice(self.notice, caption.width())
            hint = self.columns and self.columns[0]._notice_display.hint_showing()
            insets = panel_insets(self.look.background)
            top = (
                band_bottom_y(self.look.background) + NOTICE_GAP // 2
                if self.band_shown or hint
                else insets.top + 6
            )
            self.notice.move(
                caption.x() + (caption.width() - self.notice.width()) // 2,
                caption.y() + top,
            )
            self.notice.raise_()
        for column in self.columns:
            column._notice_display.sync_notice_foot()
        if self.kept_notice.isVisible():
            self.kept_notice.place_in(self.caption_rect())

    def show_kept_notice(self, answer: Callable[[bool], None]) -> None:
        """Show one first-kept notice across the joined window's top bar."""
        if self.columns:
            self.kept_notice.copy_texts_from(self.columns[0].kept_notice)
        band_shown = self.band_shown
        self.show_bands(True)
        self.bar.hide()
        for column in self.columns:
            column.band.hide()
        self.kept_notice.show_for(answer, band_shown=band_shown)
        self.kept_notice.place_in(self.caption_rect())

    def dismiss_kept_notice(self) -> None:
        self.kept_notice.dismiss()

    def _restore_after_kept_notice(self, was_shown: bool) -> None:
        if was_shown:
            self.bar.show()
            for column in self.columns:
                column.band.show()
        else:
            self.show_bands(False)
        self.place_notice()

    # -- its settings popover -------------------------------------------------------------

    @property
    def settings_open(self) -> bool:
        return self.popover is not None and self.popover.isVisible()

    def toggle_settings(self) -> None:
        """The window's settings popover, beside its settings button - or
        closed."""
        if self.settings_open:
            self.close_settings()
            return
        if self.locked or not self.isVisible():
            return
        with spans.span("joined_window.settings"):
            if self.popover is None:
                self.popover = SettingsPopover(self, self.keys, WINDOW_ROWS)
            button = self.buttons["settings"]
            anchor = QRect(button.mapToGlobal(QPoint(0, 0)), button.size())
            self.popover.open_beside(anchor)

    def close_settings(self) -> None:
        if self.popover is not None:
            self.popover.close()

    # -- the band -------------------------------------------------------------------------

    def show_bands(self, shown: bool) -> None:
        """Every column's strip and the window's controls, together."""
        shown = shown and not self.locked
        if shown == self.band_shown:
            return
        self.band_shown = shown
        self.bar.setVisible(shown and not self.kept_notice.isVisible())
        self._place_bar() if shown else self.close_settings()
        for column in self.columns:
            column.show_band(shown)
            if self.kept_notice.isVisible():
                column.band.hide()
        self.place_notice()

    def _band_left(self) -> None:
        if self.settings_open or any(c.settings_open for c in self.columns):
            self._band_out.start()  # the strips stay while a popover is open
            return
        for column in self.columns:
            column.set_hovered(False)
        self.show_bands(False)

    def enterEvent(self, event: QEnterEvent) -> None:
        self.came_over()

    def came_over(self) -> None:
        """The mouse came over it - or moved over a column not hovered: its
        arrival lost, as after locking and unlocking Windows (a
        caption window's
        `came_over`)."""
        if self.locked:
            return
        self._band_out.stop()
        for column in self.columns:
            column.set_hovered(True)
        if not self.band_shown:
            self._band_in.start()
        self._still_over.start()

    def _check_still_over(self) -> None:
        """While hovered: the mouse left without Qt saying so - as if it had."""
        if self.locked or not self.isVisible():
            self._still_over.stop()
        elif not self.rect().contains(self.mapFromGlobal(self.pointer())):
            self._still_over.stop()
            self.leaveEvent(None)

    def leaveEvent(self, event: object) -> None:
        if self.resize_hint is not None:
            self.resize_hint.hide()
        self._still_over.stop()
        for column in self.columns:  # a view the mouse held goes live
            column.let_go()  # (as each column's own leave does)
        self._band_in.stop()
        if self._drag is None:
            self._band_out.start()

    # -- where it is ------------------------------------------------------------------------

    def _minimum(self) -> Size:
        least = least_size(MIN_PANEL)
        count = max(1, len(self.columns))
        column = max(
            [placement.MIN_COLUMN, *(self._column_least(c) for c in self.columns)]
        )
        return Size(max(least.width, column * count), least.height)

    def _column_least(self, column: CaptionWindow) -> int:
        """Minimum width including chip icons and window controls (decision 0244)."""
        return column.strip_least() + self.controls_width(column)

    def strips_changed(self) -> None:
        """Keep the window wide enough when the mic mark or report button changes."""
        self._widen()
        self._keep_minimum()
        self.lay_out()

    def enter_study(self, pane: QWidget) -> None:
        super().enter_study(pane)
        self._keep_minimum()
        self.lay_out()

    def leave_study(self) -> None:
        super().leave_study()
        self._keep_minimum()
        self.lay_out()

    def _keep_minimum(self) -> None:
        """Clamp minimum width to the screen work area."""
        least = 0 if self.in_study else min(self._minimum().width, self._area().width)
        if self.minimumWidth() != least:
            self.setMinimumWidth(least)

    def place_at(self, rect: Rect) -> None:
        """Place at `rect`, falling back to its preset on the primary screen."""
        area = self._primary()
        default = placement.slot(
            self.choices.preset if self.choices.preset is not Preset.CUSTOM
            else Preset.BOTTOM_CENTRE,
            area,
            Size(rect.width, rect.height),
        )  # fmt: skip
        start = placement.at_start(rect, self.choices.preset, self._areas(), default)
        self._set_place(start)
        self._widen()

    def _widen(self) -> None:
        """As wide as its columns need, at least (a new column may need more)."""
        least = self._minimum().width
        place = self._place()
        if place.width < least:
            self._set_place(
                placement.joined(place, self.choices.preset, least, self._area())
            )

    # -- the window's choices ---------------------------------------------------------------

    def set_preset(self, preset: Preset) -> None:
        """At a preset's place; the size kept."""
        rect = placement.slot(
            preset,
            self._area(),
            Size(self.caption_rect().width(), self.caption_rect().height()),
        )
        self.choices = replace(self.choices, preset=preset)
        self._set_place(rect)
        self._saved()
        self._sync_controls()
        self.changed.emit()

    def reset_position(self) -> None:
        """Bottom centre, at the default height; as wide as it is."""
        area = self._primary()
        height = min(placement.DEFAULT_HEIGHT, area.height)
        self.choices = replace(self.choices, preset=Preset.BOTTOM_CENTRE)
        self._set_place(
            placement.slot(
                Preset.BOTTOM_CENTRE, area, Size(self.caption_rect().width(), height)
            )
        )
        for column in self.columns:  # shown where it now is
            column.introduce()
        self._saved()
        self._sync_controls()
        self.changed.emit()

    def _saved(self) -> None:
        self.choices = replace(self.choices, geometry=self._caption_place())

    def set_unlock_keys(self, keys: str) -> None:
        """Update the lock button tooltip with the active unlock hotkey."""
        self.controls["lock"].setToolTip(lock_tip(keys))

    def set_locked(self, locked: bool) -> None:
        """Locked: clicks pass through the whole window; no band."""
        if locked == self.locked:
            return
        self.locked = locked
        if self.isWindow():
            set_click_through(self, locked)  # re-mapped, never live
        if locked:
            if self.resize_hint is not None:
                self.resize_hint.hide()
            self._band_in.stop()
            self.show_bands(False)
            for column in self.columns:
                column.set_hovered(False)

    # -- moving and resizing ----------------------------------------------------------------

    def edges_at(self, pos: QPointF) -> Edge:
        """Return the resize edges for window-relative `pos`."""
        if self.in_study:
            return Edge.NONE
        insets = panel_insets(self.look.background)
        zone = GRIP if QApplication.platformName() == "cocoa" else placement.EDGE_ZONE
        caption = self.caption_rect()
        return placement.edges_in(
            pos.x() - caption.x(),
            pos.y() - caption.y(),
            caption.width(),
            caption.height(),
            left=insets.left,
            top=insets.top,
            right=insets.right,
            bottom=insets.bottom,
            edge_zone=zone,
            corner_zone=placement.CORNER_ZONE,
        )

    def divider_at(self, pos: QPointF) -> int | None:
        """Return the draggable column divider index at `pos`, or None."""
        if self.locked or len(self.columns) < 2:
            return None
        caption = self.caption_rect()
        x = pos.x() - caption.x()
        return (
            None
            if x < 0 or x > caption.width()
            else placement.divider_at(
                x, caption.width(), self._shares(), len(self.columns)
            )
        )

    def press_divider(self, index: int, at: QPointF) -> None:
        """Start dragging divider `index`, keeping columns >= MIN_COLUMN."""
        if not self.locked:
            self._divider = (
                index,
                at.x(),
                placement.shares_of(self._shares(), len(self.columns)),
            )

    def press(self, edges: Edge, at: QPointF) -> None:
        """A press on a column, off its words: a drag of the whole window."""
        if not self.locked and not self.in_study:
            self._system_move.reset(capture=not edges)
            self._drag = _Drag(edges, at, self._place())

    def drag_to(self, at: QPointF) -> None:
        if self._divider is not None:
            index, origin, shares = self._divider
            moved = placement.moved_divider(
                shares,
                index,
                at.x() - origin,
                self.caption_rect().width(),
                placement.MIN_COLUMN,
            )
            if moved != self.choices.shares:
                self.choices = replace(self.choices, shares=moved)
                with spans.span("joined_window.divider_step"):
                    self.lay_out()
                    # the window painted once, as a resize step is: a
                    # column's own repaint painted its neighbour too (both
                    # moved), so three columns were four paints
                    self.repaint()
            return
        self._system_move.drag_to(at)

    def release(self) -> None:
        if self._system_move.moving:
            return
        if self._divider is not None:
            self._divider = None
            self.changed.emit()  # the columns' widths, saved
            return
        drag, self._drag = self._drag, None
        if drag is None or not drag.moved:
            return
        if drag.edges:
            say_resized("joined window", drag, self._place(), self._minimum())
        else:
            self.choices = replace(self.choices, preset=drag.snapped)
        self._saved()
        self._sync_controls()
        for column in self.columns:
            column.host_changed()
        self.changed.emit()

    # -- events -----------------------------------------------------------------------------

    def closeEvent(self, event: QCloseEvent) -> None:
        self._stop_band_timers()
        self.tips.hide()
        self.close_settings()
        for column in list(self.columns):
            column.close()
        super().closeEvent(event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        self.lay_out()

    def moveEvent(self, event: object) -> None:
        """Keep any open column set-up popover anchored to this window."""
        for column in self.columns:
            if column.set_up is not None:
                column.set_up.follow()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if (
            not CAPTION_TASKBAR
            and event.type() is QEvent.Type.WindowStateChange
            and self.isMinimized()
        ):
            # as a caption window: no taskbar button to come back from
            log.info("joined caption window minimised by Windows: restored")
            QTimer.singleShot(0, self, restore_minimised(self))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """A press on the band's controls' gaps (the columns take the rest)."""
        if event.button() == Qt.MouseButton.LeftButton and not self.in_study:
            self.press(self.edges_at(event.position()), event.globalPosition())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not event.buttons() & Qt.MouseButton.LeftButton and self.dragging:
            move = self.__dict__.get("_native_system_move")
            if move is None or not move.finish_if_released():
                self.release()
            return
        if not self.dragging and self.columns and not self.columns[0].hovered:
            self.came_over()  # its arrival lost
        if not self.dragging and not self.locked:
            edges = self.edges_at(event.position())
            fallback = (
                Qt.CursorShape.ArrowCursor
                if self.in_study
                else Qt.CursorShape.SizeAllCursor
            )
            self.setCursor(CURSORS.get(edges, fallback))
            if self.resize_hint is not None:
                self.resize_hint.follow(event.position(), edges)
        self.drag_to(event.globalPosition())

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self.release()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self.locked and self.columns:
            local = self.mapFromGlobal(self.pointer())
            target = next(
                (c for c in self.columns if c.geometry().contains(local)), None
            )
            line_col = (
                next(
                    (c for c in self.columns if c._pointer.hovered_line is not None),
                    None,
                )
                or target
                or next(
                    (
                        c
                        for c in self.columns
                        if c._interactions.clicked_line is not None
                    ),
                    None,
                )
            )
            if line_col is not None and line_col._keys_controller.perform_line_key(
                line_col.local_keys.line_action(line_col, event)
            ):
                event.accept()
                return
            targets = (target,) if target is not None else tuple(self.columns)
            # Call every target column without short-circuiting (Home/End scrolls all).
            handled = [column._scroll.navigation_key(event) for column in targets]
            if any(handled):
                return
        super().keyPressEvent(event)
