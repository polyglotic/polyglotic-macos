"""3212: Light mode caption top-bar border alignment, calm Light palette,
and crisp Light toolbar pills / high-contrast Stop button.

Proves the production path offscreen through real `CaptionWindow`,
`JoinedWindow`, `CaptionWindows`, and rendered pixels.
"""

from __future__ import annotations

from collections import Counter

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui_next.test_caption_window import window_of
from tests.ui_next.test_joined_window import THREE, areas, joined
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ui_next.caption.canvas import (
    BAR_CONTRAST,
    LIGHT_SHADOW_WIDTH,
    band_height,
    bar_ink,
)
from polyglotic_desktop.ui_next.caption_window import CaptionWindow, band_style
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.settings_popover import LIGHT_PALETTE
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.caption_window import (
    LIGHT_BACKING,
    LIGHT_ICON,
    LIGHT_PANEL,
    LIGHT_PLAYING,
    LIGHT_SAVED,
    LIGHT_TEXT,
    LIGHT_TRANSLATION,
    CaptionLook,
)
from polyglotic_desktop.ui_next.views.contrast import _mix, contrast, luminance


def _render(widget: QWidget) -> QImage:
    image = QImage(widget.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    widget.render(image, renderFlags=QWidget.RenderFlag.DrawChildren)
    return image


def _light_look() -> CaptionLook:
    return CaptionLook().with_panel("light", False)


def _unpremultiplied_hex(pixel: int) -> str:
    alpha = (pixel >> 24) & 0xFF
    if alpha == 0:
        return "#000000"
    r = min(255, round(((pixel >> 16) & 0xFF) * 255 / alpha))
    g = min(255, round(((pixel >> 8) & 0xFF) * 255 / alpha))
    b = min(255, round((pixel & 0xFF) * 255 / alpha))
    return f"#{r:02x}{g:02x}{b:02x}"


def test_light_caption_band_sits_flush_inside_painted_panel_with_no_overhang(
    qapp: QApplication,
) -> None:
    """Light mode's painted band and band widget stay strictly inside the
    panel rect inset by `LIGHT_SHADOW_WIDTH`, leaving zero overhang pixels in
    the outer shadow ring; Dark mode keeps its existing zero-inset geometry."""
    window = window_of(qapp, captions=2, look=_light_look())
    try:
        window.resize(520, 220)
        window.show()
        qapp.processEvents()

        # Baseline frame with band hidden: only the Light panel + its shadow ring.
        window.show_band(False)
        qapp.processEvents()
        without_band = _render(window.canvas)

        # Show the hover band on the Light panel.
        window.show_band(True)
        qapp.processEvents()
        with_band = _render(window.canvas)

        canvas = window.canvas
        band = window.band.geometry()
        inset = LIGHT_SHADOW_WIDTH

        # Band widget must sit strictly inside the painted Light panel border.
        assert band.x() >= canvas.x() + inset + placement.CORNER_ZONE
        assert (
            band.right() <= canvas.x() + canvas.width() - inset - placement.CORNER_ZONE
        )
        assert band.y() >= canvas.y() + inset + 1
        assert band.bottom() < canvas.y() + inset + band_height() + 1
        assert window.band_bottom() == inset + band_height()

        # Outer shadow ring (top, outer-left, outer-right) must have zero band
        # fill overhang beyond draw_panel's own shadow.
        width = canvas.width()
        band_span_y = min(canvas.height() - inset, inset + band_height() + 2)
        for y in range(1, inset):
            for x in range(1, width - 1):
                assert with_band.pixel(x, y) == without_band.pixel(x, y), (
                    f"top shadow overhang at ({x}, {y}): "
                    f"with={QColor.fromRgba(with_band.pixel(x, y)).getRgb()} "
                    f"without={QColor.fromRgba(without_band.pixel(x, y)).getRgb()}"
                )
        for y in range(1, band_span_y):
            for x in (*range(1, inset), *range(width - inset, width - 1)):
                assert with_band.pixel(x, y) == without_band.pixel(x, y), (
                    f"side shadow overhang at ({x}, {y}): "
                    f"with={QColor.fromRgba(with_band.pixel(x, y)).getRgb()} "
                    f"without={QColor.fromRgba(without_band.pixel(x, y)).getRgb()}"
                )

        # Dark mode keeps its existing un-inset geometry.
        window.set_look(CaptionLook())
        window.show_band(True)
        qapp.processEvents()
        dark_band = window.band.geometry()
        assert dark_band.x() == canvas.x() + placement.CORNER_ZONE
        assert dark_band.y() == canvas.y() + placement.EDGE_ZONE - 1
        assert window.band_bottom() == band_height()
    finally:
        window.close()


def test_joined_light_window_band_and_bar_preserve_inner_seam_and_inset_outer_edges(
    qapp: QApplication,
) -> None:
    """In a joined Light window, outer top/left/right edges inset cleanly for
    the drop shadow while joined inner seams stay flush with no gap."""
    windows = CaptionWindows(None, MIC, areas)
    try:
        windows.set_labels({APP: SourceLabel("Discord", "#4dd0e1")}, "You")
        windows.set_captioned(THREE[:2])
        windows.join()
        windows.set_look(_light_look())
        shell = joined(windows)
        shell.resize(760, 240)
        shell.show()
        qapp.processEvents()

        first, second = shell.columns
        shell.show_bands(False)
        qapp.processEvents()
        first_without = _render(first.canvas)
        second_without = _render(second.canvas)

        shell.show_bands(True)
        qapp.processEvents()
        first_with = _render(first.canvas)
        second_with = _render(second.canvas)

        inset = LIGHT_SHADOW_WIDTH
        # Outer left of first column and outer right of second column have no overhang.
        for y in range(1, inset):
            for x in range(1, first.canvas.width() - 1):
                assert first_with.pixel(x, y) == first_without.pixel(x, y)
            for x in range(1, second.canvas.width() - 1):
                assert second_with.pixel(x, y) == second_without.pixel(x, y)
        for y in range(1, inset + band_height()):
            for x in range(1, inset):
                assert first_with.pixel(x, y) == first_without.pixel(x, y)
            for x in range(second.canvas.width() - inset, second.canvas.width() - 1):
                assert second_with.pixel(x, y) == second_without.pixel(x, y)

        # Joined window's shared right-hand bar sits inside the Light panel border
        # and aligns vertically with the column bands.
        caption = shell.caption_rect()
        bar = shell.bar.geometry()
        assert bar.y() >= caption.y() + inset + 1
        assert bar.right() <= caption.right() - inset - placement.CORNER_ZONE
        assert bar.y() == first.band.geometry().y() == second.band.geometry().y()
    finally:
        windows.close()


def test_calm_light_panel_surface_and_popover_sync_preserve_dark_defaults() -> None:
    """Light panel uses a calmer, lower-glare surface synced with SettingsPopover
    while Dark defaults remain completely unchanged."""
    dark = CaptionLook()
    assert (dark.background, dark.original, dark.translation) == (
        "#0a0c10",
        "#ffffff",
        "#ffd76e",
    )

    # Calmer than the old glaring #f7f7f4 (luminance 0.928).
    assert LIGHT_PANEL != "#f7f7f4"
    assert luminance(LIGHT_PANEL) < 0.88
    assert LIGHT_PALETTE.surface == LIGHT_PANEL
    assert LIGHT_PALETTE.text == LIGHT_TEXT
    assert LIGHT_PALETTE.dim == LIGHT_ICON

    ink = bar_ink(LIGHT_PANEL)
    for bg in (LIGHT_PANEL, _mix("#000000", LIGHT_PANEL, LIGHT_BACKING)):
        assert contrast(LIGHT_TEXT, bg) >= 4.5
        assert contrast(LIGHT_TRANSLATION, bg) >= 4.5
        assert contrast(LIGHT_ICON, bg) >= BAR_CONTRAST
        assert contrast(ink.danger, bg) >= BAR_CONTRAST
    assert contrast(LIGHT_TEXT, LIGHT_SAVED) >= 4.5
    assert contrast(LIGHT_TEXT, LIGHT_PLAYING) >= 4.5


def test_light_toolbar_pills_and_stop_button_are_crisp_and_high_contrast(
    qapp: QApplication,
) -> None:
    """Light toolbar checked/hover pills replace muddy dark-grey slabs with
    crisp light fills & borders, and active `● Stop` renders high-contrast
    crimson rather than dark-mode coral."""
    light_ink = bar_ink(LIGHT_PANEL)
    dark_ink = bar_ink(CaptionLook().background)

    light_sheet = band_style(light_ink)
    dark_sheet = band_style(dark_ink)

    # Light mode removes muddy black slabs; Dark mode keeps its white translucent fills.
    assert "rgba(0,0,0,0.24)" not in light_sheet
    assert "rgba(0,0,0,0.12)" not in light_sheet
    assert "rgba(255,255,255,0.24)" in dark_sheet
    assert light_ink.danger != dark_ink.danger
    assert contrast(light_ink.danger, LIGHT_PANEL) >= BAR_CONTRAST
    assert contrast(dark_ink.danger, CaptionLook().background) >= BAR_CONTRAST

    window: CaptionWindow = window_of(qapp, captions=1, look=_light_look())
    try:
        window.resize(620, 220)
        window.record_button.setVisible(True)
        window.record_button.setChecked(True)
        window.mic_button.setVisible(True)
        window.mic_button.setChecked(True)
        window.controls["links"].setChecked(True)
        window.show_band(True)
        window.show()
        qapp.processEvents()

        # RecordButton must not hardcode dark-mode coral over Light mode.
        assert "#ff5050" not in window.record_button.styleSheet().lower()
        assert light_ink.danger in window.band.styleSheet().lower()

        # Render the active `● Stop` pill and verify high-contrast crimson text
        # on its crisp Light pill fill.
        stop_img = _render(window.record_button)
        counts = Counter(
            stop_img.pixel(x, y)
            for y in range(2, stop_img.height() - 2)
            for x in range(2, stop_img.width() - 2)
            if QColor.fromRgba(stop_img.pixel(x, y)).alpha() > 200
        )
        assert counts, "Stop button rendered no opaque pixels"
        pill_bg_hex = _unpremultiplied_hex(counts.most_common(1)[0][0])
        # Pill background must be crisp & light (not a muddy dark slab).
        assert luminance(pill_bg_hex) >= luminance(LIGHT_PANEL) - 0.02, pill_bg_hex

        # Strongest red glyph pixels (the ● dot / Stop text) must hit >= 4.5:1
        # against the rendered pill fill.
        reddest = sorted(
            (
                (QColor(h).red() - QColor(h).green(), contrast(h, pill_bg_hex), h)
                for p in counts
                for h in (_unpremultiplied_hex(p),)
                if QColor(h).red() > QColor(h).green() + 30
            ),
            reverse=True,
        )
        assert reddest, "Stop button rendered no red dot/text pixels"
        best_contrast = max(item[1] for item in reddest[:10])
        assert best_contrast >= BAR_CONTRAST, (best_contrast, reddest[:5], pill_bg_hex)

        # Checked Word links pill must use a crisp light fill, not a muddy dark slab.
        links_btn = window.buttons["links"]
        links_img = _render(links_btn)
        box = QRect(3, 3, max(1, links_img.width() - 6), max(1, links_img.height() - 6))
        link_counts = Counter(
            links_img.pixel(x, y)
            for y in range(box.top(), box.bottom() + 1)
            for x in range(box.left(), box.right() + 1)
            if QColor.fromRgba(links_img.pixel(x, y)).alpha() > 160
        )
        assert link_counts
        links_bg_hex = _unpremultiplied_hex(link_counts.most_common(1)[0][0])
        assert luminance(links_bg_hex) > luminance(LIGHT_PANEL), (
            links_bg_hex,
            LIGHT_PANEL,
        )
    finally:
        window.close()
