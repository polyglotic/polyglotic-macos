"""A fixed scrollback anchor survives the Caption Window's hover band."""

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QEnterEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tests.ui_next.made_up import EN, ZH, at_one_moment, finished_updates
from tests.ui_next.paint_detector import RowObservation, RowTrackKey, capture_frame
from tools.recorded_captions import APP

from polyglotic_desktop.core.listening.captions import Clause
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.main import new_interface, wire_caption_windows
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.caption_window import band_height


def _until(done: Callable[[], bool], timeout_ms: int = 2000) -> bool:
    for _ in range(timeout_ms // 10):
        if done():
            return True
        QTest.qWait(10)
    return done()


def test_hiding_the_hover_band_restores_the_same_scrolled_bilingual_rows(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore({"learning": "en", "targets": ["zh"]})
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    built.windows.set_captioned([("Synthetic browser", APP)])
    window = built.windows.windows["Synthetic browser"]
    at_one_moment(window)
    updates = finished_updates(6, source=window.source)
    english = (
        "We stayed up discussing how to solve the problem before the workers arrived. "
        "A friend brought over food and repeated the plan. It was a crisis, you know."
    )
    chinese = (
        "\u6211\u5011\u901a\u5bb5\u8a0e\u8ad6\u600e\u9ebc\u89e3\u6c7a\u9019\u500b\u554f\u984c\u3002"
        "\u5728\u5de5\u4eba\u5230\u9054\u4e4b\u524d\uff0c\u670b\u53cb\u5e36\u4e86\u5403\u7684\u904e\u4f86\u3002"
        "\u4ed6\u53c8\u5411\u5927\u5bb6\u91cd\u8907\u8b1b\u4e86\u4e00\u904d\u6574\u500b\u8a08\u756b\u3002"
        "\u4f60\u77e5\u9053\u5427\uff0c\u7576\u6642\u7684\u60c5\u6cc1\u771f\u7684\u5f88\u5371\u96aa\u3002"
    ) * 3
    try:
        window.pointer = lambda: QPoint(-10_000, -10_000)
        window.resize(410, 360)
        window.show()
        for index, update in enumerate(updates):
            clause = (
                Clause(english, {ZH: chinese})
                if index == 3
                else Clause(
                    f"Short caption {index}",
                    {ZH: "\u7c21\u77ed\u7684\u53e5\u5b50\u3002"},
                )
            )
            desktop.feed.apply(
                replace(update, language=EN, languages_heard=(EN,), clauses=(clause,))
            )

        qapp.processEvents()
        QApplication.sendEvent(window, QEvent(QEvent.Type.Leave))
        assert _until(lambda: not window.band_shown)
        target = next(
            line.key
            for line in window.view.lines
            if line.caption_id == updates[3].caption_id
        )
        pos = QPointF(10, 60)
        global_pos = QPointF(window.mapToGlobal(pos.toPoint()))

        def painted() -> dict[RowTrackKey, RowObservation]:
            frame, _ = capture_frame(window, 0, 0)
            return {
                key: observation
                for key, observation in frame.rows.items()
                if key[0] == target and observation.inked
            }

        before: dict[RowTrackKey, RowObservation] = {}
        held = None
        for _ in range(500):
            event = QWheelEvent(
                pos,
                global_pos,
                QPoint(),
                QPoint(0, 2),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            )
            QApplication.sendEvent(window, event)
            anchor = window.view.scroll.anchor
            if anchor is None or anchor.key != target:
                continue
            observed = painted()
            sources = [
                row for key, row in observed.items() if key[2] is RowKind.ORIGINAL
            ]
            meanings = [
                row for key, row in observed.items() if key[2] is RowKind.TRANSLATION
            ]
            if (
                sources
                and meanings
                and max(row.top for row in sources) < band_height() + 1
                and any(row.top > band_height() + 1 for row in meanings)
            ):
                before, held = observed, anchor
                break
        assert before and held is not None, (
            "could not put the tall original above the hover band"
        )

        window.pointer = global_pos.toPoint
        QApplication.sendEvent(window, QEnterEvent(pos, pos, global_pos))
        assert _until(lambda: window.band_shown)
        during = painted()
        window.pointer = lambda: QPoint(-10_000, -10_000)
        QApplication.sendEvent(window, QEvent(QEvent.Type.Leave))
        assert _until(lambda: not window.band_shown)
        assert window.view.scroll.anchor == held
        after = painted()
        # DECISIONS #379: hovering the band clips the rows under it (the upper
        # originals here) while leaving lower translation rows rendered, then
        # restores the full scrolled state identically once the band closes.
        source_keys = {key for key in before if key[2] is RowKind.ORIGINAL}
        assert source_keys - during.keys(), (
            "the band did not actually occlude the pair's upper rows"
        )
        assert before.keys() <= after.keys(), (
            "rows stayed gone after the band closed",
            sorted(before.keys() - after.keys()),
        )
        assert all(abs(before[key].top - after[key].top) < 0.5 for key in before)
    finally:
        built.close()
        desktop.close()
