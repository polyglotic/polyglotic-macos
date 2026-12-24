"""Regression tests for CaptionLayout vertical bounds and shaped QTextLine parity."""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtGui import QFont, QFontMetricsF, QTextLayout, QTextLine
from PySide6.QtWidgets import QApplication
from tests.ui_next.made_up import EN
from tests.ui_next.test_caption_window import window_of
from tools.recorded_captions import APP, FRUIT, OKAY, WEEKEND, finished

from polyglotic_desktop.core.listening.display import DisplayOptions, WordLinks
from polyglotic_desktop.ui_next.render import caption_layout
from polyglotic_desktop.ui_next.render.caption_layout import (
    CaptionLayout,
    CaptionStyle,
    LaidLine,
)
from polyglotic_desktop.ui_next.render.caption_surface import PAD
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Line
from polyglotic_desktop.ui_next.views.flow import FlowOptions

ROWS = FlowOptions()
PAIRED = FlowOptions(share=True, split=True)


def _line_of(update: object) -> Line:
    view = CaptionLines(
        (APP,), EN, keep=10, options=DisplayOptions(word_links=WordLinks.OFF)
    )
    view.set_models(True)
    view.apply(update)  # type: ignore[arg-type]
    return view.lines[-1]


def _shaped_bottom(laid: LaidLine) -> float:
    return max(
        (
            row.top + row.layout.lineAt(k).y() + row.layout.lineAt(k).height()
            for row in laid.rows
            for k in range(row.layout.lineCount())
        ),
        default=0.0,
    )


class _ShorterFontMetrics:
    """QFontMetricsF stand-in that under-reports line height relative to QTextLine."""

    def __init__(
        self,
        font: QFont,
        *,
        height_shortfall: float,
        ascent_shortfall: float = 0.0,
    ) -> None:
        self._real = QFontMetricsF(font)
        self._height_shortfall = height_shortfall
        self._ascent_shortfall = ascent_shortfall

    def ascent(self) -> float:
        return self._real.ascent() - self._ascent_shortfall

    def height(self) -> float:
        return self._real.height() - self._height_shortfall

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


class _TallerTextLine:
    """QTextLine proxy reporting a taller shaped line than the primary font sample."""

    def __init__(self, real: QTextLine, extra_height: float) -> None:
        self._real = real
        self._extra_height = extra_height

    def height(self) -> float:
        return self._real.height() + self._extra_height

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


class _TallerFallbackLayout(QTextLayout):
    """QTextLayout whose caption rows report a taller shaped QTextLine than the sample."""

    extra_height: float = 1.8

    def __init__(self, text: str = "", font: QFont | None = None) -> None:
        if font is None:
            super().__init__(text)
        else:
            super().__init__(text, font)
        self._is_sample = text == "Ágyj"

    def lineAt(self, i: int) -> Any:
        real = super().lineAt(i)
        if self._is_sample:
            return real
        return _TallerTextLine(real, self.extra_height)


@pytest.mark.parametrize("flow", [ROWS, PAIRED])
@pytest.mark.parametrize("clauses", [(FRUIT,), (WEEKEND, OKAY)])
def test_paired_caption_layout_contains_shaped_lines_and_breaks(
    qapp: QApplication, flow: FlowOptions, clauses: tuple[Any, ...]
) -> None:
    """Laid height and final break always contain every shaped QTextLine."""
    del qapp
    line = _line_of(finished("a", *clauses))
    engine = CaptionLayout(CaptionStyle(flow=flow))
    laid = engine.laid(line, 520, 1.0)
    assert laid.rows
    assert laid.breaks
    assert _shaped_bottom(laid) <= laid.height
    assert laid.breaks[-1] >= laid.height


def test_flow_font_expands_when_shaped_line_exceeds_font_metrics(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When QTextLine is taller than QFontMetricsF, _FlowFont preserves full row height."""
    del qapp
    line = _line_of(finished("a", WEEKEND, OKAY))
    style = CaptionStyle(flow=PAIRED, link_room=False)
    baseline = CaptionLayout(style).laid(line, 520, 1.0)

    monkeypatch.setattr(
        caption_layout,
        "QFontMetricsF",
        lambda font: _ShorterFontMetrics(
            font, height_shortfall=2.5, ascent_shortfall=0.5
        ),
    )

    laid = CaptionLayout(style).laid(line, 520, 1.0)
    assert laid.height >= baseline.height - 1e-6
    assert _shaped_bottom(laid) <= laid.height
    assert laid.breaks[-1] >= laid.height
    assert len(laid.breaks) == len(baseline.breaks)

    # Stacked rows never overlap even when QFontMetricsF under-reports by > row_gap.
    for first, second in zip(laid.rows, laid.rows[1:], strict=False):
        if second.top > first.top:
            first_bottom = max(
                first.top + first.layout.lineAt(k).y() + first.layout.lineAt(k).height()
                for k in range(first.layout.lineCount())
            )
            assert second.top >= first_bottom - 1e-6


def test_flowed_clamps_height_and_last_break_when_fallback_line_exceeds_sample(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A glyph-fallback row taller than the sample expands height without adding breaks
    and stays inside the canvas foot."""
    single_line = _line_of(finished("a", FRUIT))
    two_clause = _line_of(finished("b", WEEKEND, OKAY))
    style = CaptionStyle(flow=PAIRED, link_room=False)
    base_single = CaptionLayout(style).laid(single_line, 640, 1.0)
    base_two = CaptionLayout(style).laid(two_clause, 640, 1.0)

    from polyglotic_desktop.ui_next.render import caption_flow

    monkeypatch.setattr(caption_layout, "QTextLayout", _TallerFallbackLayout)
    monkeypatch.setattr(caption_flow, "QTextLayout", _TallerFallbackLayout)

    for line, baseline in ((single_line, base_single), (two_clause, base_two)):
        laid = CaptionLayout(style).laid(line, 640, 1.0)
        bottom = _shaped_bottom(laid)
        assert bottom > baseline.height + 1.0
        assert laid.height == pytest.approx(bottom)
        assert laid.breaks[-1] >= laid.height
        assert len(laid.breaks) == len(baseline.breaks)

    now = [0.0]
    window = window_of(qapp, captions=0, look=CaptionLook())
    try:
        window.clock = lambda: now[0]
        window.resize(640, 220)
        qapp.processEvents()
        window.receive(finished("c", FRUIT))
        for _ in range(120):
            now[0] += 1 / 60
            window._tick()
            window.canvas.repaint()
            if not window.arriving and window.canvas.glide.to(now[0]) == 0.0:
                break
        assert not window.arriving and window.canvas.glide.to(now[0]) == 0.0
        foot = PAD + window.canvas._view_height()
        assert window.canvas.placed
        for _, laid, rect in window.canvas.placed:
            for row in laid.rows:
                for k in range(row.layout.lineCount()):
                    part = row.layout.lineAt(k)
                    y1 = rect.top() + row.top + part.y() + part.height()
                    assert y1 <= foot + 0.5
    finally:
        window.close()
