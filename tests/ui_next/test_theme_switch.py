"""Switch the window theme through Settings while caption tools are in use."""

from collections.abc import Iterator
from contextlib import contextmanager

from PySide6.QtCore import QEvent, QObject, QPoint, Qt
from PySide6.QtGui import QColor, QPalette, QWindow
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QWidget
from tests.ui_next.test_caption_panel import APP, DARK, LIGHT, _app

from polyglotic_desktop.main.window_wiring import wire_transcripts
from polyglotic_desktop.ui import theme
from polyglotic_desktop.ui_next.settings_popover import DARK_PALETTE, LIGHT_PALETTE
from polyglotic_desktop.ui_next.unlock_spot import REST_LOOKS
from polyglotic_desktop.ui_next.views.lookup import LookupContext, WordAt
from polyglotic_desktop.ui_next.views.placement import Rect


class _Windows(QObject):
    def __init__(self, hidden: QWidget | None = None) -> None:
        super().__init__()
        self.hidden = hidden
        self.events: list[tuple[str, str]] = []

    @contextmanager
    def during(self, app: QApplication) -> Iterator[None]:
        app.installEventFilter(self)
        try:
            yield
            app.processEvents()
            app.processEvents()
        finally:
            app.removeEventFilter(self)
        assert self.events == []

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind in (QEvent.Type.Show, QEvent.Type.WinIdChange, QEvent.Type.Polish):
            if kind == QEvent.Type.Polish:
                if isinstance(watched, QMenu) or watched is self.hidden:
                    self.events.append((watched.metaObject().className(), kind.name))
            elif isinstance(watched, QWindow) or (
                isinstance(watched, QWidget) and watched.isWindow()
            ):
                self.events.append((watched.metaObject().className(), kind.name))
        return False


def test_theme_switch_keeps_auxiliary_windows_quiet(qapp: QApplication) -> None:
    with _app() as app:
        hub, transcripts = app.hub, app.transcripts
        wire_transcripts(transcripts, hub.desktop)
        page = hub.settings
        page.caption_panel.buttons[2].click()
        caption = app.windows.windows[APP]
        spot = caption.unlock_spot
        position = QPoint(-1, -1)
        caption.pointer = lambda: position
        hub.desktop.lock_windows.setChecked(True)
        corner = caption._layout.lock_spot()
        assert corner is not None
        spot.look()
        position = corner.center()
        for _ in range(REST_LOOKS):
            spot.look()
        assert spot.button is not None and spot.shown
        spot.button.click()
        assert not spot.shown
        transcripts.show(APP)
        transcript = transcripts.shown[APP]
        transcripts.side_panels.toggle(APP)
        panel = transcripts.side_panels.shown[caption]
        caption.buttons["settings"].click()
        popover = caption.popover
        assert popover is not None
        caption.close_settings()
        page.show_section("app_language")
        info = page.language_info
        info.click()
        info.hide_note()
        combo = page.language_picker
        popup = combo.view().window()
        dialog = QDialog(hub.window)
        dialog.ensurePolished()
        light_sheet = dialog.styleSheet()
        assert light_sheet == hub.window.sheet
        card = app.windows.card
        assert card is not None
        transcript._strip.build_secondary_controls()
        qapp.processEvents()

        def check_combo_selection() -> None:
            combo.showPopup()
            view = combo.view()
            palette = view.palette()
            marker = QColor(hub.window.theme["MARKER"])
            assert palette.color(QPalette.ColorRole.Highlight) == marker
            assert palette.color(QPalette.ColorRole.HighlightedText) == QColor(
                hub.window.theme["TEXT"]
            )
            row = view.visualRect(view.currentIndex())
            image = view.viewport().grab().toImage()
            assert (
                image.pixelColor(2, round(row.center().y() * image.devicePixelRatio()))
                == marker
            )
            combo.hidePopup()

        check_combo_selection()
        watch = _Windows()
        for index, dark in enumerate((True, False, True, False, True)):
            if index == 1:
                card.pin(
                    WordAt(
                        "casa",
                        LookupContext("Mi casa."),
                        (3, 7),
                        Rect(500, 800, 40, 30),
                        Rect(300, 798, 800, 34),
                        Rect(0, 0, 1920, 1040),
                        (1, 0, 3, 7),
                        language="es",
                    ),
                    caption,
                )
                caption.buttons["settings"].click()
                qapp.processEvents()
            with watch.during(qapp):
                page.window_theme.buttons[2 if dark else 1].click()
            assert not spot.shown and not caption.tips.label.isVisible()
            assert not any(w.isVisible() for w in (popup, dialog, info.note))
            assert dialog.styleSheet() == light_sheet
            assert hub.window.theme.dark is dark
            assert caption.canvas.ink.panel == (DARK if dark else LIGHT)
            assert transcript.isVisible() and transcript.colors.light is not dark
            assert panel.isVisible() and panel.canvas.colors.light is not dark
            assert panel.docked_glass
            background = DARK if dark else LIGHT
            assert f"QMenu, QToolTip {{ background: {background};" in panel.styleSheet()
            assert (
                f"QMenu {{ background: {hub.window.theme['SURFACE']};"
                in panel.styleSheet()
            )
            if index == 0:
                check_combo_selection()
            if index:
                assert card.isVisible() and popover.isVisible()
                expected = DARK_PALETTE if dark else LIGHT_PALETTE
                assert expected.text in popover.styleSheet()
                image = card.grab().toImage()
                assert image.pixelColor(image.width() // 2, 4).name() == (
                    "#191d24" if dark else "#ffffff"
                )
            else:
                assert not popover.isVisible() and not card.isVisible()
                assert LIGHT_PALETTE.text in popover.styleSheet()
        previous = theme.os_mode
        mode = "light"
        theme.os_mode = lambda: mode
        try:
            with watch.during(qapp):
                page.window_theme.buttons[0].click()
            assert transcript.colors.light
            transcript.hide()
            before = transcript.styleSheet()
            mode = "dark"
            with watch.during(qapp):
                qapp.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Dark)
            assert not transcript.isVisible() and transcript.styleSheet() == before
            transcripts.show(APP)
            assert transcript.isVisible() and not transcript.colors.light
            assert "#11151d" in transcript.styleSheet()
        finally:
            theme.os_mode = previous
        dialog.show()
        assert dialog.styleSheet() == hub.window.sheet != light_sheet
        dialog.close()
        info.click()
        assert info.note.isVisible() and "#1f2532" in info.note.styleSheet()
        info.hide_note()
        combo.showPopup()
        assert popup.isVisible()
        combo.hidePopup()
        hub.window.deleteLater()


def test_hidden_transcript_waits_for_show_to_apply_text_size_and_theme(
    qapp: QApplication,
) -> None:
    with _app() as app:
        hub, transcripts = app.hub, app.transcripts
        wire_transcripts(transcripts, hub.desktop)
        transcripts.show(APP)
        window = transcripts.shown[APP]
        window._strip.build_secondary_controls()
        qapp.processEvents()
        window.hide()
        sheet, width = window.styleSheet(), window.tag.minimumWidth()
        try:
            with _Windows(window).during(qapp):
                hub.settings.window_theme.buttons[2].click()
                hub.settings.text_size.choose("largest")
            assert window.isHidden() and window.styleSheet() == sheet
            assert window.tag.minimumWidth() == width
            transcripts.show(APP)
            assert window.isVisible() and "#11151d" in window.styleSheet()
            assert window.tag.minimumWidth() > width
        finally:
            hub.settings.text_size.choose("normal")
            hub.window.deleteLater()
