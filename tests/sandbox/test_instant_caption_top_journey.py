"""2464: the application-built Instant window starts at a whole caption."""

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tests.ui_next.made_up import EN, finished_updates

from polyglotic_desktop.core.listening.captions import Clause
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.main import new_interface, wire_caption_windows
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.recorded_captions import APP


def _visible_pairs(window: object) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    """Caption identity plus clause identity for rows with painted pixels."""
    canvas = window.canvas  # type: ignore[attr-defined]
    originals: set[tuple[int, int]] = set()
    translations: set[tuple[int, int]] = set()
    for line, laid, rect in canvas.placed:
        for row in laid.rows:
            bottom = rect.top() + row.top + row.layout.boundingRect().bottom()
            if bottom <= canvas.clear_top + 0.01:
                continue
            identity = (line.key, row.row.clause)
            (originals if row.row.kind is RowKind.ORIGINAL else translations).add(
                identity
            )
    return originals, translations


def test_instant_feed_resize_keeps_each_top_translation_with_its_original(
    qapp: QApplication,
) -> None:
    """Drive app feed -> main wiring -> real Instant window and its paints."""
    store = MemorySettingsStore({"learning": "zh", "targets": ["en"]})
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    source = APP
    built.windows.set_captioned([("Synthetic browser", source)])
    window = built.windows.windows["Synthetic browser"]
    updates = finished_updates(8, source=window.source)
    translations_seen: set[tuple[int, int]] = set()
    try:
        built.hub.window.resize(960, 680)
        built.hub.window.show()
        assert not built.hub.window.grab().isNull()
        window.show()
        for number, update in enumerate(updates):
            original = f"Original caption {number} " + "wrap these words " * (
                number + 1
            )
            translation = f"Translation {number} " + "keeps its pair " * (number + 1)
            desktop.feed.apply(
                replace(
                    update,
                    clauses=(
                        Clause(original, {} if number == 7 else {EN: translation}),
                    ),
                )
            )
        qapp.processEvents()

        # The final translation arrives after its already-rendered original.
        desktop.feed.apply(
            replace(
                updates[-1],
                clauses=(
                    Clause(
                        "Original caption 7 " + "wrap these words " * 8,
                        {EN: "Translation 7 " + "keeps its pair " * 8},
                    ),
                ),
            )
        )
        qapp.processEvents()

        for width in (300, 900):
            for height in range(150, 330, 7):
                window.resize(width, height)
                frame = window.grab()
                assert not frame.isNull() and frame.size() == window.size()
                originals, translations = _visible_pairs(window)
                assert translations <= originals, (width, height)
                translations_seen.update(translations)

        assert translations_seen, "hiding every translation must not satisfy the proof"
        window.canvas.scroll_by(400)
        window.grab()
        assert not window.view.scroll.following
        QTest.keyClick(window, Qt.Key.Key_End)
        window.grab()
        assert window.view.scroll.following
        originals, translations = _visible_pairs(window)
        assert originals and translations <= originals
    finally:
        built.close()
        desktop.close()


def test_an_oversized_translation_uses_the_space_below_its_original(
    qapp: QApplication,
) -> None:
    """Drive the app-built Instant window and inspect the grabbed row bounds."""
    store = MemorySettingsStore({"learning": "zh", "targets": ["en"]})
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    built.windows.set_captioned([("Synthetic browser", APP)])
    window = built.windows.windows["Synthetic browser"]
    update = finished_updates(1, source=window.source)[0]
    try:
        window.resize(420, 330)
        window.show()
        desktop.feed.apply(
            replace(
                update,
                clauses=(
                    Clause("Short original", {EN: "Synthetic translation wraps " * 60}),
                ),
            )
        )
        qapp.processEvents()
        frame = window.grab()
        assert not frame.isNull() and frame.size() == window.size()

        canvas = window.canvas
        _, laid, placed = canvas.placed[-1]
        assert laid.height > canvas.height()
        visible = []
        for row in laid.rows:
            at = placed.top() + row.top
            for index in range(row.layout.lineCount()):
                ink = row.layout.lineAt(index).naturalTextRect()
                if (
                    canvas.clear_top <= at + ink.top()
                    and at + ink.bottom() <= canvas.height()
                ):
                    visible.append(row.row.kind)
        assert visible and visible[0] is RowKind.ORIGINAL
        assert visible.count(RowKind.TRANSLATION) >= 2
    finally:
        built.close()
        desktop.close()
