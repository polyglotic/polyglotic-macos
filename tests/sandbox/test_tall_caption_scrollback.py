"""Real viewport proof for deliberate scroll through an oversized pair."""

from dataclasses import dataclass, replace

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tests.ui_next.made_up import EN, ZH, at_one_moment, finished_updates
from tests.ui_next.paint_detector import capture_frame
from tools.recorded_captions import APP

from polyglotic_desktop.core.listening.captions import Clause
from polyglotic_desktop.core.listening.display import LongLines, RowKind
from polyglotic_desktop.main import new_interface, wire_caption_windows
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.caption_surface import PAD

WHEEL_DELTA = 15
WHEEL_STEPS = 110
# Upper cap for upward wheel travel (steps, 6 px each) so taller OS font
# metrics (e.g. macOS PingFang SC) clear an oversized pair without looping
# unboundedly if scroll stops advancing.
MAX_WHEEL_STEPS = 320

_TALL_ORIGINAL = (
    "We stayed up discussing how to solve the problem before the "
    "workers arrived. A friend brought over food and repeated the "
    "plan so everyone could hear. It was a crisis, you know."
)
_TALL_TRANSLATION_CHUNK = (
    "\u6211\u5011\u901a\u5bb5\u8a0e\u8ad6\u600e\u9ebc\u89e3\u6c7a\u9019\u500b\u554f\u984c\u3002"
    "\u5728\u5de5\u4eba\u5230\u9054\u4e4b\u524d\uff0c\u670b\u53cb\u5e36\u4e86\u5403\u7684\u904e\u4f86\u3002"
    "\u4ed6\u53c8\u5411\u5927\u5bb6\u91cd\u8907\u8b1b\u4e86\u4e00\u904d\u6574\u500b\u8a08\u756b\u3002"
    "\u4f60\u77e5\u9053\u5427\uff0c\u7576\u6642\u7684\u60c5\u6cc1\u771f\u7684\u5f88\u5371\u96aa\u3002"
)


@dataclass(frozen=True, slots=True)
class _ScrollbackResult:
    size: float
    canvas_height: int
    up_steps: int


def _run_oversized_scrollback(
    qapp: QApplication,
    newer_count: int,
    long_lines: LongLines,
    *,
    translation_repeats: int,
) -> _ScrollbackResult:
    """Send a real Instant feed and track painted wraps over wheel movements."""
    store = MemorySettingsStore(
        {"learning": "en", "targets": ["zh"], "long_lines": long_lines.value}
    )
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    built.windows.set_captioned([("Synthetic browser", APP)])
    window = built.windows.windows["Synthetic browser"]
    at_one_moment(window)
    tall_index = 3
    updates = finished_updates(tall_index + 1 + newer_count, source=window.source)
    try:
        assert window.line_choices.long_lines is long_lines
        window.resize(410, 364)
        window.show()
        for index, update in enumerate(updates):
            if index == tall_index:
                original = _TALL_ORIGINAL
                translation = _TALL_TRANSLATION_CHUNK * translation_repeats
            else:
                original = f"Short caption number {index}"
                translation = "\u53e6\u4e00\u500b\u7c21\u77ed\u7684\u53e5\u5b50\u3002"
            desktop.feed.apply(
                replace(
                    update,
                    language=EN,
                    languages_heard=(EN,),
                    clauses=(Clause(original, {ZH: translation}),),
                )
            )
        qapp.processEvents()

        key = next(
            line.key
            for line in window.view.lines
            if line.caption_id == updates[tall_index].caption_id
        )
        canvas = window.canvas
        wpos = QPointF(10, 80)
        global_pos = QPointF(window.mapToGlobal(wpos.toPoint()))
        foot = float(canvas.height() - PAD)
        size: float | None = None
        saw_pair = continuations = ordinary_pairs = 0
        previous = None
        drifts: list[tuple[int, float, float]] = []
        gaps: list[tuple[int, list[int]]] = []
        blank: list[int] = []
        frame = 0

        def record_frame(direction: int | None) -> None:
            nonlocal frame, size, saw_pair, continuations, ordinary_pairs, previous
            if direction is not None:
                event = QWheelEvent(
                    wpos,
                    global_pos,
                    QPoint(),
                    QPoint(0, direction * WHEEL_DELTA),
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                    Qt.ScrollPhase.NoScrollPhase,
                    False,
                )
                QApplication.sendEvent(window, event)
            snapshot, _ = capture_frame(window, frame, frame / 60)
            ink = {
                identity: row for identity, row in snapshot.rows.items() if row.inked
            }
            originals = {i for i in ink if i[2] is RowKind.ORIGINAL}
            translations = {i for i in ink if i[2] is RowKind.TRANSLATION}
            original_pairs = {i[:2] for i in originals}
            translation_pairs = {i[:2] for i in translations}
            ordinary = {pair for pair in translation_pairs if pair[0] != key}
            ordinary_pairs += len(ordinary & original_pairs)

            sources = {i for i in originals if i[0] == key}
            meanings = {i for i in translations if i[0] == key}
            saw_pair += bool(sources and meanings)
            anchor = window.view.scroll.anchor
            placement = next(
                (
                    (float(rect.top()), laid.height)
                    for line, laid, rect in canvas.placed
                    if line.key == key
                ),
                None,
            )
            if placement is not None:
                size = placement[1]
            if anchor is not None and anchor.key == key:
                continuations += bool(meanings and not sources)
                if (
                    size is not None
                    and anchor.offset + size > 35
                    and not (meanings or sources)
                ):
                    blank.append(frame)
                if previous is not None:
                    old_anchor, old_place, old_ink, old_sources, old_meanings = previous
                    if old_anchor is not None and old_anchor.key == key:
                        dy = anchor.offset - old_anchor.offset
                        if placement is not None and old_place is not None:
                            painted_dy = placement[0] - old_place[0]
                            if abs(painted_dy - dy) > 1:
                                drifts.append((frame, dy, painted_dy))
                        if sources & old_sources:
                            lost = sorted(
                                i[3]
                                for i in old_meanings - meanings
                                if old_ink[i].top + dy > PAD + 3
                                and old_ink[i].bottom + dy < foot - 3
                            )
                            if lost:
                                gaps.append((frame, lost))
            previous = anchor, placement, ink, sources, meanings
            frame += 1

        record_frame(None)
        up_steps = 0
        while up_steps < MAX_WHEEL_STEPS:
            prev_anchor = window.view.scroll.anchor
            record_frame(1)
            up_steps += 1
            anchor = window.view.scroll.anchor
            cleared_tall = (
                ordinary_pairs > 0
                and saw_pair > 2
                and anchor is not None
                and anchor.key < key
            )
            if up_steps >= WHEEL_STEPS and (cleared_tall or anchor == prev_anchor):
                break
        for _ in range(up_steps):
            record_frame(-1)

        assert size is not None and size > canvas.height()
        assert saw_pair > 2
        assert not drifts, ("wheel was ignored or the laid caption jumped", drifts[:5])
        if long_lines is LongLines.GROUPED:
            assert continuations > 2, (
                "the tall translation could not be read past the source"
            )
        assert not blank, (
            "the tall caption left a blank before it had scrolled out",
            blank[:5],
        )
        assert not gaps, (
            "the translation disappeared while its source was still visible",
            gaps[:5],
        )
        # DECISIONS #379: once an ordinary pair's original scrolls past the
        # top edge, its lower translation continues to render until clipped off.
        assert ordinary_pairs
        return _ScrollbackResult(
            size=size, canvas_height=canvas.height(), up_steps=up_steps
        )
    finally:
        built.close()
        desktop.close()


@pytest.mark.parametrize("long_lines", [LongLines.GROUPED, LongLines.DISPLAY_NEW_LINES])
@pytest.mark.parametrize("newer_count", [0, 2])
def test_wheel_scrolls_an_oversized_pair_without_stalling_or_hiding_its_rows(
    qapp: QApplication, newer_count: int, long_lines: LongLines
) -> None:
    """Send a real Instant feed and track painted wraps over wheel movements."""
    repeats = 4 if long_lines is LongLines.GROUPED else 3
    _run_oversized_scrollback(
        qapp, newer_count, long_lines, translation_repeats=repeats
    )


def test_wheel_scrolls_past_taller_oversized_pair_exceeding_default_budget(
    qapp: QApplication,
) -> None:
    """An oversized pair taller than 660 px still scrolls into ordinary pairs."""
    result = _run_oversized_scrollback(
        qapp,
        newer_count=0,
        long_lines=LongLines.DISPLAY_NEW_LINES,
        translation_repeats=6,
    )
    assert result.size > 800
    assert result.up_steps > WHEEL_STEPS
