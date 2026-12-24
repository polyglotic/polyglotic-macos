"""Keep a 1-caption buffer above the caption window so captions scroll off
naturally."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from unittest.mock import patch

import numpy as np
import pytest
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication
from tests.ui_next.hand_clock import wheel
from tests.ui_next.made_up import EN, ZH, finished_updates
from tests.ui_next.test_caption_window import window_of
from tools.recorded_captions import APP, MIC

from polyglotic_desktop import tunable_config
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.display import (
    JapaneseReading,
    LongLines,
    RowKind,
)
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared.tunables import install
from polyglotic_desktop.ui_next.caption.canvas import MIN_PANEL
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.render.caption_surface import PAD
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.scroll import Scroll

FRAME = 1 / 60


@pytest.fixture(autouse=True)
def _reset_tunables() -> Iterator[None]:
    yield
    install(tunable_config.configuration({}, {}, {}))


def _ink_pixels(window: CaptionWindow, y0: float, y1: float) -> int:
    image = window.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    width, height = image.width(), image.height()
    buf = np.frombuffer(image.constBits(), dtype=np.uint8, count=image.sizeInBytes())
    pixels = buf.reshape(height, image.bytesPerLine())[:, : width * 4].reshape(
        height, width, 4
    )
    dpr = image.devicePixelRatio()
    origin_y = window.canvas.pos().y()
    top = max(0, int((origin_y + y0) * dpr))
    bottom = min(height, int((origin_y + y1) * dpr))
    if bottom <= top:
        return 0
    bg = QColor(window.look.background)
    bg_rgb = np.array((bg.red(), bg.green(), bg.blue()), dtype=np.int16)
    region = pixels[top:bottom, :, :]
    delta = np.max(np.abs(region[:, :, :3].astype(np.int16) - bg_rgb), axis=2)
    return int(np.count_nonzero((delta >= 18) & (region[:, :, 3] >= 18)))


def _step_until_rest(
    window: CaptionWindow, clock_box: list[float], *, max_frames: int = 240
) -> None:
    for _ in range(max_frames):
        clock_box[0] += FRAME
        window._tick()
        window.canvas.repaint()
        if not window.arriving and window.canvas.glide.to(clock_box[0]) == 0.0:
            break
    assert not window.arriving and window.canvas.glide.to(clock_box[0]) == 0.0


def _above_viewport_count(window: CaptionWindow) -> int:
    return sum(
        1 for _, laid, y in window.canvas._rest_page if y + laid.height <= PAD + 0.01
    )


def _visible_in_rest_page(window: CaptionWindow) -> list[int]:
    return [
        line.key
        for line, laid, y in window.canvas._rest_page
        if y + laid.height > PAD + 0.01
    ]


def test_oldest_visible_caption_stays_rendered_until_fully_clipped_during_scroll_up(
    qapp: QApplication,
) -> None:
    """During scroll-up, the oldest visible caption stays rendered and inked until fully clipped."""
    now = [0.0]
    with patch(
        "polyglotic_desktop.ui_next.caption_window.reduced_motion", return_value=False
    ):
        window = window_of(qapp, captions=0, look=CaptionLook())
        try:
            window.clock = lambda: now[0]
            window.resize(640, 220)
            qapp.processEvents()
            updates = finished_updates(3)
            for update in updates[:2]:
                window.receive(update)
                for _ in range(45):
                    now[0] += FRAME
                    window._tick()
                    window.canvas.repaint()

            oldest_key = window.view.lines[0].key
            window.receive(updates[2])

            last_bottom: float | None = None
            saw_translation_only_visible_ink = False
            exited = False
            for _ in range(90):
                now[0] += FRAME
                window._tick()
                window.canvas.repaint()
                top_edge = window.canvas.clear_top
                entry = next(
                    (
                        (line, laid, rect)
                        for line, laid, rect in window.canvas.placed
                        if line.key == oldest_key
                    ),
                    None,
                )
                if entry is not None:
                    _, laid, rect = entry
                    row_bottoms = [
                        rect.top() + row.top + row.layout.boundingRect().bottom()
                        for row in laid.rows
                    ]
                    last_bottom = max(row_bottoms)
                    originals_visible = any(
                        rect.top() + row.top + row.layout.boundingRect().bottom()
                        > top_edge + 0.01
                        for row in laid.rows
                        if row.row.kind is RowKind.ORIGINAL
                    )
                    visible_translations = [
                        (
                            rect.top() + row.top,
                            rect.top() + row.top + row.layout.boundingRect().bottom(),
                        )
                        for row in laid.rows
                        if row.row.kind is RowKind.TRANSLATION
                        and rect.top() + row.top + row.layout.boundingRect().bottom()
                        > top_edge + 10.0
                    ]
                    if not originals_visible and visible_translations:
                        y0, y1 = visible_translations[-1]
                        if _ink_pixels(window, max(top_edge, y0), y1) >= 4:
                            saw_translation_only_visible_ink = True
                elif last_bottom is not None:
                    exited = True
                    # Must not vanish while still well below the top clip edge.
                    assert last_bottom <= top_edge + 8.0, (
                        f"oldest caption vanished early at bottom={last_bottom:.1f} "
                        f"with top_edge={top_edge:.1f}"
                    )
                    break

            assert exited, "oldest caption never finished scrolling off the top edge"
            assert saw_translation_only_visible_ink, (
                "oldest caption's translation vanished as soon as its original exited"
            )
        finally:
            window.close()


def test_one_caption_buffer_above_viewport_unrenders_older_captions(
    qapp: QApplication,
) -> None:
    """Keep TOP_BUFFER_CAPTIONS (default 1, range 1..2) above the viewport; drop older captions."""
    from polyglotic_desktop.ui_next.views.card_window_defaults import (
        TOP_BUFFER_CAPTIONS,
    )

    assert TOP_BUFFER_CAPTIONS.default == 1
    assert TOP_BUFFER_CAPTIONS.unit == "captions"
    assert TOP_BUFFER_CAPTIONS.bounds == (1.0, 2.0)
    assert "3034" in TOP_BUFFER_CAPTIONS.source

    now = [0.0]
    with patch(
        "polyglotic_desktop.ui_next.caption_window.reduced_motion", return_value=False
    ):
        window = window_of(qapp, captions=0, look=CaptionLook())
        try:
            window.clock = lambda: now[0]
            window.resize(640, 220)
            qapp.processEvents()
            for update in finished_updates(7):
                window.receive(update)
                _step_until_rest(window, now)

            rest_keys = [line.key for line, _, _ in window.canvas._rest_page]
            visible_keys = _visible_in_rest_page(window)
            assert visible_keys
            oldest_visible = visible_keys[0]
            assert _above_viewport_count(window) == 1
            assert rest_keys[0] == oldest_visible - 1
            # Captions older than the 1-caption buffer are unrendered.
            older_keys = {
                line.key for line in window.view.lines if line.key < oldest_visible - 1
            }
            assert older_keys
            assert not (older_keys & set(rest_keys))
            assert not (older_keys & {line.key for line, _, _ in window.canvas.placed})

            # Raising the tunable to 2 keeps 2 captions above the viewport and drops older ones.
            install(tunable_config.configuration({}, {TOP_BUFFER_CAPTIONS.name: 2}, {}))
            window.canvas._viewport.forget_glide_page()
            window.canvas.repaint()
            rest_keys_2 = [line.key for line, _, _ in window.canvas._rest_page]
            assert _above_viewport_count(window) == 2
            assert rest_keys_2[0] == oldest_visible - 2
            older_keys_2 = {
                line.key for line in window.view.lines if line.key < oldest_visible - 2
            }
            assert older_keys_2
            assert not (older_keys_2 & set(rest_keys_2))
        finally:
            window.close()


def test_rendered_caption_count_stays_bounded_on_long_session(
    qapp: QApplication,
) -> None:
    """Rendered caption count stays strictly bounded across a long session with no growth."""
    from polyglotic_desktop.ui_next.views.card_window_defaults import (
        TOP_BUFFER_CAPTIONS,
    )

    now = [0.0]
    with patch(
        "polyglotic_desktop.ui_next.caption_window.reduced_motion", return_value=False
    ):
        window = window_of(qapp, captions=0, look=CaptionLook())
        try:
            window.clock = lambda: now[0]
            window.resize(640, 220)
            qapp.processEvents()
            rendered_counts: list[int] = []
            placed_counts: list[int] = []
            for i in range(60):
                update = CaptionUpdate(
                    CaptionId(f"long-{i}"),
                    APP,
                    CaptionKind.FINISHED,
                    (
                        Clause(
                            f"第{i}句话用来测试长会话滚动。",
                            {EN: f"Sentence {i} for bounded scroll."},
                        ),
                    ),
                    ZH,
                    (ZH,),
                )
                window.receive(update)
                _step_until_rest(window, now)
                rendered_counts.append(len(window.canvas._rest_page))
                placed_counts.append(len(window.canvas.placed))
                if i >= 6:
                    visible = len(_visible_in_rest_page(window))
                    assert _above_viewport_count(window) == TOP_BUFFER_CAPTIONS.value
                    assert len(window.canvas._rest_page) == (
                        visible + TOP_BUFFER_CAPTIONS.value
                    )

            early_max = max(rendered_counts[6:15])
            late_max = max(rendered_counts[45:])
            assert late_max == early_max
            assert max(placed_counts) <= early_max
        finally:
            window.close()


@dataclass(frozen=True)
class _Row:
    key: int
    height: float = 30.0


def test_scroll_placed_buffer_above_keeps_default_unchanged_and_bounds_buffer() -> None:
    """Scroll.placed keeps 0 buffer by default (SidePanel/Transcript) and honors buffer_above."""
    lines = [_Row(i) for i in range(1, 21)]
    asked: list[int] = []

    def measure(row: _Row) -> float:
        asked.append(row.key)
        return row.height

    scroll = Scroll()
    default = scroll.placed(lines, measure, 100.0, 10.0)
    assert [p.line.key for p in default] == [18, 19, 20]
    assert len(asked) == 3

    asked.clear()
    buf1 = scroll.placed(lines, measure, 100.0, 10.0, buffer_above=1)
    assert [p.line.key for p in buf1] == [17, 18, 19, 20]
    assert buf1[0].top + 30.0 <= 0.0
    assert buf1[1].top + 30.0 > 0.0

    buf2 = scroll.placed(lines, measure, 100.0, 10.0, buffer_above=2)
    assert [p.line.key for p in buf2] == [16, 17, 18, 19, 20]
    assert sum(1 for p in buf2 if p.top + 30.0 <= 0.0) == 2

    # Scrolled back also keeps buffer_above without changing anchor.
    scroll.scroll_by(120.0, lines, measure, 100.0, 10.0)
    held_default = scroll.placed(lines, measure, 100.0, 10.0)
    held_buf1 = scroll.placed(lines, measure, 100.0, 10.0, buffer_above=1)
    assert held_buf1[1:] == held_default
    assert held_buf1[0].line.key == held_default[0].line.key - 1
    assert scroll.anchor is not None and scroll.anchor.key == held_default[0].line.key


def test_top_buffer_modes_you_locked_small_large_readings_and_paired(
    qapp: QApplication,
) -> None:
    """Buffer and smooth scroll-off hold for You lines, locked, small/large font, readings, paired."""
    from polyglotic_desktop.ui_next.views.card_window_defaults import (
        TOP_BUFFER_CAPTIONS,
    )

    now = [0.0]
    with patch(
        "polyglotic_desktop.ui_next.caption_window.reduced_motion", return_value=False
    ):
        window = window_of(
            qapp,
            captions=0,
            show_mic=True,
            look=CaptionLook(
                reading_lines=("zh", "ja"),
                japanese_reading=JapaneseReading.KANA,
            ),
        )
        try:
            window.clock = lambda: now[0]
            window.resize(600, 220)
            qapp.processEvents()

            # Mix app and "You" (mic) captions plus Japanese readings.
            for i in range(6):
                source = MIC if i % 2 else APP
                lang = Language("ja") if i % 3 == 0 else ZH
                said = (
                    "山道を歩いて川沿いの橋を渡る。"
                    if lang == "ja"
                    else f"第{i}句中文测试。"
                )
                update = CaptionUpdate(
                    CaptionId(f"mode-{i}"),
                    source,
                    CaptionKind.FINISHED,
                    (Clause(said, {EN: f"Mode sentence {i} translation."}),),
                    lang,
                    (lang,),
                )
                window.receive(update)
                _step_until_rest(window, now)
            assert _above_viewport_count(window) == TOP_BUFFER_CAPTIONS.value

            # Locked (click-through) mode keeps rendering identically.
            window.set_locked(True)
            window.canvas.repaint()
            assert _above_viewport_count(window) == TOP_BUFFER_CAPTIONS.value
            window.set_locked(False)

            # Paired (Display new lines) mode keeps buffer and renders cleanly.
            window.set_line_choices(
                replace(window.line_choices, long_lines=LongLines.DISPLAY_NEW_LINES)
            )
            window.canvas.repaint()
            assert _above_viewport_count(window) == TOP_BUFFER_CAPTIONS.value

            # Small window + large font still fits newest original and keeps bounded buffer.
            window.resize(MIN_PANEL.width, MIN_PANEL.height)
            window.set_text_size(2.0)
            window.canvas.repaint()
            assert window.canvas.placed
            assert _above_viewport_count(window) <= TOP_BUFFER_CAPTIONS.value
            assert len(window.canvas._rest_page) <= 1 + TOP_BUFFER_CAPTIONS.value + 2
        finally:
            window.close()


def test_top_buffer_works_docked_in_study_and_popped_out(qapp: QApplication) -> None:
    """Docked Study captions, popped-out floating captions, and Side panel stay healthy."""
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QAbstractButton
    from tests.ui.fakes import FakeAppList, MemorySettingsStore

    from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM
    from polyglotic_desktop.main import (
        new_interface,
        wire_caption_windows,
        wire_transcripts,
    )
    from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
    from polyglotic_desktop.ui_next.views.card_window_defaults import (
        TOP_BUFFER_CAPTIONS,
    )

    store = MemorySettingsStore({"whole_system": True, "history_enabled": False})
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    wire_transcripts(built.transcripts, desktop)
    built.windows.set_captioned([("system", WHOLE_SYSTEM)])
    desktop.set_connection(ConnectionState.LISTENING)
    window = built.windows.windows["system"]
    now = [0.0]
    try:
        built.hub.window.resize(960, 420)
        built.hub.window.show()
        window.clock = lambda: now[0]
        window.resize(520, 220)
        window.show()
        qapp.processEvents()
        with patch(
            "polyglotic_desktop.ui_next.caption_window.reduced_motion",
            return_value=False,
        ):
            for update in finished_updates(8, source=WHOLE_SYSTEM):
                desktop.feed.apply(update)
                qapp.processEvents()
                _step_until_rest(window, now)
            # Popped-out floating window keeps 1 buffered caption above the viewport.
            assert not window.in_study
            assert _above_viewport_count(window) == TOP_BUFFER_CAPTIONS.value

            # Dock into Study page (with live Side panel beside it) via the real live strip.
            assert built.hub.window.live_strips[0].isVisible()
            built.hub.window.live_strips[0].click()
            qapp.processEvents()
            assert built.hub.window.current == "study"
            assert window.in_study
            window.canvas.repaint()
            assert _above_viewport_count(window) == TOP_BUFFER_CAPTIONS.value

            # Pop back out of Study page via the real detach button.
            detach = built.hub.window.findChild(QAbstractButton, "study.detach")
            assert detach is not None and detach.isVisible()
            detach.click()
            qapp.processEvents()
            assert not window.in_study
            window.canvas.repaint()
            assert _above_viewport_count(window) == TOP_BUFFER_CAPTIONS.value
    finally:
        built.close()
        desktop.close()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_straddling_top_caption_stays_rendered_and_inked_at_rest_after_glide(
    qapp: QApplication,
) -> None:
    """A half-clipped caption stays rendered at rest until bottom <= top."""
    from polyglotic_desktop.ui_next.views.card_window_defaults import (
        TOP_BUFFER_CAPTIONS,
    )

    now = [0.0]
    with patch(
        "polyglotic_desktop.ui_next.caption_window.reduced_motion", return_value=False
    ):
        window = window_of(qapp, captions=0, look=CaptionLook())
        try:
            window.clock = lambda: now[0]
            window.resize(640, 320)
            qapp.processEvents()
            updates = finished_updates(4)
            window.receive(updates[0])
            _step_until_rest(window, now)
            h0 = window.canvas.placed[-1][1].height
            gap = window.canvas._gap()

            # Size the window so after updates[1] glides in and lands at rest,
            # updates[0] straddles PAD with its original clipped and its lower
            # translation portion still below PAD.
            window.resize(640, round(2 * PAD + h0 + gap + h0 * 0.42))
            qapp.processEvents()
            window.canvas.repaint()

            oldest_key = window.view.lines[0].key
            window.receive(updates[1])
            _step_until_rest(window, now)
            assert not window.arriving
            assert window.canvas.glide.to(now[0]) == 0.0

            # At rest, top clip edge stays at PAD (no at-rest top-snapping).
            assert window.canvas.clear_top == pytest.approx(float(PAD))
            entry = next(
                (
                    (line, laid, rect)
                    for line, laid, rect in window.canvas.placed
                    if line.key == oldest_key
                ),
                None,
            )
            assert entry is not None, (
                "straddling caption snapped off at rest after glide ended"
            )
            _, laid, rect = entry
            bottom = max(
                rect.top() + row.top + row.layout.boundingRect().bottom()
                for row in laid.rows
            )
            assert rect.top() < PAD - 2.0
            assert bottom > PAD + 8.0
            assert _ink_pixels(window, PAD, min(bottom, PAD + 32.0)) >= 4

            # Once scrolled completely above PAD (bottom <= PAD), it stops rendering
            # while TOP_BUFFER_CAPTIONS keeps bounding off-screen buffered captions.
            window.receive(updates[2])
            _step_until_rest(window, now)
            window.receive(updates[3])
            _step_until_rest(window, now)
            placed_keys = {line.key for line, _, _ in window.canvas.placed}
            assert oldest_key not in placed_keys
            assert _above_viewport_count(window) == TOP_BUFFER_CAPTIONS.value
        finally:
            window.close()


@pytest.mark.parametrize(
    ("long_lines", "split_flow"),
    [
        (LongLines.GROUPED, False),
        (LongLines.DISPLAY_NEW_LINES, False),
        (LongLines.GROUPED, True),
    ],
    ids=["paired-grouped", "poured-display-new-lines", "split-flow"],
)
def test_natural_top_clipping_holds_across_modes_and_hover_band(
    qapp: QApplication, long_lines: LongLines, split_flow: bool
) -> None:
    """Natural top clipping holds in paired, split, poured, and hover-band."""
    from polyglotic_desktop.ui_next.views.flow import FlowOptions

    now = [0.0]
    with patch(
        "polyglotic_desktop.ui_next.caption_window.reduced_motion", return_value=False
    ):
        window = window_of(qapp, captions=0, look=CaptionLook())
        try:
            window.clock = lambda: now[0]
            window.set_line_choices(replace(window.line_choices, long_lines=long_lines))
            if split_flow:
                window.canvas.engine.style = replace(
                    window.canvas.engine.style,
                    flow=FlowOptions(share=True, split=True),
                )
            window.resize(520, 320)
            qapp.processEvents()
            updates = [
                CaptionUpdate(
                    CaptionId(f"mode-clip-{i}"),
                    APP,
                    CaptionKind.FINISHED,
                    (
                        Clause(
                            f"第{i}句测试自然顶部裁剪在静止时仍然保持显示。",
                            {
                                EN: f"Sentence {i} verifies natural top clipping at rest across layout modes."
                            },
                        ),
                    ),
                    ZH,
                    (ZH,),
                )
                for i in range(4)
            ]
            for update in updates:
                window.receive(update)
                _step_until_rest(window, now)

            # Sweep heights to hit a straddling rest position at PAD.
            saw_straddling_at_pad = False
            for height in range(150, 290, 5):
                window.resize(520, height)
                window.canvas.repaint()
                assert window.canvas.clear_top == pytest.approx(float(PAD))
                for _, laid, rect in window.canvas.placed:
                    bottom = max(
                        rect.top() + row.top + row.layout.boundingRect().bottom()
                        for row in laid.rows
                    )
                    if (
                        rect.top() < PAD - 4.0
                        and bottom > PAD + 10.0
                        and _ink_pixels(window, PAD, min(bottom, PAD + 28.0)) >= 4
                    ):
                        saw_straddling_at_pad = True
                        break
                if saw_straddling_at_pad:
                    break
            assert saw_straddling_at_pad, (
                f"no straddling caption remained inked at rest in {long_lines}"
            )

            # Hover band: clip edge follows the painted band, whole captions
            # above the band do not leak into placed, and straddling captions stay rendered.
            window._show_band(True)
            band_edge = window.band_bottom() + 1.0
            saw_straddling_at_band = False
            for height in range(160, 300, 5):
                window.resize(520, height)
                window.canvas.repaint()
                assert window.canvas.clear_top == pytest.approx(band_edge)
                for _, laid, rect in window.canvas.placed:
                    bottom = max(
                        rect.top() + row.top + row.layout.boundingRect().bottom()
                        for row in laid.rows
                    )
                    # Whole hidden captions above the hover band never leak into placed.
                    assert bottom > band_edge + 0.01
                    if (
                        rect.top() < band_edge - 4.0
                        and bottom > band_edge + 10.0
                        and _ink_pixels(
                            window, band_edge, min(bottom, band_edge + 28.0)
                        )
                        >= 4
                    ):
                        saw_straddling_at_band = True
            assert saw_straddling_at_band, (
                f"no straddling caption remained inked under hover band in {long_lines}"
            )
            window._show_band(False)
        finally:
            window.close()


def test_natural_top_clipping_respects_notice_edge_and_stays_live_on_late_translation(
    qapp: QApplication,
) -> None:
    """A late translation on an earlier caption never freezes the window on
    it: the newest caption stays flush with the foot, nothing hangs below it,
    and the notice edge and natural top clipping still hold."""
    from polyglotic_desktop.ui_next.views.dwell import LATE_TRANSLATION_SEC

    now = [100.0]
    with patch(
        "polyglotic_desktop.ui_next.caption_window.reduced_motion", return_value=False
    ):
        window = window_of(qapp, captions=0, look=CaptionLook())
        try:
            window.clock = lambda: now[0]
            window.resize(600, 220)
            qapp.processEvents()

            # Show a notice so asked = notice_foot() > PAD.
            window.notices.paused = True
            window._tick()
            qapp.processEvents()
            asked = window.notice_foot()
            assert asked > PAD

            # An earlier caption arrives untranslated, then its translation is late.
            u0 = CaptionUpdate(
                CaptionId("rq-0"),
                APP,
                CaptionKind.FINISHED,
                (Clause("慢车在海边每个小村停靠。", {}),),
                ZH,
                (ZH,),
            )
            window.receive(u0)
            _step_until_rest(window, now)
            assert window.canvas.clear_top == pytest.approx(asked)

            now[0] += LATE_TRANSLATION_SEC.value + 0.5
            u0_tr = replace(
                u0,
                clauses=(
                    Clause(
                        "慢车在海边每个小村停靠。",
                        {EN: "The local train stops at every seaside village."},
                    ),
                ),
            )
            window.receive(u0_tr)
            _step_until_rest(window, now)

            def caption(i: int) -> CaptionUpdate:
                return CaptionUpdate(
                    CaptionId(f"rq-{i}"),
                    APP,
                    CaptionKind.FINISHED,
                    (
                        Clause(
                            f"第{i}句新字幕到来。",
                            {EN: f"New incoming caption number {i}."},
                        ),
                    ),
                    ZH,
                    (ZH,),
                )

            for i in range(1, 5):
                window.receive(caption(i))
                now[0] += 0.1
                window._tick()
                window.canvas.repaint()
            _step_until_rest(window, now)

            # Live, in step with the newest caption: flush with the foot.
            canvas = window.canvas
            foot = PAD + canvas._view_height()
            newest = window.view.lines[-1].key
            assert window.view.scroll.following
            assert canvas.clear_top == pytest.approx(asked)
            assert canvas.placed, "nothing drawn"
            last_line, _, last_rect = canvas.placed[-1]
            assert last_line.key == newest
            assert last_rect.bottom() == pytest.approx(foot, abs=0.5)
            # Nothing half-clipped below the foot, nothing drawn above the notice.
            for _, laid, rect in canvas.placed:
                text_bottom = max(
                    rect.top() + row.top + row.layout.boundingRect().bottom()
                    for row in laid.rows
                )
                assert text_bottom <= foot + 0.5
                assert rect.top() >= asked - 0.5

            # Clear the notice: natural top clipping resumes at PAD.
            window.notices.paused = False
            window._tick()
            now[0] += 30.0
            _step_until_rest(window, now)
            saw_straddling_at_top = False
            for height in range(150, 260, 5):
                window.resize(600, height)
                window.canvas.repaint()
                assert window.notice_foot() == 0
                assert window.canvas.clear_top == pytest.approx(float(PAD))
                for _, laid, rect in window.canvas.placed:
                    bottom = max(
                        rect.top() + row.top + row.layout.boundingRect().bottom()
                        for row in laid.rows
                    )
                    assert bottom > float(PAD) + 0.01
                    if rect.top() < float(PAD) - 2.0 and bottom > float(PAD) + 6.0:
                        saw_straddling_at_top = True
            assert saw_straddling_at_top

            # Scrolling back by hand still pauses live scroll.
            window.resize(600, 220)
            _step_until_rest(window, now)
            wheel(window, 1)
            _step_until_rest(window, now)
            assert not window.view.scroll.following
            held = {line.key: rect.top() for line, _, rect in window.canvas.placed}
            window.receive(caption(5))
            _step_until_rest(window, now)
            assert not window.view.scroll.following
            assert window.view.lines[-1].key not in {
                line.key for line, _, _ in window.canvas.placed
            }
            assert {
                line.key: rect.top() for line, _, rect in window.canvas.placed
            } == pytest.approx(held)
        finally:
            window.close()


def test_joining_an_older_unrendered_caption_mid_glide_keeps_the_join_shown(
    qapp: QApplication,
) -> None:
    """A join that takes an older, unrendered caption's key while the page
    glides keeps its place on the page and never fades back in."""
    now = [0.0]
    with patch(
        "polyglotic_desktop.ui_next.caption_window.reduced_motion", return_value=False
    ):
        window = window_of(qapp, captions=0, look=CaptionLook())
        try:
            window.clock = lambda: now[0]
            window.resize(640, 220)
            qapp.processEvents()
            updates = finished_updates(6)
            for update in updates[:5]:
                window.receive(update)
                _step_until_rest(window, now)
            window.receive(updates[5])
            canvas = window.canvas
            for _ in range(3):
                now[0] += FRAME
                window._tick()
                canvas.repaint()
            assert canvas._scene.motion(now[0]).px > 0
            keys = {line.caption_id: line.key for line in window.view.lines}
            top = min(canvas._scene.tops)
            older = next(u for u in updates if keys[u.caption_id] == top - 1)
            newer = next(u for u in updates if keys[u.caption_id] == top)
            assert top - 1 not in canvas._scene.tops
            (on_screen,) = (
                b for b in canvas._scene.snapshot(now[0]).blocks if b.key == top
            )
            was = [on_screen.top + r.anchor for r in on_screen.rows]
            window.receive(
                replace(
                    newer,
                    replaces=(older.caption_id,),
                    clauses=older.clauses + newer.clauses,
                )
            )
            joined = top - 1
            assert [line.key for line in window.view.lines if line.key >= joined][
                :2
            ] == [joined, top + 1]
            assert joined in canvas._scene.tops
            assert joined in {line.key for line, _, _ in canvas._glide_page}
            # The on-screen caption's words come after the older caption's.
            shown = 2 * len(older.clauses)
            for _ in range(90):
                shot = canvas._scene.snapshot(now[0])
                (block,) = (b for b in shot.blocks if b.key == joined)
                assert block.opacity == 1
                kept = [r for r in block.rows if r.id[0] >= shown]
                assert [r.opacity for r in kept] == [1, 1]
                # Nor do they fall to make room for the older caption's words.
                ys = [block.top + r.anchor for r in kept]
                assert all(y <= w + 1e-6 for y, w in zip(ys, was, strict=True))
                was = ys
                now[0] += FRAME
                window._tick()
                canvas.repaint()
        finally:
            window.close()
