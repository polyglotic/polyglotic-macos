"""The live captions and Side panel, hosted in the main window."""

from collections.abc import Callable, Sequence
from typing import Literal

from PySide6 import QtGui
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.app.settings import SettingsSection
from polyglotic_desktop.ui_next.kit import glyphs, style
from polyglotic_desktop.ui_next.kit.above_all import CaptionTopLevel
from polyglotic_desktop.ui_next.kit.controls import GlyphButton, Segmented
from polyglotic_desktop.ui_next.live_strip import LiveStopButton
from polyglotic_desktop.ui_next.side_panel import SidePanel

SWAPPED_KEY = "study_panel_on_left"
SPLIT_SHARE_KEY = "study_caption_share"
EXPANDED_KEY = "study_expanded"
DETACHED_KEY = "study_detached"
MIN_SHARE = 0.15
MAX_SHARE = 0.85
SHARE_SCALE = 1000
LIVE_DOT_PX = 8


def study_text(text: str) -> str:
    return QApplication.translate("StudyPage", text)


def _clamp_share(value: float) -> float:
    return min(MAX_SHARE, max(MIN_SHARE, value))


def _stored_share(raw: object) -> float | None:
    if (
        isinstance(raw, (int, float))
        and not isinstance(raw, bool)
        and MIN_SHARE <= float(raw) <= MAX_SHARE
    ):
        return float(raw)
    return None


def _stored_expanded(raw: object) -> Literal["captions", "panel"] | None:
    if raw == "captions":
        return "captions"
    if raw == "panel":
        return "panel"
    return None


def _refit_host_notice(host: CaptionTopLevel) -> None:
    """Re-measure any visible caption notice after reparenting in or out of Study."""
    notice = getattr(host, "notice", None)
    if notice is not None:
        notice.setProperty("fitted", None)
    owner = getattr(host, "_layout", None) or host
    place = getattr(owner, "place_overlays", None) or getattr(
        host, "place_notice", None
    )
    if callable(place):
        place()


def _swap_icon() -> QtGui.QIcon:
    """Opposing arrows on the caption toolbar's glyph grid."""
    side = style.px(GlyphButton.GLYPH)
    pixmap = QtGui.QPixmap(side * 2, side * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(pixmap.width() / glyphs.GRID, pixmap.height() / glyphs.GRID)
    pen = QtGui.QPen(QColor(style.current()["TEXT_DIM"]), glyphs.STROKE)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    for _ in range(2):
        painter.drawLine(1, 5, 15, 5)
        painter.drawLine(12, 2, 15, 5)
        painter.drawLine(12, 8, 15, 5)
        painter.translate(glyphs.GRID, glyphs.GRID)
        painter.rotate(180)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QtGui.QIcon(pixmap)


class _LiveDot(QWidget):
    """Quiet green live indicator dot painted in the Study header."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("study.live_dot")
        self.setFixedSize(style.px(LIVE_DOT_PX + 2), style.px(LIVE_DOT_PX + 2))

    def paintEvent(self, event: QPaintEvent) -> None:
        dot = max(LIVE_DOT_PX, round(LIVE_DOT_PX * style.text_scale()))
        x = (self.width() - dot) / 2
        y = (self.height() - dot) / 2
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(style.current()["SUCCESS"]))
        painter.drawEllipse(QRectF(x, y, dot, dot))
        painter.end()


class StudyPage(QWidget):
    stop_wanted = Signal()
    panel_changed = Signal(object)

    def __init__(
        self, settings: SettingsSection, can_float: Callable[[], bool]
    ) -> None:
        super().__init__()
        self.setObjectName("study")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._settings = settings
        self._can_float = can_float
        self._swapped = settings.values.get(SWAPPED_KEY) is True
        self._caption_share = _stored_share(settings.values.get(SPLIT_SHARE_KEY))
        self._expanded = _stored_expanded(settings.values.get(EXPANDED_KEY))
        self._detached = settings.values.get(DETACHED_KEY) is True
        self._sizes: list[int] | None = None
        self.host: CaptionTopLevel | None = None
        self._panel: SidePanel | None = None
        self._ended_panel: SidePanel | None = None
        self._ended = False
        self._attached_before = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.header = QFrame()
        self.header.setObjectName("study.header")
        header_row = QHBoxLayout(self.header)
        header_row.setContentsMargins(16, 10, 16, 10)
        header_row.setSpacing(8)
        self.live_dot = _LiveDot()
        header_row.addWidget(self.live_dot)
        self.live_badge = QLabel(study_text("Live"))
        self.live_badge.setObjectName("study.live_badge")
        header_row.addWidget(self.live_badge)
        self.title_label = QLabel(study_text("Captions"))
        self.title_label.setObjectName("study.title")
        header_row.addWidget(self.title_label)
        self.stop_button = LiveStopButton(
            "study.stop",
            study_text("Stop"),
            study_text("Stop captioning"),
            self.header,
        )
        self.stop_button.clicked.connect(self.stop_wanted.emit)
        header_row.addWidget(self.stop_button)
        self.status_label = QLabel(
            study_text("Captions are floating in their own window")
        )
        self.status_label.setObjectName("study.status")
        self.status_label.setProperty("role", "Dim")
        self.status_label.setWordWrap(True)
        header_row.addStretch(1)
        layout.addWidget(self.header)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(12, 10, 12, 12)
        body_layout.setSpacing(6)
        self._controls_bar = QWidget()
        self._controls_bar.setLayout(self._layout_bar())
        body_layout.addWidget(self._controls_bar)
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.setObjectName("study.divider")
        self.split.setChildrenCollapsible(False)
        self.split.splitterMoved.connect(lambda: self._remember_sizes(save=True))
        body_layout.addWidget(self.split, 1)
        layout.addWidget(body, 1)

        self._captions = QWidget()
        self._captions.setObjectName("study.captions")
        self._caption_layout = QVBoxLayout(self._captions)
        self._caption_layout.setContentsMargins(4, 0, 4, 0)

        self._side = QWidget()
        self._side.setObjectName("study.panel")
        self._side_layout = QVBoxLayout(self._side)
        self._side_layout.setContentsMargins(4, 0, 4, 0)

        self.split.addWidget(self._captions)
        self.split.addWidget(self._side)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 1)
        if self._swapped:
            self.split.insertWidget(0, self._side)

    def use_sheet(self, sheet: str) -> None:
        for part in (self.header, self._controls_bar, self.split.handle(1)):
            if part is not None and part.styleSheet() != sheet:
                part.setStyleSheet(sheet)

    def _layout_bar(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(4, 0, 4, 0)
        self._pop = GlyphButton(glyphs.Glyph.SHOW_IN_TRANSCRIPT)
        self._pop.setObjectName("study.detach")
        self._pop.setAccessibleName(study_text("Pop out captions"))
        self._pop.setToolTip(
            study_text("Float captions in their own window while the panel stays here")
        )
        self._pop.clicked.connect(self.detach)
        self._swap = QToolButton()
        self._swap.setProperty("kind", "icon")
        self._swap.setObjectName("study.swap")
        self._swap.setAccessibleName(study_text("Swap sides"))
        self._swap.setToolTip(
            study_text("Switch captions and Side panel left and right")
        )
        self._swap.clicked.connect(self._swap_sides)
        self._return = QPushButton(study_text("Return captions"))
        self._return.setObjectName("study.return")
        self._return.setToolTip(
            study_text("Bring the floating captions back into Polyglotic")
        )
        self._return.clicked.connect(self._return_captions)

        both = study_text("Show both")
        self._choice = Segmented(
            [
                ("captions", study_text("Captions only")),
                (None, both),
                ("panel", study_text("Panel only")),
            ]
        )
        self._choice.setObjectName("study.layout")
        self._choice.changed.connect(self._select_layout)
        captions, middle, panel = self._choice.buttons
        middle.setToolTip(study_text("Show captions and Side panel together"))
        captions.setToolTip(study_text("Expand captions to fill the window"))
        panel.setToolTip(study_text("Expand Side panel to fill the window"))
        captions.setObjectName("study.expand_captions")
        middle.setObjectName("study.both")
        panel.setObjectName("study.expand_panel")
        row.addWidget(self._choice)
        row.addWidget(self.status_label, 1)
        row.addStretch()
        for button in [*self._choice.buttons, self._return]:
            button.setAccessibleName(button.text())
        for action in (self._swap, self._pop, self._return):
            action.setCursor(Qt.CursorShape.PointingHandCursor)
            action.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            row.addWidget(action)
        return row

    def set_source_names(self, names: Sequence[str]) -> None:
        clean = [name.strip() for name in names if name.strip()]
        title = " · ".join(clean) if clean else study_text("Captions")
        self.title_label.setText(title)

    def _clear_ended_panel(self) -> None:
        ended, self._ended_panel = self._ended_panel, None
        self._ended = False
        if ended is not None:
            ended.setEnabled(False)  # prevent queued actions before deferred deletion
            ended.hide()
            self._side_layout.removeWidget(ended)
            ended.shutdown()
            ended.deleteLater()

    def _set_live_badge(self, text: str, *, ended: bool) -> None:
        self.live_badge.setText(text)
        self.live_badge.setProperty("ended", ended)
        badge_style = self.live_badge.style()
        badge_style.unpolish(self.live_badge)
        badge_style.polish(self.live_badge)
        self.live_badge.update()

    def mount(
        self, host: CaptionTopLevel, panel: SidePanel, *, dock: bool = False
    ) -> None:
        self._clear_ended_panel()
        self.live_dot.show()
        self._set_live_badge(study_text("Live"), ended=False)
        same_host = self.host is host
        if not same_host:
            self.unmount()
            self.host, self._panel = host, panel
            self._attached_before = not panel.isHidden()
            host.close_side_panel()
            panel.hide()
            self._side_layout.addWidget(panel, 1)
            panel.set_in_study(True)
            panel.show()
        if dock or (same_host and not host.in_study):
            self._return_captions()
        elif self._detached:
            host.setVisible(self._can_float())
            self._layout_panes()
        else:
            self._dock_captions()

    def mark_ended(self, panel: SidePanel) -> None:
        """Keep the open session view visible and mark it Ended when captions close."""
        host = self.host
        self.host, self._panel = None, None
        if host is not None and host.in_study:
            host.leave_study()
            self.panel_changed.emit(host)
        self._clear_ended_panel()
        self._ended = True
        self._ended_panel = panel
        if panel.parentWidget() is not self._side:
            panel.hide()
            self._side_layout.addWidget(panel, 1)
        panel.set_in_study(True)
        panel.show()
        self.live_dot.hide()
        self._set_live_badge(study_text("Ended"), ended=True)
        self._layout_panes()

    def unmount(self, *, restore: bool = True) -> None:
        self._clear_ended_panel()
        host, panel = self.host, self._panel
        if host is None or panel is None:
            return
        self.host, self._panel = None, None
        if host.in_study:
            host.leave_study()
            _refit_host_notice(host)
        panel.hide()
        panel.setParent(host)
        panel.set_in_study(False)
        if restore and host.isWindow() and self._can_float():
            if self._attached_before:
                host.show_side_panel(panel)
            host.show()
        self.panel_changed.emit(host)

    def page_changed(self) -> None:
        """Switching pages inside MainWindow keeps docked captions in Study."""
        if self.host is not None:
            self.panel_changed.emit(self.host)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.page_changed()
        self._swap.setIcon(_swap_icon())
        self._swap.setFixedSize(self._pop.sizeHint())
        self._apply_split_sizes()

    def show_panel(self) -> None:
        if self._expanded == "captions":
            self._select_layout(None)

    def toggle_captions(self) -> None:
        if self.host is not None and self.host.in_study:
            self._select_layout(None if self._expanded == "captions" else "captions")

    def _select_layout(self, value: object) -> None:
        self._expanded = _stored_expanded(value)
        self._settings.save(lambda: {EXPANDED_KEY: self._expanded or ""})
        self._layout_panes()

    def detach(self) -> None:
        host = self.host
        if host is not None and host.in_study:
            self._remember_sizes(save=True)
            host.leave_study()
            host.setVisible(self._can_float())
            _refit_host_notice(host)
            self._detached = True
            self._settings.save(lambda: {DETACHED_KEY: True})
            self._layout_panes()

    def _dock_captions(self) -> None:
        host = self.host
        if host is not None and not host.in_study:
            host.enter_study(self._captions)
            self._caption_layout.addWidget(host, 1)
            host.setVisible(self._can_float())
            _refit_host_notice(host)
        self._layout_panes()

    def _return_captions(self) -> None:
        if self.host is not None and not self.host.in_study:
            self._expanded = None
        self._detached = False
        self._dock_captions()
        self._settings.save(
            lambda: {DETACHED_KEY: False, EXPANDED_KEY: self._expanded or ""}
        )

    def _remember_sizes(self, *, save: bool = False) -> None:
        sizes = self.split.sizes()
        if all(sizes):
            ordered = sizes[::-1] if self._swapped else sizes
            self._sizes = ordered
            share = _clamp_share(ordered[0] / sum(ordered))
            self._caption_share = share
            if save:
                self._settings.save(lambda: {SPLIT_SHARE_KEY: round(share, 4)})

    def _swap_sides(self) -> None:
        self._remember_sizes()
        self._swapped = not self._swapped
        self.split.insertWidget(0, self._side if self._swapped else self._captions)
        self._layout_panes()
        self._settings.save(lambda: {SWAPPED_KEY: self._swapped})

    def _apply_split_sizes(self) -> None:
        docked = self.host is not None and self.host.in_study
        if not (docked and self._expanded is None):
            return
        if self._sizes is not None:
            sizes = self._sizes
        else:
            # Qt clamps tiny weights to each pane's (unequal) minimum width.
            caption_px = round(SHARE_SCALE * (self._caption_share or 0.5))
            sizes = [caption_px, SHARE_SCALE - caption_px]
        self.split.setSizes(sizes[::-1] if self._swapped else sizes)

    def _layout_panes(self) -> None:
        self.stop_button.setVisible(not self._ended)
        docked = self.host is not None and self.host.in_study
        self.status_label.setVisible(self.host is not None and not docked)
        self._captions.setVisible(docked and self._expanded != "panel")
        self._side.setVisible(not docked or self._expanded != "captions")
        self._return.setVisible(not docked and not self._ended)
        self._choice.setVisible(docked)
        self._choice.set_value(self._expanded)
        self._swap.setVisible(docked)
        self._swap.setEnabled(self._expanded is None)
        self._pop.setVisible(docked)
        self._pop.setEnabled(self._expanded != "panel")
        self.page_changed()
        self._apply_split_sizes()
