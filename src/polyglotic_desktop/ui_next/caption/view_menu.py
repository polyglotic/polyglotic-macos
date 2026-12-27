"""Unified Viewing Mode trigger and reusable themed popup popover."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QKeyEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.os_words import hotkeys_here
from polyglotic_desktop.ui_next.caption.panel_paint import bar_ink
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import GlyphButton
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.sentence_links import effective_word_links
from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplay
from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplayMode as Mode

if TYPE_CHECKING:
    from PySide6.QtGui import QMouseEvent, QPaintEvent

_UNKNOWN_DARK = "#ff8a7a"
_UNKNOWN_LIGHT = "#c8372d"
_LINKS_BLUE = "#5c9dff"
_SAVED_DARK = "#6fc3ff"
_SAVED_LIGHT = "#4b83d6"
_MUTED_DOT = "#94a3b8"


def _popup_surface(background: str) -> tuple[str, str, bool, str, str]:
    """Return `(surface, text, light, shade, disabled)` for a popup on `background`."""
    ink = bar_ink(background)
    if ink.light:
        return "#ffffff", ink.text, True, ink.shade, ink.disabled
    bg = QColor(background)
    r, g, b = (
        min(255, bg.red() + 14),
        min(255, bg.green() + 15),
        min(255, bg.blue() + 18),
    )
    return f"rgb({r},{g},{b})", ink.text, False, ink.shade, ink.disabled


def menu_style(background: str) -> str:
    """Theme-matched stylesheet for popup menus hosted on a caption or panel surface."""
    surface, text, light, shade, disabled = _popup_surface(background)
    hover = "rgba(20,24,32,0.11)" if light else f"rgba({shade},0.16)"
    border = "rgba(20,24,32,0.16)" if light else f"rgba({shade},0.14)"
    return (
        f"QMenu {{ background: {surface}; color: {text}; border: 1px solid {border};"
        f" border-radius: 10px; padding: 6px;"
        f" font-family: {style._UI_FAMILY_CSS}; font-size: {style.px(12)}px; }}\n"
        f"QMenu::item {{ padding: 6px 20px 6px 12px; border-radius: 6px; color: {text}; }}\n"
        f"QMenu::item:selected {{ background: {hover}; }}\n"
        f"QMenu::item:disabled {{ color: {disabled}; background: transparent; }}\n"
        f"QMenu::separator {{ height: 1px; background: {border}; margin: 4px 6px; }}\n"
    )


def popover_style(background: str) -> str:
    """Theme-matched stylesheet for the QFrame Viewing Mode popover."""
    surface, text, light, shade, disabled = _popup_surface(background)
    base = "rgba(20,24,32," if light else f"rgba({shade},"
    hover, selected = (
        (f"{base}0.10)", "rgba(75,131,214,0.18)")
        if light
        else (f"{base}0.15)", "rgba(124,156,255,0.22)")
    )
    border, muted, divider = f"{base}0.16)", f"{base}0.62)", f"{base}0.12)"
    px_body, px_sub, family = style.px(12), max(10, style.px(11)), style._UI_FAMILY_CSS
    labels = (
        "QLabel#vm_section, QLabel#vm_section_sub, QLabel#vm_title,"
        " QLabel#vm_desc, QLabel#vm_legend"
    )
    return (
        f"QFrame#viewing_mode_popover {{ background: {surface}; border: 1px solid {border}; border-radius: 12px; color: {text}; }}\n"
        f"{labels} {{ font-family: {family}; background: transparent; border: none; }}\n"
        f"QLabel#vm_section {{ color: {muted}; font-size: {px_sub}px; font-weight: 700; letter-spacing: 0.04em; }}\n"
        f"QLabel#vm_section_sub, QLabel#vm_desc, QLabel#vm_legend {{ color: {muted}; font-size: {px_sub}px; }}\n"
        f"QLabel#vm_title {{ color: {text}; font-size: {px_body}px; font-weight: 600; }}\n"
        f"QFrame#vm_divider {{ background: {divider}; border: none; max-height: 1px; }}\n"
        f"QFrame.vm-radio, QFrame.vm-check {{ background: transparent; border: none; border-radius: 8px; }}\n"
        f"QFrame.vm-check:hover, QFrame.vm-radio:hover {{ background: {hover}; }}\n"
        f'QFrame.vm-radio[selected="true"] {{ background: {selected}; }}\n'
        f"QFrame.vm-radio:focus {{ border: 1px solid {_LINKS_BLUE}; }}\n"
        f"QCheckBox {{ color: {text}; font-family: {family}; font-size: {px_body}px; font-weight: 600; background: transparent; spacing: 8px; }}\n"
        f"QCheckBox:disabled {{ color: {disabled}; }}\n"
    )


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


def _settings(base: CaptionLook) -> str:
    if not base.show_original:
        return _tr("Word links need the original text")
    if (
        base.word_links is not WordLinks.OFF
        and effective_word_links(base) is WordLinks.OFF
    ):
        return _tr("Word link coverage is off in Settings")
    return {
        WordLinks.OFF: _tr("Settings · Off"),
        WordLinks.HOVER: _tr("Settings · On hover"),
        WordLinks.COLOURS: _tr("Settings · Underline"),
        WordLinks.ARROWS: _tr("Settings · Arrows"),
    }[base.word_links]


def _mode_accent(display: SurfaceDisplay, *, light: bool) -> tuple[str, str | None]:
    """Return (dot_hex, optional_border_hex) matching known-words-sim.html."""
    mode = display.mode
    if mode is Mode.ALL_LINKS or mode is Mode.WORD_LINKS:
        return _LINKS_BLUE, _LINKS_BLUE
    if mode is Mode.UNKNOWN_WORDS:
        col = _UNKNOWN_LIGHT if light else _UNKNOWN_DARK
        return col, col
    if mode is None and effective_word_links(display.base) is not WordLinks.OFF:
        return _LINKS_BLUE, _LINKS_BLUE
    return _MUTED_DOT, None


class _ViewButton(GlyphButton):
    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Down):
            self.click()
            return
        super().keyPressEvent(event)


class _ModeTriggerButton(_ViewButton):
    """Unified pill trigger: [● Word links ▾] replacing the separate links + chevron pair."""

    _show_label = True

    def __init__(self, parent: QWidget) -> None:
        super().__init__(Glyph.CHEVRON_DOWN, parent)
        self._state: tuple[str, str, str | None, bool] = (
            _tr("Follow Settings"),
            _MUTED_DOT,
            None,
            False,
        )
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_mode_appearance(
        self, label: str, dot: str, border: str | None, *, light: bool
    ) -> None:
        state = (label, dot, border, light)
        if state != self._state:
            self._state = state
            self.updateGeometry()
            self.update()

    def _label_font(self) -> QFont:
        font = style.ui_font()
        font.setPixelSize(style.px(12))
        font.setWeight(QFont.Weight.DemiBold)
        return font

    def sizeHint(self) -> QSize:
        metrics = QFontMetricsF(self._label_font())
        return QSize(
            round(45 + metrics.horizontalAdvance(self._state[0])),
            max(style.px(20) + 2, self.TARGET),
        )

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event: QPaintEvent) -> None:
        label, dot, border, light = self._state
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 1.5, -0.5, -1.5)
        text_color = QColor((self.ink or ("#e6edf7", "#e6edf7", "#7c8799"))[0])
        alpha = (
            (248 if self.underMouse() else 232)
            if light
            else (28 if self.underMouse() else 14)
        )
        bg = QColor(255, 255, 255, alpha)
        if border is not None:
            border_color = QColor(border)
            border_color.setAlphaF(0.55)
        else:
            border_color = (
                QColor(20, 24, 32, 42) if light else QColor(255, 255, 255, 42)
            )
        painter.setBrush(bg)
        painter.setPen(QPen(border_color, 1.0))
        radius = rect.height() / 2.0
        painter.drawRoundedRect(rect, radius, radius)

        # Indicator dot.
        dot_d, dot_x = 7.0, rect.left() + 8.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(dot))
        painter.drawEllipse(
            QRectF(dot_x, rect.center().y() - dot_d / 2.0, dot_d, dot_d)
        )

        if self._show_label:
            painter.setFont(self._label_font())
            painter.setPen(text_color)
            label_left = dot_x + dot_d + 6.0
            painter.drawText(
                QRectF(
                    label_left,
                    rect.top(),
                    max(0.0, rect.right() - 22.0 - label_left),
                    rect.height(),
                ),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                label,
            )
        chev_color = QColor(text_color)
        chev_color.setAlphaF(0.72)
        pen = QPen(chev_color, 1.4, Qt.PenStyle.SolidLine)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        cx, cy = rect.right() - 12.0, rect.center().y() + 1.0
        painter.drawLine(QPointF(cx - 3.5, cy - 2.0), QPointF(cx, cy + 1.5))
        painter.drawLine(QPointF(cx, cy + 1.5), QPointF(cx + 3.5, cy - 2.0))
        painter.end()


class _RadioDot(QWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.checked = False
        self.ring_color = QColor(_MUTED_DOT)
        self.setFixedSize(16, 16)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(1.0, 1.0, 14.0, 14.0)
        ring = QColor(_LINKS_BLUE) if self.checked else self.ring_color
        painter.setPen(QPen(ring, 1.6))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(outer)
        if self.checked:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(_LINKS_BLUE))
            painter.drawEllipse(QRectF(4.5, 4.5, 7.0, 7.0))
        painter.end()


class _RadioRow(QFrame):
    clicked = Signal()

    def __init__(self, title: str, desc: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setProperty("class", "vm-radio")
        self.setProperty("selected", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 6, 8, 6)
        row.setSpacing(8)
        self.dot = _RadioDot(self)
        row.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignTop)
        copy = QVBoxLayout()
        copy.setContentsMargins(0, 0, 0, 0)
        copy.setSpacing(1)
        self.title_label = QLabel(title, self)
        self.title_label.setObjectName("vm_title")
        self.desc_label = QLabel(desc, self)
        self.desc_label.setObjectName("vm_desc")
        self.desc_label.setWordWrap(True)
        copy.addWidget(self.title_label)
        copy.addWidget(self.desc_label)
        row.addLayout(copy, 1)

    @property
    def text(self) -> str:
        return self.title_label.text()

    def isChecked(self) -> bool:
        return self.dot.checked

    def setChecked(self, checked: bool) -> None:
        self.dot.checked = checked
        self.dot.update()
        self.setProperty("selected", checked)
        self.style().unpolish(self)
        self.style().polish(self)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self.clicked.emit()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            return
        super().keyPressEvent(event)


class _Swatch(QWidget):
    def __init__(
        self, color: str, *, alpha: float = 1.0, dotted: bool = False, parent: QWidget
    ) -> None:
        super().__init__(parent)
        self._color = QColor(color)
        self._alpha = alpha
        self._dotted = dotted
        self.setFixedSize(18 if dotted else 9, 12 if dotted else 9)

    def set_color(self, color: str, *, alpha: float = 1.0) -> None:
        self._color = QColor(color)
        self._alpha = alpha
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QColor(self._color)
        c.setAlphaF(self._alpha)
        if self._dotted:
            pen = QPen(c, 1.8, Qt.PenStyle.DotLine)
            painter.setPen(pen)
            painter.drawLine(
                QPointF(1, self.height() - 1),
                QPointF(self.width() - 1, self.height() - 1),
            )
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(c)
            painter.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 2.5, 2.5)
        painter.end()


def _divider(parent: QWidget) -> QFrame:
    line = QFrame(parent)
    line.setObjectName("vm_divider")
    line.setFixedHeight(1)
    return line


class ViewingModePopover(QFrame):
    """Reusable themed QFrame popup for Viewing Mode selection & stay-open options."""

    mode_chosen = Signal(object)  # Mode | None
    dim_toggled = Signal(bool)
    arrows_toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setObjectName("viewing_mode_popover")
        self.setFixedWidth(max(264, style.px(268)))
        self._learning = True
        self._syncing = False
        self.mode_buttons: dict[Mode | None, _RadioRow] = {}
        self._learning_widgets: list[QWidget] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(2)

        # Follow Settings reset option.
        follow = _RadioRow(_tr("Follow Settings"), "", self)
        follow.setObjectName("viewing_mode_popover.follow")
        follow.clicked.connect(lambda: self._emit_mode(None))
        self.mode_buttons[None] = follow
        root.addWidget(follow)
        root.addWidget(_divider(self))

        self._add_section(
            root,
            _tr("BASIC"),
            _tr("Ignores known words · no dimming"),
            (
                (
                    Mode.PLAIN,
                    _tr("Plain"),
                    _tr("Clean captions with no links or colour coding."),
                ),
                (
                    Mode.ALL_LINKS,
                    _tr("All word links"),
                    _tr("Every word linked in colour."),
                ),
            ),
        )
        self._add_learning_divider(root)
        self._learning_widgets.extend(
            self._add_section(
                root,
                _tr("LEARNING"),
                _tr("Links vanish as you mark words known"),
                (
                    (
                        Mode.WORD_LINKS,
                        _tr("Word links"),
                        _tr("Links on unknown words · unlinked words marked."),
                    ),
                    (
                        Mode.UNKNOWN_WORDS,
                        _tr("Unknown words"),
                        _tr("Two-colour view (unknown highlighted)."),
                    ),
                    (
                        Mode.SUBTLE,
                        _tr("Subtle"),
                        _tr("No colour — gently dims known words only."),
                    ),
                ),
            )
        )
        self._add_learning_divider(root)
        dim_box, self.dim_check, self.dim_hint = self._add_check(
            root,
            "viewing_mode_popover.dim_known",
            _tr("Dim known words"),
            self._on_dim_toggled,
        )
        arrows_box, self.arrows_check, self.arrows_hint = self._add_check(
            root,
            "viewing_mode_popover.show_arrows",
            _tr("Show link arrows"),
            self._on_arrows_toggled,
        )
        self._learning_widgets.extend([dim_box, arrows_box])

        self._add_learning_divider(root)
        legend_wrap = self._build_legend()
        self._legend = legend_wrap
        self._learning_widgets.append(legend_wrap)
        root.addWidget(legend_wrap)
        self.installEventFilter(self)

    def _add_learning_divider(self, root: QVBoxLayout) -> None:
        div = _divider(self)
        root.addWidget(div)
        self._learning_widgets.append(div)

    def _add_section(
        self,
        root: QVBoxLayout,
        header: str,
        subtitle: str,
        items: tuple[tuple[Mode, str, str], ...],
    ) -> list[QWidget]:
        created: list[QWidget] = []
        for obj, text, margins in (
            ("vm_section", header, (8, 4, 8, 0)),
            ("vm_section_sub", subtitle, (8, 0, 8, 4)),
        ):
            lbl = QLabel(text, self)
            lbl.setObjectName(obj)
            lbl.setContentsMargins(*margins)
            root.addWidget(lbl)
            created.append(lbl)
        for mode, title, desc in items:
            row = _RadioRow(title, desc, self)
            row.setObjectName(f"viewing_mode_popover.{mode.name.lower()}")
            row.clicked.connect(lambda m=mode: self._emit_mode(m))
            self.mode_buttons[mode] = row
            root.addWidget(row)
            created.append(row)
        return created

    def _add_check(
        self,
        root: QVBoxLayout,
        obj_name: str,
        text: str,
        slot: Callable[[bool], None],
    ) -> tuple[QFrame, QCheckBox, QLabel]:
        box = QFrame(self)
        box.setProperty("class", "vm-check")
        layout = QVBoxLayout(box)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.setSpacing(1)
        check = QCheckBox(text, box)
        check.setObjectName(obj_name)
        check.toggled.connect(slot)
        hint = QLabel("", box)
        hint.setObjectName("vm_desc")
        hint.setWordWrap(True)
        hint.setContentsMargins(22, 0, 0, 0)
        layout.addWidget(check)
        layout.addWidget(hint)
        root.addWidget(box)
        return box, check, hint

    def _build_legend(self) -> QWidget:
        legend_wrap = QWidget(self)
        legend_col = QVBoxLayout(legend_wrap)
        legend_col.setContentsMargins(8, 4, 8, 2)
        legend_col.setSpacing(4)
        swatches = QHBoxLayout()
        swatches.setContentsMargins(0, 0, 0, 0)
        swatches.setSpacing(4)
        self._unknown_swatch = _Swatch(_UNKNOWN_DARK, parent=legend_wrap)
        self._unlinked_swatch = _Swatch(_UNKNOWN_DARK, dotted=True, parent=legend_wrap)
        self._known_swatch = _Swatch("#e6edf7", alpha=0.72, parent=legend_wrap)
        self._saved_swatch = _Swatch(_SAVED_DARK, parent=legend_wrap)
        for sw, text in (
            (self._unknown_swatch, _tr("Unknown")),
            (self._unlinked_swatch, _tr("Unlinked")),
            (self._known_swatch, _tr("Known")),
            (self._saved_swatch, _tr("Learning")),
        ):
            if sw is not self._unknown_swatch:
                swatches.addSpacing(6)
            lbl = QLabel(text, legend_wrap)
            lbl.setObjectName("vm_legend")
            swatches.addWidget(sw)
            swatches.addWidget(lbl)
        swatches.addStretch(1)
        legend_col.addLayout(swatches)
        footer = QLabel(hotkeys_here(_tr("Right-click · Ctrl+Z")), legend_wrap)
        footer.setObjectName("vm_legend")
        legend_col.addWidget(footer)
        return legend_wrap

    def _emit_mode(self, mode: Mode | None) -> None:
        self.close()
        self.mode_chosen.emit(mode)

    def _on_dim_toggled(self, checked: bool) -> None:
        if not self._syncing:
            self.dim_toggled.emit(checked)

    def _on_arrows_toggled(self, checked: bool) -> None:
        if not self._syncing:
            self.arrows_toggled.emit(checked)

    def restyle(self, background: str) -> None:
        sheet = popover_style(background)
        if self.styleSheet() != sheet:
            self.setStyleSheet(sheet)
        ink = bar_ink(background)
        unknown = _UNKNOWN_LIGHT if ink.light else _UNKNOWN_DARK
        saved = _SAVED_LIGHT if ink.light else _SAVED_DARK
        self._unknown_swatch.set_color(unknown)
        self._unlinked_swatch.set_color(unknown)
        self._known_swatch.set_color(ink.text, alpha=0.72)
        self._saved_swatch.set_color(saved)
        ring = QColor(20, 24, 32, 120) if ink.light else QColor(255, 255, 255, 130)
        for row in self.mode_buttons.values():
            row.dot.ring_color = ring
            row.dot.update()

    def sync(self, display: SurfaceDisplay, *, learning: bool) -> None:
        self._learning = learning
        self._syncing = True
        try:
            self.mode_buttons[None].desc_label.setText(_settings(display.base))
            for widget in self._learning_widgets:
                widget.setVisible(learning)
            for mode, row in self.mode_buttons.items():
                row.setChecked(display.mode is mode)
            if learning:
                mode = display.mode
                self.dim_check.setEnabled(display.can_dim)
                self.dim_check.setChecked(display.dim_known)
                self.dim_hint.setText(
                    _tr("Always on in Subtle mode")
                    if mode is Mode.SUBTLE
                    else _tr("Gently softens words you already know")
                    if display.can_dim
                    else _tr("Off in Basic modes")
                )
                self.arrows_check.setEnabled(display.can_choose_arrows)
                self.arrows_check.setChecked(display.arrows)
                self.arrows_hint.setText(
                    _tr("Always on in Word links modes")
                    if mode in (Mode.ALL_LINKS, Mode.WORD_LINKS)
                    else _tr("Stacks arrows under Unknown words mode")
                    if mode is Mode.UNKNOWN_WORDS
                    else _tr("Off in Plain and Subtle modes")
                )
        finally:
            self._syncing = False
        self.adjustSize()

    def _focusable_rows(self) -> list[QWidget]:
        items: list[QWidget] = [r for r in self.mode_buttons.values() if r.isVisible()]
        if self._learning:
            items.extend(
                c
                for c in (self.dim_check, self.arrows_check)
                if c.isVisible() and c.isEnabled()
            )
        return items

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self and event.type() == QEvent.Type.KeyPress:
            assert isinstance(event, QKeyEvent)
            if event.key() == Qt.Key.Key_Escape:
                self.close()
                return True
            if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                current = self.focusWidget()
                if isinstance(current, _RadioRow):
                    current.clicked.emit()
                    return True
            if event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                items = self._focusable_rows()
                if items:
                    current = self.focusWidget()
                    idx = items.index(current) if current in items else -1
                    step = 1 if event.key() == Qt.Key.Key_Down else -1
                    items[(idx + step) % len(items)].setFocus()
                return True
        return super().eventFilter(watched, event)

    def open_under(self, anchor: QWidget) -> None:
        self.adjustSize()
        rect = anchor.rect()
        at = rect.bottomRight() if anchor.isRightToLeft() else rect.bottomLeft()
        global_pos = anchor.mapToGlobal(at) + QPoint(0, 4)
        screen = anchor.screen()
        if screen is not None:
            area = screen.availableGeometry()
            x = max(
                area.left() + 4, min(global_pos.x(), area.right() - self.width() - 4)
            )
            y = global_pos.y()
            if y + self.height() > area.bottom() - 4:
                y = max(
                    area.top() + 4,
                    anchor.mapToGlobal(QPoint(0, 0)).y() - self.height() - 4,
                )
            global_pos = QPoint(x, y)
        self.move(global_pos)
        self.show()
        selected = next(
            (r for r in self.mode_buttons.values() if r.isChecked() and r.isVisible()),
            self.mode_buttons.get(None),
        )
        if selected is not None:
            selected.setFocus()


class LocalView(QObject):
    """One per viewer, retained across hide and reparent."""

    changed = Signal()

    def __init__(self, parent: QWidget, base: CaptionLook, *, caption: bool) -> None:
        super().__init__(parent)
        self._caption = caption
        if caption:
            self.button: GlyphButton = _ModeTriggerButton(parent)
            self.button.setObjectName("caption_window.band.view")
        else:
            self.button = _ViewButton(Glyph.CHEVRON_DOWN, parent)
            self.button.setObjectName("caption.side_panel.view")
            self.button.setFixedSize(16, GlyphButton.TARGET)
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.button.setMouseTracking(True)
        self._title = (
            _tr("Caption view · {choice}")
            if caption
            else _tr("Transcript view · {choice}")
        )
        self._learning = True
        self._labels = self._choices()
        self._menu: ViewingModePopover | None = None
        self._install(SurfaceDisplay(base))
        self.button.clicked.connect(self._open)

    @property
    def display(self) -> SurfaceDisplay:
        return self._display

    def _choices(self) -> dict[Mode | None, str]:
        labels: dict[Mode | None, str] = {
            None: _tr("Follow Settings"),
            Mode.PLAIN: _tr("Plain"),
            Mode.ALL_LINKS: _tr("All word links"),
        }
        if self._learning:
            labels.update(
                {
                    Mode.WORD_LINKS: _tr("Word links"),
                    Mode.UNKNOWN_WORDS: _tr("Unknown words"),
                    Mode.SUBTLE: _tr("Subtle"),
                }
            )
        return labels

    def describe_global(self, button: QWidget) -> None:
        button.setAccessibleDescription(
            _tr("Changes word links in Settings for all windows.")
        )

    def set_learning_available(self, available: bool) -> None:
        """Show or withdraw Learning choices for this viewer."""
        if self._learning == available:
            return
        self.dismiss()
        self._learning = available
        self._labels = self._choices()
        if self._display.mode not in self._labels:
            self._change(self._display.choose(Mode.PLAIN))
        elif self._menu is not None:
            self._menu.sync(self._display, learning=self._learning)

    def follow(self, base: CaptionLook) -> None:
        updated = self._display.with_base(base)
        if updated is not self._display:
            self._install(updated)

    def _sync_trigger(self) -> None:
        if isinstance(self.button, _ModeTriggerButton):
            light = bar_ink(self.look.background).light
            dot, border = _mode_accent(self._display, light=light)
            self.button.set_mode_appearance(
                self._labels[self._display.mode], dot, border, light=light
            )

    def _sync_open_menu(self, *, sync: bool) -> None:
        if self._menu is not None and self._menu.isVisible():
            if sync:
                self._menu.sync(self._display, learning=self._learning)
            self._menu.restyle(self.look.background)

    def _install(self, display: SurfaceDisplay) -> None:
        self._display, self.look = display, display.look
        title = self._title.format(choice=self._labels[display.mode])
        self.button.setAccessibleName(title)
        self.button.setToolTip(
            hotkeys_here(
                _tr("{view}\n{settings}\nRight-click any word to mark known · Ctrl+Z")
            ).format(view=title, settings=_settings(display.base))
        )
        self._sync_trigger()
        self._sync_open_menu(sync=True)

    def restyle(self) -> None:
        """Keep the trigger and visible popover matched to the host panel's theme."""
        self._sync_trigger()
        self._sync_open_menu(sync=False)

    def _choose_mode(self, mode: Mode | None) -> None:
        if mode not in self._labels:
            return
        self._change(self._display.choose(mode))

    def _toggle_dim(self, checked: bool) -> None:
        if self._learning:
            self._change(self._display.with_dim(checked))

    def _toggle_arrows(self, checked: bool) -> None:
        if self._learning:
            self._change(self._display.with_arrows(checked))

    def _change(self, updated: SurfaceDisplay) -> None:
        if updated is self._display:
            return
        self._install(updated)
        self.changed.emit()

    def _open(self) -> None:
        if self._menu is None:
            self._menu = ViewingModePopover(self.button)
            self._menu.mode_chosen.connect(self._choose_mode)
            self._menu.dim_toggled.connect(self._toggle_dim)
            self._menu.arrows_toggled.connect(self._toggle_arrows)
        self._menu.setLayoutDirection(self.button.layoutDirection())
        self._menu.sync(self._display, learning=self._learning)
        self._menu.restyle(self.look.background)
        self._menu.open_under(self.button)

    @property
    def opened(self) -> bool:
        return self._menu is not None and self._menu.isVisible()

    def dismiss(self) -> None:
        if self._menu is not None:
            self._menu.close()
