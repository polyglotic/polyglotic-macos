"""Local View menus through the running caption and side panel."""

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton
from tests.ui.fakes import MemorySettingsStore
from tests.ui_next.test_live_caption_transcript_parity import APP, TAIL_SEC, _interface
from tools.recorded_captions import clause, finished

from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM
from polyglotic_desktop.main import Interface
from polyglotic_desktop.ui_next.caption.view_menu import ViewingModePopover
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.render.caption_layout import LaidLine, LaidRow
from polyglotic_desktop.ui_next.render.caption_selection import Marked
from polyglotic_desktop.ui_next.side_panel import SidePanel


def _open(built: Interface, caption: CaptionWindow) -> SidePanel:
    caption.show_band(True)
    QTest.mouseClick(caption.buttons["transcript"], Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    panel = built.transcripts.side_panels.shown[caption]
    panel.dock_reveal.settle()
    QTest.mouseClick(panel.tabs["transcript"], Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    panel.dock_reveal.settle()
    assert panel.graphicsEffect() is None
    assert caption.isVisible() and panel.isVisible() and panel.canvas.isVisible()
    return panel


def _view(
    viewer: CaptionWindow | SidePanel,
    checked: str,
    choose: str | None = None,
    *,
    keyboard: bool = False,
    learning: bool = True,
) -> None:
    if isinstance(viewer, CaptionWindow):
        viewer.show_band(True)
        button = viewer.band.findChild(QToolButton, "caption_window.band.view")
    else:
        button = viewer.findChild(QToolButton, "caption.side_panel.view")
    assert button is not None and button.isVisible() and button.isEnabled()
    if keyboard:
        QTest.keyClick(button, Qt.Key.Key_Return)
    else:
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    popup = QApplication.activePopupWidget()
    assert isinstance(popup, ViewingModePopover)
    options = {row.text: row for row in popup.mode_buttons.values() if row.isVisible()}
    assert list(options)[:3] == ["Follow Settings", "Plain", "All word links"]
    if learning:
        assert (
            "Word links" in options
            and "Unknown words" in options
            and "Subtle" in options
        )
    else:
        assert "Word links" not in options
    assert [label for label, row in options.items() if row.isChecked()] == [checked]
    if choose is None:
        QTest.keyClick(popup, Qt.Key.Key_Escape)
    elif keyboard:
        QTest.keyClick(popup, Qt.Key.Key_Down)
        assert popup.focusWidget() is options[choose]
        QTest.keyClick(popup, Qt.Key.Key_Space)
    else:
        options[choose].clicked.emit()
    QApplication.processEvents()
    assert not popup.isVisible()


def _ink(image: QImage, row: LaidRow, at: QPointF) -> tuple[int, int, int]:
    """Brightest glyph interior in a single fully linked word on dark glass."""
    rect = row.layout.lineAt(0).naturalTextRect().translated(at.x(), at.y() + row.top)
    scale = image.devicePixelRatio()
    pixels = (
        image.pixelColor(x, y)
        for y in range(int(rect.top() * scale), int(rect.bottom() * scale))
        for x in range(int(rect.left() * scale), int(rect.right() * scale))
    )
    pixel = max(pixels, key=lambda c: c.red() + c.green() + c.blue())
    rgb = pixel.red(), pixel.green(), pixel.blue()
    assert max(rgb) > 150
    return rgb


def _paired(viewer: CaptionWindow | SidePanel) -> bool:
    if isinstance(viewer, CaptionWindow):
        image = viewer.canvas.grab().toImage()
        ((line, laid, box),) = viewer.canvas.placed
        at = box.topLeft()
    else:
        image = viewer.grab().toImage()
        ((line, laid, at),) = viewer.canvas.drawn
        at = at + QPointF(viewer.canvas.mapTo(viewer, QPoint()))
    assert str(line.caption_id) == "pair"
    assert [r.row.text for r in laid.rows] == ["montaña", "mountain"]
    said, meant = (_ink(image, row, at) for row in laid.rows)
    # White and yellow in Plain. Paired words share one colour, allowing
    # small differences in font smoothing and opacity between rows.
    return max(abs(a - b) for a, b in zip(said, meant, strict=True)) < 30


def test_caption_and_panel_keep_independent_views(qapp: QApplication) -> None:
    store = MemorySettingsStore(
        {
            "whole_system": True,
            "history_enabled": False,
            "word_links": WordLinks.ARROWS.value,
        }
    )
    with _interface(store) as (built, listener):
        built.windows.set_look(built.panels.look.value)
        caption = built.windows.windows[APP]
        panel = _open(built, caption)
        panel.canvas.motion_reduced = lambda: True
        now = caption.clock()
        caption.clock = lambda: now
        listener.caption_updated(
            finished(
                "pair",
                clause("montaña", "mountain", (("montaña", "mountain"),)),
                source=WHOLE_SYSTEM,
                language=Language("es"),
            )
        )
        built.windows.heard([WHOLE_SYSTEM])
        caption._tick()
        qapp.processEvents()
        caption.canvas.repaint()
        now += TAIL_SEC
        caption._tick()
        _view(caption, "Follow Settings", "Plain")
        _view(panel, "Follow Settings", "All word links")
        assert built.windows.look.word_links is WordLinks.ARROWS
        assert not _paired(caption) and _paired(panel)

        built.hub.open_caption_settings("word_links")
        qapp.processEvents()
        off = built.hub.settings.word_links.word_links.button_for(WordLinks.OFF)
        assert off is not None and off.isVisible()
        QTest.mouseClick(off, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert built.windows.look.word_links is WordLinks.OFF
        _view(caption, "Plain")
        _view(panel, "All word links")
        assert not _paired(caption) and _paired(panel)
        assert (
            not caption.canvas.engine.style.arrows and panel.canvas.engine.style.arrows
        )
        _view(panel, "All word links", "Plain")
        _view(caption, "Plain", "All word links")
        caption.canvas.repaint()
        now += TAIL_SEC
        caption._tick()
        assert _paired(caption) and not _paired(panel)
        assert built.windows.look.word_links is WordLinks.OFF


def test_follow_settings_resets_only_one_view(qapp: QApplication) -> None:
    store = MemorySettingsStore(
        {
            "whole_system": True,
            "history_enabled": False,
            "word_links": WordLinks.OFF.value,
        }
    )
    with _interface(store) as (built, _):
        caption = built.windows.windows[APP]
        panel = _open(built, caption)
        _view(caption, "Follow Settings", "All word links")
        _view(panel, "Follow Settings", "Plain", keyboard=True)
        assert (
            caption.canvas.engine.style.arrows and not panel.canvas.engine.style.arrows
        )
        _view(caption, "All word links", "Follow Settings")
        assert not caption.canvas.engine.style.arrows
        caption.controls["links"].trigger()
        qapp.processEvents()
        assert built.windows.look.word_links is WordLinks.ARROWS
        assert (
            caption.canvas.engine.style.arrows and not panel.canvas.engine.style.arrows
        )
        _view(caption, "Follow Settings")
        _view(panel, "Plain")

        # Closing the dock only hides it. Disposing the viewer ends the override.
        QTest.mouseClick(panel.close_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert not panel.isVisible()
        assert _open(built, caption) is panel
        _view(panel, "Plain")
        _view(caption, "Follow Settings", "Plain")
        built.transcripts.side_panels.close()
        qapp.processEvents()
        fresh = _open(built, caption)
        assert fresh is not panel
        _view(fresh, "Follow Settings")
        _view(caption, "Plain")
        assert (
            fresh.canvas.engine.style.arrows and not caption.canvas.engine.style.arrows
        )
        caption.controls["links"].trigger()
        qapp.processEvents()
        assert built.windows.look.word_links is WordLinks.OFF
        assert not fresh.canvas.engine.style.arrows


def test_view_menus_dismiss_with_host_and_panel_button_follows_tab(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore({"whole_system": True, "history_enabled": False})
    with _interface(store) as (built, _):
        caption = built.windows.windows[APP]
        panel = _open(built, caption)
        panel_btn = panel.findChild(QToolButton, "caption.side_panel.view")
        assert panel_btn is not None and panel_btn.isVisible()
        for tab in ("words", "saved"):
            QTest.mouseClick(panel.tabs[tab], Qt.MouseButton.LeftButton)
            qapp.processEvents()
            assert not panel_btn.isVisible()
        QTest.mouseClick(panel.tabs["transcript"], Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert panel_btn.isVisible()

        QTest.mouseClick(panel_btn, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert isinstance(QApplication.activePopupWidget(), ViewingModePopover)
        QTest.mouseClick(panel.close_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert not panel.isVisible()
        assert not panel.local_view.opened
        assert QApplication.activePopupWidget() is None

        caption.show_band(True)
        band_btn = caption.band.findChild(QToolButton, "caption_window.band.view")
        assert band_btn is not None and band_btn.isVisible()
        QTest.mouseClick(band_btn, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert isinstance(QApplication.activePopupWidget(), ViewingModePopover)
        assert caption.settings_open
        caption._band.leave()
        qapp.processEvents()
        assert caption.band.isVisible() and caption.local_view.opened
        caption.show_band(False)
        qapp.processEvents()
        assert not caption.local_view.opened
        assert not caption.settings_open
        assert QApplication.activePopupWidget() is None


def test_caption_partner_hover_follows_local_view(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = MemorySettingsStore(
        {
            "whole_system": True,
            "history_enabled": False,
            "word_links": WordLinks.OFF.value,
        }
    )
    with _interface(store) as (built, listener):
        built.windows.set_look(built.panels.look.value)
        caption = built.windows.windows[APP]
        now = caption.clock()
        caption.clock = lambda: now
        listener.caption_updated(
            finished(
                "pair",
                clause("montaña", "mountain", (("montaña", "mountain"),)),
                source=WHOLE_SYSTEM,
                language=Language("es"),
            )
        )
        built.windows.heard([WHOLE_SYSTEM])
        caption._tick()
        qapp.processEvents()
        caption.canvas.repaint()
        now += TAIL_SEC
        caption._tick()
        fills: list[Marked] = []
        original_fill = caption.canvas._paint.fill

        def record_fill(
            painter: QPainter,
            laid: LaidLine,
            at: QPointF,
            marked: Marked,
            color: QColor,
        ) -> None:
            fills.append(marked)
            original_fill(painter, laid, at, marked, color)

        monkeypatch.setattr(caption.canvas._paint, "fill", record_fill)

        # Global Settings OFF + local All word links must still tint the partner.
        _view(caption, "Follow Settings", "All word links")
        ((line, _laid, _box),) = caption.canvas.placed
        caption.canvas.hovered = Marked(line.key, 0, 0, len("montaña"))
        fills.clear()
        caption.canvas.grab()
        assert [m.row for m in fills] == [0, 0, 1]

        # Global Settings ARROWS + local Plain must not tint the partner.
        built.hub.open_caption_settings("word_links")
        qapp.processEvents()
        arrows = built.hub.settings.word_links.word_links.button_for(WordLinks.ARROWS)
        assert arrows is not None and arrows.isVisible()
        QTest.mouseClick(arrows, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert built.windows.look.word_links is WordLinks.ARROWS
        _view(caption, "All word links", "Plain")
        ((line, _laid, _box),) = caption.canvas.placed
        caption.canvas.hovered = Marked(line.key, 0, 0, len("montaña"))
        fills.clear()
        caption.canvas.grab()
        assert [m.row for m in fills] == [0]
