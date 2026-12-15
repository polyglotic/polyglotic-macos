"""Live session return strips in the main window (sidebar + top bar)."""

from __future__ import annotations

from collections.abc import Sequence
from functools import partial

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPaintEvent
from PySide6.QtWidgets import QApplication, QMenu, QPushButton, QWidget

from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import WrapButton
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.glyphs import paint as paint_glyph

SIDEBAR_LIVE_DOT_PX = 7
"""Logical pixels (range 5–10) for the live indicator dot on the sidebar strip."""


def _tr(text: str) -> str:
    return QApplication.translate("MainWindow", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("MainWindow", text, None, n)


def _paint_live_chrome(
    widget: QWidget,
    *,
    dot_x: int,
    chev_size: int,
    chev_right: int,
    bottom_margin: int = 0,
) -> None:
    theme = style.current()
    dot = max(SIDEBAR_LIVE_DOT_PX, round(SIDEBAR_LIVE_DOT_PX * style.text_scale()))
    body_h = widget.height() - bottom_margin
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(theme["SUCCESS"]))
    painter.drawEllipse(QRectF(dot_x, (body_h - dot) / 2, dot, dot))
    paint_glyph(
        painter,
        Glyph.CHEVRON_RIGHT,
        QRectF(
            widget.width() - chev_right, (body_h - chev_size) / 2, chev_size, chev_size
        ),
        QColor(theme["TEXT_DIM"]),
    )
    painter.end()


class SidebarLiveStrip(WrapButton):
    """Status strip above Home while captioning (1017 §3); hidden when idle."""

    def __init__(self, name: str = "sidebar.live_strip") -> None:
        super().__init__()
        self.source_key = ""
        self.setObjectName(name)
        self.setProperty("liveStrip", True)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        _paint_live_chrome(
            self,
            dot_x=style.px(12),
            chev_size=style.px(12),
            chev_right=style.px(18),
            bottom_margin=8,
        )


class LiveSessionBar(QPushButton):
    """Top live bar shown on non-session pages while a session runs (3041)."""

    source_chosen = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("main_window.live_bar")
        self.setProperty("liveBar", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._entries: tuple[tuple[str, str], ...] = ()
        self.clicked.connect(self._activated)
        self.hide()

    def set_entries(self, entries: Sequence[tuple[str, str]]) -> None:
        self._entries = tuple(entries)
        if not self._entries:
            self.setText("")
            self.setAccessibleName("")
            self.setToolTip("")
            return
        if len(self._entries) == 1:
            _, text = self._entries[0]
            self.setText(style.button_text(text))
            self.setAccessibleName(text)
            self.setToolTip(_tr("Return to {name}").format(name=text))
        else:
            count = len(self._entries)
            label_text = _trn("%n live session(s)", count)
            self.setText(style.button_text(label_text))
            self.setAccessibleName(label_text)
            self.setToolTip(_tr("Choose a live session to return to"))

    def _activated(self) -> None:
        if not self._entries:
            return
        if len(self._entries) == 1:
            self.source_chosen.emit(self._entries[0][0])
            return
        menu = QMenu(self)
        menu.setObjectName("main_window.live_bar_menu")
        for key, text in self._entries:
            menu.addAction(
                style.button_text(text), partial(self.source_chosen.emit, key)
            )
        try:
            menu.exec(self.mapToGlobal(self.rect().bottomLeft()))
        finally:
            menu.deleteLater()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        _paint_live_chrome(
            self,
            dot_x=style.px(14),
            chev_size=style.px(13),
            chev_right=style.px(22),
        )
