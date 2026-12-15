"""Large-text caption paint budget and visual fidelity (polyglotic-hq 2907).

At 4.0x text (84 physical px at 1.0 DPR, 168 physical px at 2.0 DPR), Qt 6's
raster paint engine stops caching glyphs above 64 physical px and rasterizes
every glyph from vector outlines on every frame. The large-glyph pixmap cache
(`ui_next.caption.large_glyphs`) restores glyph caching while preserving pixel
fidelity and keeping the maximised 1440p frame within `perf.budgets.FRAME`.
"""

from __future__ import annotations

import math
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime

import pytest
import shiboken6
from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QGlyphRun,
    QImage,
    QPainter,
    QPicture,
    QTextLayout,
)
from PySide6.QtWidgets import QApplication
from tests.budget_judge import sampled, within
from tests.ui.fakes import chinese_tools
from tests.ui_next.made_up import at_one_moment, finished_updates
from tools.pytest_budgets_not_judged import budgets_not_judged
from tools.recorded_captions import APP, clause, live

from polyglotic_desktop import tunable_config
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import CaptionRow, RowKind, WordLinks
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared.tunables import install
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ui_next import reading_lines
from polyglotic_desktop.ui_next.caption.canvas import (
    HIT_TESTED,
    draw_panel,
    panel_picture,
)
from polyglotic_desktop.ui_next.caption.large_glyphs import _GLYPHS, draw_glyph_runs
from polyglotic_desktop.ui_next.caption_layout import (
    CaptionLayout,
    CaptionStyle,
    Ink,
)
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.reading_lines import Placed
from polyglotic_desktop.ui_next.views.caption_window import (
    CaptionLook,
    TextEdge,
    WindowChoices,
)
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.placement import Rect

# Realistic size and text scale declared once (RULES #40); budget is `budgets.FRAME`.
LARGE_TEXT_WINDOW = (2560, 1400)
LARGE_TEXT_SIZE = 4.0
LARGE_TEXT_FRAMES = 30
COMPARE_WINDOW = (1280, 640)
# Quarter-pixel bin quantization residual (<= 1 / (2 * 4) = 0.125 px) can shift
# local 1-px AA peak coverage by up to ceil(255 / 8) = 32/255 vs continuous
# direct drawing, still well below double-blending or 0.5-px snap (~57-190/255).
_SUBPIXEL_AA_THRESHOLD = 32
_DARWIN_AA_THRESHOLD = _SUBPIXEL_AA_THRESHOLD if sys.platform == "darwin" else 4


def _open_window(
    qapp: QApplication,
    size: tuple[int, int],
    text_size: float,
    look: CaptionLook | None = None,
    *,
    captions: int = 16,
    learner: object | None = None,
) -> CaptionWindow:
    width, height = size
    window = CaptionWindow(
        "Discord.exe",
        APP,
        WindowChoices(text_size=text_size, translation_size=text_size),
        SourceLabel("Discord", "#4dd0e1"),
        areas=lambda: [Rect(0, 0, width, height)],
        learner=learner,  # type: ignore[arg-type]
    )
    at_one_moment(window)
    if look is not None:
        window.set_look(look)
    for update in finished_updates(captions):
        window.view.apply(update)
    window.apply_changed(new_caption=True)
    window.setGeometry(0, 0, width, height)
    window.show()
    qapp.processEvents()
    window.canvas.repaint()
    return window


def _close_window(qapp: QApplication, window: CaptionWindow) -> None:
    window.close()
    qapp.processEvents()
    shiboken6.delete(window)


def _diff_over(before: QImage, after: QImage, threshold: int = 4) -> tuple[int, int]:
    c1 = before.convertToFormat(QImage.Format.Format_ARGB32)
    c2 = after.convertToFormat(QImage.Format.Format_ARGB32)
    assert (c1.width(), c1.height()) == (c2.width(), c2.height())
    b1 = bytes(c1.constBits())
    b2 = bytes(c2.constBits())
    if b1 == b2:
        return 0, 0
    over = 0
    max_diff = 0
    for i in range(0, len(b1), 4):
        d = max(
            abs(b1[i] - b2[i]),
            abs(b1[i + 1] - b2[i + 1]),
            abs(b1[i + 2] - b2[i + 2]),
            abs(b1[i + 3] - b2[i + 3]),
        )
        if d > threshold:
            over += 1
        max_diff = max(max_diff, d)
    return over, max_diff


def _diff_outside_aa_envelope(before: QImage, after: QImage, threshold: int = 4) -> int:
    """Count pixels whose channel value falls outside before's 3x3 AA envelope."""
    c1 = before.convertToFormat(QImage.Format.Format_ARGB32)
    c2 = after.convertToFormat(QImage.Format.Format_ARGB32)
    assert (c1.width(), c1.height()) == (c2.width(), c2.height())
    w, h = c1.width(), c1.height()
    b1 = bytes(c1.constBits())
    b2 = bytes(c2.constBits())
    if b1 == b2:
        return 0
    outside = 0
    for y in range(1, h - 1):
        for x in range(1, w - 1):
            i = (y * w + x) * 4
            if (
                max(
                    abs(b1[i] - b2[i]),
                    abs(b1[i + 1] - b2[i + 1]),
                    abs(b1[i + 2] - b2[i + 2]),
                    abs(b1[i + 3] - b2[i + 3]),
                )
                <= threshold
            ):
                continue
            for c in range(4):
                vals = [
                    b1[((y + dy) * w + (x + dx)) * 4 + c]
                    for dy in (-1, 0, 1)
                    for dx in (-1, 0, 1)
                ]
                if (
                    b2[i + c] < min(vals) - threshold
                    or b2[i + c] > max(vals) + threshold
                ):
                    outside += 1
                    break
    return outside


@pytest.mark.timing
def test_large_text_maximised_paint_within_frame_budget(qapp: QApplication) -> None:
    """Painting a maximised 1440p caption window at 4.0x text stays within FRAME."""
    updates = finished_updates(60)
    window = _open_window(qapp, LARGE_TEXT_WINDOW, LARGE_TEXT_SIZE, captions=20)
    now = 1_000.0
    window.clock = lambda: now
    index = 20

    def frame(step: int) -> None:
        nonlocal now, index
        now += 1.0 / 60.0
        if step % 10 == 0:
            window.view.apply(updates[index % len(updates)])
            index += 1
            window.apply_changed(new_caption=True)
        elif window.canvas.arriving:
            window.canvas.update_arrival_frame()
        window.canvas.repaint()

    try:
        actions = [lambda s=step: frame(s) for step in range(LARGE_TEXT_FRAMES)]
        within(budgets.FRAME, lambda: sampled(qapp, actions))
    finally:
        _close_window(qapp, window)


@pytest.mark.timing
def test_large_text_maximised_paint_with_live_saved_words_within_frame_budget(
    qapp: QApplication,
) -> None:
    """2945: maximised 1440p at 4.0x with saved words on finished linked and
    changing live captions stays on the large-glyph cache and within FRAME."""
    tools = chinese_tools()
    for word in ("电脑", "游戏"):
        entry = tools.lookup(word)[0]
        tools.vocabulary.save(
            entry.entry_id,
            entry.headword,
            entry.traditional,
            entry.reading,
            "",
            LookupContext(""),
        )
    look = replace(CaptionLook(), word_links=WordLinks.COLOURS)
    _GLYPHS.clear()
    window = _open_window(
        qapp, LARGE_TEXT_WINDOW, LARGE_TEXT_SIZE, look, captions=20, learner=tools
    )
    now = 1_000.0
    window.clock = lambda: now
    live_texts = (
        "我的电脑又卡了",
        "我的电脑又卡了，一起玩游戏",
        "我的电话又卡了，一起玩游戏吧",
    )

    def frame(step: int) -> None:
        nonlocal now
        now += 1.0 / 60.0
        if step % 6 == 0:
            text = live_texts[(step // 6) % len(live_texts)]
            window.view.apply(live("large-live", clause(text, "My computer froze")))
            window.apply_changed(new_caption=True)
        elif window.canvas.arriving:
            window.canvas.update_arrival_frame()
        window.canvas.repaint()

    try:
        actions = [lambda s=step: frame(s) for step in range(LARGE_TEXT_FRAMES)]
        within(budgets.FRAME, lambda: sampled(qapp, actions))
        assert len(_GLYPHS) > 0
    finally:
        _close_window(qapp, window)


@pytest.mark.parametrize(
    ("look", "exact_y"),
    [
        (CaptionLook(), True),
        (replace(CaptionLook(), word_links=WordLinks.COLOURS), False),
        (replace(CaptionLook(), edge=TextEdge.OUTLINE), True),
    ],
    ids=["default", "colours", "outline"],
)
def test_large_text_paint_matches_direct_drawing(
    qapp: QApplication, look: CaptionLook, exact_y: bool
) -> None:
    """Large-glyph cached output matches direct Qt text drawing."""
    try:
        install(
            tunable_config.configuration(
                {}, {"caption_window.large_glyph_min_px": 128}, {}
            )
        )
        _GLYPHS.clear()
        direct_win = _open_window(qapp, COMPARE_WINDOW, LARGE_TEXT_SIZE, look)
        try:
            direct_img = direct_win.grab().toImage()
            assert len(_GLYPHS) == 0
        finally:
            _close_window(qapp, direct_win)

        install(tunable_config.configuration({}, {}, {}))
        _GLYPHS.clear()
        cached_win = _open_window(qapp, COMPARE_WINDOW, LARGE_TEXT_SIZE, look)
        try:
            cached_win.canvas.repaint()
            cached_img = cached_win.grab().toImage()
            assert len(_GLYPHS) > 0
        finally:
            _close_window(qapp, cached_win)
    finally:
        install(tunable_config.configuration({}, {}, {}))

    if exact_y and sys.platform != "darwin":
        over, max_diff = _diff_over(direct_img, cached_img, threshold=4)
        assert over == 0, (
            f"{over} pixels differed > 4/255 (max channel diff {max_diff})"
        )
    else:
        outside = _diff_outside_aa_envelope(
            direct_img, cached_img, threshold=_DARWIN_AA_THRESHOLD
        )
        assert outside == 0, f"{outside} pixels fell outside 1-px AA envelope"


def test_large_glyph_cache_activates_only_above_threshold_and_bounds_memory(
    qapp: QApplication,
) -> None:
    """Normal text bypasses the cache; large text stays under the byte ceiling."""
    _GLYPHS.clear()
    small = _open_window(qapp, COMPARE_WINDOW, 1.0, captions=8)
    try:
        assert len(_GLYPHS) == 0
        assert _GLYPHS.bytes_used == 0
    finally:
        _close_window(qapp, small)

    try:
        install(
            tunable_config.configuration(
                {}, {"caption_window.large_glyph_cache_mb": 4}, {}
            )
        )
        _GLYPHS.clear()
        large = _open_window(qapp, COMPARE_WINDOW, LARGE_TEXT_SIZE, captions=20)
        try:
            assert len(_GLYPHS) > 0
            assert _GLYPHS.bytes_used <= 4 * 1024 * 1024
        finally:
            _close_window(qapp, large)
    finally:
        install(tunable_config.configuration({}, {}, {}))


@pytest.mark.parametrize("ratio", [1.0, 1.5, 2.0])
def test_panel_picture_bakes_hit_tested_pixels(
    qapp: QApplication, ratio: float
) -> None:
    """Baking HIT_TESTED into `panel_picture` produces identical pixels."""
    size = QSize(640, 320)
    area = QRectF(0.0, 0.0, size.width(), size.height())
    color = QColor("#101418")
    color.setAlphaF(0.78)
    edge = QColor(255, 255, 255, 46)

    def painted(draw: object) -> QImage:
        image = QImage(
            math.ceil(size.width() * ratio),
            math.ceil(size.height() * ratio),
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        image.setDevicePixelRatio(ratio)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            draw(painter)  # type: ignore[operator]
        return image

    def draw_direct(p: QPainter) -> None:
        p.fillRect(0, 0, size.width(), size.height(), HIT_TESTED)
        draw_panel(p, area, color, edge, None)

    direct = painted(draw_direct)
    baked = panel_picture(size, ratio, area, color, edge, None, hit_tested=True)
    copied = painted(lambda p: p.drawPixmap(QPointF(0.0, 0.0), baked))
    assert copied == direct


def test_recording_painter_bypasses_large_glyph_cache(qapp: QApplication) -> None:
    """QPicture recordings (used by UI lab checks) draw directly without caching."""
    window = _open_window(qapp, COMPARE_WINDOW, LARGE_TEXT_SIZE, captions=6)
    try:
        _GLYPHS.clear()
        recorded = QPicture()
        with QPainter(recorded) as painter:
            window.canvas.render(painter, QPoint())
        assert not recorded.isNull()
        assert len(_GLYPHS) == 0
    finally:
        _close_window(qapp, window)


@contextmanager
def _direct_draw_mode(disable_cache: bool) -> Iterator[None]:
    if not disable_cache:
        yield
        return
    orig = _GLYPHS.draw_run
    _GLYPHS.draw_run = lambda *a, **k: False  # type: ignore[method-assign]
    try:
        yield
    finally:
        _GLYPHS.draw_run = orig  # type: ignore[method-assign]


def _make_line(
    key: int,
    text: str,
    lang: str | None = None,
    *,
    live: bool = False,
    established: int = 0,
) -> Line:
    return Line(
        key=key,
        source=APP,
        by_you=False,
        rows=(
            CaptionRow(
                text,
                RowKind.ORIGINAL,
                Language(lang) if lang else None,
                0,
                not live,
                established=established,
            ),
        ),
        live=live,
        provisional=False,
        started_at=datetime(2026, 12, 11, 10, 0, tzinfo=UTC),
        caption_id=CaptionId(f"large-test-{key}"),
        heard=(Language(lang),) if lang else (),
    )


def _render_line(
    engine: CaptionLayout,
    line: Line,
    width: int,
    height: int,
    text_size: float,
    ink: Ink,
    *,
    dpr: float = 1.0,
    disable_cache: bool = False,
) -> QImage:
    laid = engine.laid(line, width - 40, text_size)
    img = QImage(
        math.ceil(width * dpr),
        math.ceil(height * dpr),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    img.setDevicePixelRatio(dpr)
    img.fill(QColor("#101418"))
    with _direct_draw_mode(disable_cache), QPainter(img) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        engine.paint(painter, line, laid, QPointF(20.0, 20.0), ink)
    return img


def _max_red_channel(image: QImage) -> int:
    converted = image.convertToFormat(QImage.Format.Format_ARGB32)
    raw = bytes(converted.constBits())
    return max(raw[i + 2] for i in range(0, len(raw), 4))


@pytest.mark.parametrize(
    ("text", "lang"),
    [
        ("مرحباً بكم في هذا البرنامج التجريبي", "ar"),
        ("नमस्ते हिन्दी परीक्षण अंतर्राष्ट्रीय", "hi"),
    ],
    ids=["arabic-rtl", "hindi-devanagari"],
)
@pytest.mark.parametrize("dpr", [1.0, 2.0], ids=["1x-dpr", "2x-dpr"])
def test_translucent_overlapping_scripts_do_not_double_blend(
    qapp: QApplication, text: str, lang: str, dpr: float
) -> None:
    """Translucent Arabic and Hindi at >64 px must not double-blend join seams."""
    install(tunable_config.configuration({}, {}, {}))
    engine = CaptionLayout(CaptionStyle())
    line = _make_line(1, text, lang)
    ink = Ink(panel="#101418", alpha=0.6)
    direct = _render_line(
        engine, line, 1400, 260, LARGE_TEXT_SIZE, ink, dpr=dpr, disable_cache=True
    )
    _GLYPHS.clear()
    cached = _render_line(
        engine, line, 1400, 260, LARGE_TEXT_SIZE, ink, dpr=dpr, disable_cache=False
    )
    assert len(_GLYPHS) > 0
    # Single-blend white@0.6 over #101418 (R=16) peaks at ~159; double-blend hits ~216.
    assert _max_red_channel(cached) <= _max_red_channel(direct) + 4
    assert (
        _diff_outside_aa_envelope(direct, cached, threshold=_DARWIN_AA_THRESHOLD) == 0
    )


_cjk_cases = pytest.mark.parametrize(
    ("n_chars", "edge"),
    [
        (160, TextEdge.NONE),
        (100, TextEdge.OUTLINE),
    ],
    ids=["160-cjk-plain", "100-cjk-outline"],
)


@_cjk_cases
def test_cjk_2x_dpr_full_screen_does_not_thrash_cache(
    qapp: QApplication, n_chars: int, edge: TextEdge
) -> None:
    _paint_cjk_frames(n_chars, edge)


@pytest.mark.timing
@_cjk_cases
def test_cjk_2x_dpr_full_screen_repaints_within_frame_budget(
    qapp: QApplication, n_chars: int, edge: TextEdge
) -> None:
    elapsed_ms = _paint_cjk_frames(n_chars, edge)
    if not budgets_not_judged():
        assert elapsed_ms < budgets.FRAME.ms


def _paint_cjk_frames(n_chars: int, edge: TextEdge) -> float:
    """Dense CJK at 2.0x DPR / 4.0x hits cache on frame 2 within the 8 ms frame budget."""
    install(tunable_config.configuration({}, {}, {}))
    _GLYPHS.clear()
    engine = CaptionLayout(CaptionStyle())
    rows = n_chars // 20
    lines = [
        _make_line(i, "".join(chr(0x4E00 + i * 20 + j) for j in range(20)), "zh")
        for i in range(rows)
    ]
    laids = [engine.laid(ln, 1880, LARGE_TEXT_SIZE) for ln in lines]
    img = QImage(3840, 2080, QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(2.0)
    ink = Ink(panel="#101418", edge=edge)

    def paint_all() -> None:
        with QPainter(img) as p:
            for i, (ln, ld) in enumerate(zip(lines, laids, strict=True)):
                engine.paint(p, ln, ld, QPointF(10.0, 10.0 + i * 120.0), ink)

    paint_all()
    before = set(_GLYPHS._entries)
    t0 = time.perf_counter()
    paint_all()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert before == set(_GLYPHS._entries)
    assert _GLYPHS.bytes_used <= 64 * 1024 * 1024

    # Returning to 1.0x DPR trims the cache back to the 1.0x ceiling (16 MB).
    img_1x = QImage(1200, 240, QImage.Format.Format_ARGB32_Premultiplied)
    img_1x.setDevicePixelRatio(1.0)
    with QPainter(img_1x) as p:
        engine.paint(p, lines[0], laids[0], QPointF(10.0, 10.0), Ink(panel="#101418"))
    assert _GLYPHS.bytes_used <= 16 * 1024 * 1024
    return elapsed_ms


def test_empty_rect_glyphs_bounded_under_varying_rgb(qapp: QApplication) -> None:
    """0-byte empty-rect entries cannot grow past the entry cap under varying RGBs."""
    install(tunable_config.configuration({}, {}, {}))
    _GLYPHS.clear()
    engine = CaptionLayout(CaptionStyle())
    line = _make_line(1, "     ", "en")
    laid = engine.laid(line, 800, LARGE_TEXT_SIZE)
    img = QImage(800, 200, QImage.Format.Format_ARGB32_Premultiplied)
    for step in range(5000):
        with QPainter(img) as p:
            engine.paint(
                p,
                line,
                laid,
                QPointF(10.0, 10.0),
                Ink(original=QColor(step % 256, (step // 256) % 256, 200)),
            )
    assert len(_GLYPHS) <= 4096


def test_live_caption_with_established_prefix_uses_cache_and_matches_direct(
    qapp: QApplication,
) -> None:
    """Live captions with a settled prefix (established > 0) use the large-glyph cache."""
    install(tunable_config.configuration({}, {}, {}))
    engine = CaptionLayout(CaptionStyle())
    line = _make_line(
        1,
        "Hello world live caption text",
        "en",
        live=True,
        established=11,
    )
    ink = Ink(panel="#101418")
    direct = _render_line(
        engine, line, 1400, 240, LARGE_TEXT_SIZE, ink, disable_cache=True
    )
    _GLYPHS.clear()
    cached = _render_line(
        engine, line, 1400, 240, LARGE_TEXT_SIZE, ink, disable_cache=False
    )
    assert len(_GLYPHS) > 0
    assert (
        _diff_outside_aa_envelope(direct, cached, threshold=_DARWIN_AA_THRESHOLD) == 0
    )


def test_reading_lines_with_per_link_colours_use_cache_and_match_direct(
    qapp: QApplication,
) -> None:
    """Per-link-coloured reading lines above 64 physical px hit the glyph cache."""
    install(tunable_config.configuration({}, {}, {}))
    rfont = QFont("Segoe UI")
    rfont.setPixelSize(42)
    placed = tuple(
        Placed(x * 110.0, 50.0, syl, x)
        for x, syl in enumerate(["nǐ", "hǎo", "shì", "jiè", "cè", "shì"])
    )
    distinct = [
        QColor("#ff6666"),
        QColor("#66ff66"),
        QColor("#6666ff"),
        QColor("#ffff66"),
        QColor("#ff66ff"),
        QColor("#66ffff"),
    ]

    def paint_readings(*, disable_cache: bool) -> QImage:
        img = QImage(1600, 240, QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(2.0)
        img.fill(QColor("#101418"))
        with _direct_draw_mode(disable_cache), QPainter(img) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            reading_lines.draw(
                p, placed, rfont, QPointF(10.0, 10.0), QColor("#ffffff"), distinct
            )
        return img

    direct = paint_readings(disable_cache=True)
    _GLYPHS.clear()
    cached = paint_readings(disable_cache=False)
    assert len(_GLYPHS) > 0
    assert _diff_outside_aa_envelope(direct, cached, threshold=4) == 0


def test_oversized_glyph_fallback_restores_painter_pen_alpha(
    qapp: QApplication,
) -> None:
    """An oversized-glyph fallback must not clobber pen alpha for subsequent runs."""
    try:
        install(
            tunable_config.configuration(
                {}, {"caption_window.large_glyph_cache_mb": 4}, {}
            )
        )
        _GLYPHS.clear()
        small_font = QFont("Segoe UI")
        small_font.setPixelSize(36)
        small_layout = QTextLayout("AB", small_font)
        small_layout.beginLayout()
        small_layout.createLine().setLineWidth(400)
        small_layout.endLayout()
        small_runs = small_layout.glyphRuns()

        huge_font = QFont("Segoe UI")
        huge_font.setPixelSize(2000)
        huge_layout = QTextLayout("M", huge_font)
        huge_layout.beginLayout()
        huge_layout.createLine().setLineWidth(6000)
        huge_layout.endLayout()
        huge_runs = huge_layout.glyphRuns()

        colour = QColor(255, 255, 255)
        colour.setAlphaF(0.5)

        img = QImage(400, 200, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(QColor("#000000"))
        with QPainter(img) as p:
            # First run (<=64 px) sets pen_set=True; second run exceeds 4 MB cache
            # limit and takes the oversized fallback; third run (<=64 px) relies on
            # painter's pen still having alpha=0.5.
            draw_glyph_runs(p, QPointF(10.0, 40.0), [*small_runs, *huge_runs], colour)
            assert len(_GLYPHS) == 0
            assert p.pen().color().alphaF() == pytest.approx(0.5, abs=0.02)

        # Render a third fallback run after the oversized fallback in one
        # draw_glyph_runs call with distinct x-positions so only "B" lands in
        # the right crop.
        offscreen_huge = QTextLayout("M", huge_font)
        offscreen_huge.beginLayout()
        ln = offscreen_huge.createLine()
        ln.setLineWidth(4000)
        ln.setPosition(QPointF(5000.0, 0.0))
        offscreen_huge.endLayout()
        left_layout = QTextLayout("A", small_font)
        left_layout.beginLayout()
        left_layout.createLine().setLineWidth(200)
        left_layout.endLayout()
        right_layout = QTextLayout("B", small_font)
        right_layout.beginLayout()
        rline = right_layout.createLine()
        rline.setLineWidth(200)
        rline.setPosition(QPointF(120.0, 0.0))
        right_layout.endLayout()

        check = QImage(300, 100, QImage.Format.Format_ARGB32_Premultiplied)
        check.fill(QColor("#000000"))
        with QPainter(check) as p:
            draw_glyph_runs(
                p,
                QPointF(10.0, 20.0),
                [
                    *left_layout.glyphRuns(),
                    *offscreen_huge.glyphRuns(),
                    *right_layout.glyphRuns(),
                ],
                colour,
            )
        # Right half ("B") must be drawn at alpha=0.5 (~128), NOT clobbered to 255.
        right_crop = check.copy(100, 0, 200, 100)
        assert _max_red_channel(right_crop) <= 145
    finally:
        install(tunable_config.configuration({}, {}, {}))


def _unhinted_glyph_runs(text: str, pixel_size: int = 84) -> list[QGlyphRun]:
    """Build unhinted large-text glyph runs matching macOS CoreText fractional placement."""
    font = QFont("Segoe UI")
    font.setPixelSize(pixel_size)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    layout = QTextLayout(text, font)
    layout.beginLayout()
    layout.createLine().setLineWidth(2000)
    layout.endLayout()
    return layout.glyphRuns()


def _paint_runs_image(
    runs: list[QGlyphRun],
    at: QPointF,
    colour: QColor,
    *,
    width: int,
    height: int,
    dpr: float,
    offsets: tuple[tuple[float, float], ...] = (),
    use_cache: bool,
) -> QImage:
    img = QImage(
        math.ceil(width * dpr),
        math.ceil(height * dpr),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    img.setDevicePixelRatio(dpr)
    img.fill(QColor("#101418"))
    with QPainter(img) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        if use_cache:
            draw_glyph_runs(p, at, runs, colour, offsets=offsets)
        else:
            p.setPen(colour)
            if offsets:
                for dx, dy in offsets:
                    for run in runs:
                        p.drawGlyphRun(QPointF(at.x() + dx, at.y() + dy), run)
            else:
                for run in runs:
                    p.drawGlyphRun(at, run)
    return img


@pytest.mark.parametrize("mode", ["plain", "outline", "translucent-overlap"])
@pytest.mark.parametrize("dpr", [1.0, 2.0], ids=["1x-dpr", "2x-dpr"])
def test_fractional_subpixel_glyphs_match_direct_drawing(
    qapp: QApplication, mode: str, dpr: float
) -> None:
    """Fractional subpixel positions match direct drawGlyphRun across plain,
    outline, and translucent overlapping runs even after warming integer phase."""
    install(tunable_config.configuration({}, {}, {}))
    _GLYPHS.clear()
    text = "नमस्ते हिन्दी परीक्षण" if mode == "translucent-overlap" else "Wavey AVTo 12345"
    runs = _unhinted_glyph_runs(text, pixel_size=84)
    # Shift positions by non-integer subpixel amounts so every platform exercises
    # continuous fractional coordinates like macOS CoreText. Keep GPOS-joined
    # Devanagari glyphs on their shaped relative offsets while shifting the line
    # to a fractional subpixel origin.
    if mode == "translucent-overlap":
        shifted = runs
    else:
        shifted = []
        for run in runs:
            copy = QGlyphRun(run)
            positions = copy.positions()
            copy.setPositions(
                [
                    QPointF(
                        pos.x() + (i % 4) * (0.25 / dpr) + (0.04 / dpr),
                        pos.y() + ((i + 1) % 4) * (0.25 / dpr),
                    )
                    for i, pos in enumerate(positions)
                ]
            )
            shifted.append(copy)

    offsets: tuple[tuple[float, float], ...] = ()
    colour = QColor("#ffffff")
    if mode == "outline":
        step = 3.0 / dpr
        offsets = (
            (0.0, 0.0),
            (-step, 0.0),
            (step, 0.0),
            (0.0, -step),
            (0.0, step),
            (-step, -step),
            (step, -step),
            (-step, step),
            (step, step),
        )
        colour = QColor("#000000")
    elif mode == "translucent-overlap":
        colour = QColor(255, 255, 255)
        colour.setAlphaF(0.6)

    # Warm the cache at integer (0, 0) phase first so omitting phase from the
    # cache key would reuse the wrong-phase pixmap on the fractional draw below.
    _paint_runs_image(
        runs,
        QPointF(20.0, 20.0),
        colour,
        width=1100,
        height=200,
        dpr=dpr,
        offsets=offsets,
        use_cache=True,
    )

    at = QPointF(20.0 + 0.5 / dpr, 20.0 + 0.25 / dpr)
    direct = _paint_runs_image(
        shifted,
        at,
        colour,
        width=1100,
        height=200,
        dpr=dpr,
        offsets=offsets,
        use_cache=False,
    )
    cached = _paint_runs_image(
        shifted,
        at,
        colour,
        width=1100,
        height=200,
        dpr=dpr,
        offsets=offsets,
        use_cache=True,
    )
    assert len(_GLYPHS) > 0
    if mode == "translucent-overlap":
        assert _max_red_channel(cached) <= _max_red_channel(direct) + 4
    outside = _diff_outside_aa_envelope(
        direct, cached, threshold=_SUBPIXEL_AA_THRESHOLD
    )
    assert outside == 0, (
        f"{mode}@{dpr}x: {outside} pixels fell outside 1-px AA envelope"
    )

    # Exact quarter-pixel offset with unhinted glyphs also avoids large pixel drift.
    if mode in ("plain", "outline"):
        quarter_runs = [QGlyphRun(run) for run in runs]
        for run in quarter_runs:
            run.setPositions(
                [QPointF(round(pos.x()), round(pos.y())) for pos in run.positions()]
            )
        exact_at = QPointF(20.0 + 0.5 / dpr, 20.0 + 0.5 / dpr)
        direct_q = _paint_runs_image(
            quarter_runs,
            exact_at,
            colour,
            width=1100,
            height=200,
            dpr=dpr,
            offsets=offsets,
            use_cache=False,
        )
        cached_q = _paint_runs_image(
            quarter_runs,
            exact_at,
            colour,
            width=1100,
            height=200,
            dpr=dpr,
            offsets=offsets,
            use_cache=True,
        )
        # FreeType overlap micro-delta is ~13/255; phase mismatch is ~180/255.
        over, max_diff = _diff_over(direct_q, cached_q, threshold=16)
        assert over == 0, (
            f"{mode}@{dpr}x exact quarter-pixel: {over} pixels differed > 16/255 "
            f"(max channel diff {max_diff})"
        )


@pytest.mark.parametrize("dpr", [1.0, 2.0], ids=["1x-dpr", "2x-dpr"])
def test_subpixel_phase_cache_keys_differentiate_and_reuse(
    qapp: QApplication, dpr: float
) -> None:
    """Distinct quarter-pixel phases cache separately; identical phases reuse."""
    install(tunable_config.configuration({}, {}, {}))
    _GLYPHS.clear()
    runs = _unhinted_glyph_runs("A", pixel_size=84)
    for run in runs:
        run.setPositions([QPointF(0.0, 0.0)])
    colour = QColor("#ffffff")

    def paint_at(dx_dev: float, dy_dev: float) -> None:
        _paint_runs_image(
            runs,
            QPointF(20.0 + dx_dev / dpr, 20.0 + dy_dev / dpr),
            colour,
            width=200,
            height=200,
            dpr=dpr,
            use_cache=True,
        )

    # Integer coordinate creates a single (0, 0) phase entry.
    paint_at(0.0, 0.0)
    assert len(_GLYPHS) == 1
    first_keys = set(_GLYPHS._entries)

    # Identical coordinate and another coordinate in the same bin reuse it.
    paint_at(0.0, 0.0)
    paint_at(0.05, -0.05)
    assert set(_GLYPHS._entries) == first_keys

    # Each distinct quarter-pixel phase adds one distinct cache entry.
    expected = 1
    for dx_dev, dy_dev in ((0.25, 0.0), (0.5, 0.0), (0.75, 0.0), (0.0, 0.5)):
        paint_at(dx_dev, dy_dev)
        expected += 1
        assert len(_GLYPHS) == expected

    # Repainting all distinct phases hits the existing entries without thrashing.
    before = set(_GLYPHS._entries)
    for dx_dev, dy_dev in (
        (0.0, 0.0),
        (0.25, 0.0),
        (0.5, 0.0),
        (0.75, 0.0),
        (0.0, 0.5),
    ):
        paint_at(dx_dev, dy_dev)
    assert set(_GLYPHS._entries) == before
