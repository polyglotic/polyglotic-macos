"""Word links retain their colours and arrows across caption layouts (decision
0132)."""

from dataclasses import replace
from functools import partial
from itertools import cycle
from typing import Any

import pytest
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget
from tests.budget_judge import sampled, within
from tests.ui_next.hand_clock import wheel
from tests.ui_next.made_up import EN, finished_updates, live_update
from tests.ui_next.test_caption_window import window_of
from tests.window_sweep import kept_widgets
from tools.recorded_captions import (
    APP,
    BOUGHT,
    CONTROLS,
    FRUIT,
    GAME,
    OKAY,
    WEEKEND,
    ZH,
    clause,
    finished,
    live,
)

from polyglotic_desktop.core.listening.captions import Clause
from polyglotic_desktop.core.listening.display import (
    LIVE_TRAIL,
    DisplayOptions,
    RowKind,
    WordLinks,
)
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ui_next import caption_window as caption_window_module
from polyglotic_desktop.ui_next.caption_window import (
    CaptionWindow,
    caption_style,
)
from polyglotic_desktop.ui_next.render import caption_layout
from polyglotic_desktop.ui_next.render.caption_layout import (
    CJK_FAMILIES,
    LINK_MARK,
    CaptionLayout,
    CaptionStyle,
    Ink,
    LaidLine,
)
from polyglotic_desktop.ui_next.render.caption_marks import CaptionMarks, link_colour
from polyglotic_desktop.ui_next.views.arrivals import Arrival
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Line
from polyglotic_desktop.ui_next.views.flow import Cut, FlowOptions

ROWS = FlowOptions()
PAIRED = FlowOptions(share=True, split=True)
EVERY = (ROWS, PAIRED)


def lines_of(*updates: object, links: WordLinks = WordLinks.COLOURS) -> CaptionLines:
    view = CaptionLines((APP,), EN, keep=20, options=DisplayOptions(word_links=links))
    view.set_models(True)
    for update in updates:
        view.apply(update)  # type: ignore[arg-type]
    return view


def engine_of(flow: FlowOptions, **style: object) -> CaptionLayout:
    return CaptionLayout(CaptionStyle(link_room=True, flow=flow, **style))  # type: ignore[arg-type]


# -- word links ------------------------------------------------------------------------


def test_two_clauses_on_one_line_keep_separate_links_and_hover_colours() -> None:
    """Pairing across clauses uses unique IDs even when classes share a swatch."""
    (line,) = lines_of(finished("a", WEEKEND, OKAY)).lines
    marks = CaptionMarks(None)
    marks.set_look(WordLinks.COLOURS)
    colours: dict[int, set[str]] = {}
    for index, row in enumerate(line.rows):
        for _, _, format_ in marks(line, index):
            if format_.hasProperty(LINK_MARK):
                link = int(format_.property(LINK_MARK))
                colours.setdefault(row.clause, set()).add(
                    link_colour(marks.panel, link, line.key)
                )
    assert len(colours[0]) == 4 and len(colours[1]) == 1
    assert colours[0].isdisjoint(colours[1])


@pytest.mark.parametrize("style", [WordLinks.COLOURS, WordLinks.ARROWS])
def test_link_fade_uses_both_visible_words_and_clock(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, style: WordLinks
) -> None:
    window = window_of(qapp, captions=1)
    kept_widgets.append(window)
    window.set_look(replace(window.look, word_links=style))
    now = [10.0]
    window.clock = lambda: now[0]
    window.frames._link_fades.clear()
    window.frames._link_fades_pending.clear()
    line = window.view.lines[-1]
    glyphs: list[tuple[QColor, QColor, float]] = []
    connectors: list[float] = []
    connector_inks: list[float] = []
    coloured_words = caption_layout._coloured_words

    def record_words(*args: Any, **kwargs: Any) -> Any:
        words = coloured_words(*args, **kwargs)
        row = args[2]
        fades = args[6]
        clause = args[5]
        assert isinstance(row, QColor) and isinstance(fades, dict)
        for (_, _, colour, link), (_, _, actual) in zip(args[0], words, strict=True):
            final = caption_layout.link_ink(colour, args[1], row)
            glyphs.append((QColor(row), QColor(actual), fades[(clause, link)]))
            share = fades[(clause, link)]
            expected = QColor.fromRgbF(
                row.redF() + (final.redF() - row.redF()) * share,
                row.greenF() + (final.greenF() - row.greenF()) * share,
                row.blueF() + (final.blueF() - row.blueF()) * share,
                row.alphaF() + (final.alphaF() - row.alphaF()) * share,
            )
            assert actual.getRgbF() == pytest.approx(expected.getRgbF(), abs=1 / 255)
        return words

    monkeypatch.setattr(caption_layout, "_coloured_words", record_words)
    if style is WordLinks.COLOURS:
        bar_strokes = caption_layout._bar_strokes

        def record_bars(*args: Any, **kwargs: Any) -> Any:
            fades = args[4]
            clause = args[3]
            assert isinstance(fades, dict)
            connectors.extend(fades[(clause, bar[2])] for bar in args[0])
            strokes = bar_strokes(*args, **kwargs)
            connector_inks.extend(colour.alphaF() for colour, _, _ in strokes)
            return strokes

        monkeypatch.setattr(caption_layout, "_bar_strokes", record_bars)
    else:
        arrow_curves = caption_layout._arrow_curves

        def record_arrow_curves(*args: Any, **kwargs: Any) -> Any:
            fades = args[2] if len(args) > 2 else kwargs.get("fades")
            if isinstance(fades, dict):
                for row, _, links in args[0]:
                    connectors.extend(
                        fades[(row.row.clause, linked[3])] for linked in links
                    )
            curves = arrow_curves(*args, **kwargs)
            if isinstance(fades, dict):
                connector_inks.extend(colour.alphaF() for colour, _, _ in curves)
            return curves

        monkeypatch.setattr(caption_layout, "_arrow_curves", record_arrow_curves)

    frames = []
    connector_frames = []
    for elapsed in (0.0, 0.35):
        now[0] = 10.0 + elapsed
        progress = window.link_fades(line)
        assert progress and all(
            share == pytest.approx(elapsed / 0.7) for share in progress.values()
        )
        glyphs.clear()
        connectors.clear()
        connector_inks.clear()
        window.canvas.repaint()
        frames.append(window.canvas.grab().toImage())
        assert glyphs and all(
            share == pytest.approx(elapsed / 0.7) for _, _, share in glyphs
        )
        assert connectors and all(
            share == pytest.approx(elapsed / 0.7) for share in connectors
        )
        assert connector_inks
        connector_frames.append(max(connector_inks))
        if elapsed == 0.0:
            assert all(
                actual.getRgbF() == pytest.approx(plain.getRgbF())
                for plain, actual, _ in glyphs
            )
    dirty = window.canvas._layout.link_area(line.key)
    whole = window.canvas._layout.line_area(line.key)
    assert dirty is not None and whole is not None
    assert whole.contains(dirty) and dirty != whole
    # The timer owns the terminal repaint: crossing the deadline removes the
    # animation only after queuing that last affected region.
    updated = []
    canvas_type = type(window.canvas)
    update = canvas_type.update

    def record_update(widget: QWidget, *args: Any) -> None:
        if widget is window.canvas and args:
            updated.append(args[0])
        update(widget, *args)

    monkeypatch.setattr(canvas_type, "update", record_update)
    glyphs.clear()
    connectors.clear()
    connector_inks.clear()
    now[0] = 10.71
    window._tick()
    qapp.processEvents()
    frames.append(window.canvas.grab().toImage())
    assert not window.frames._link_fades_pending
    assert updated and dirty in updated and whole not in updated
    assert glyphs and all(share == pytest.approx(1.0) for _, _, share in glyphs)
    assert connectors and all(share == pytest.approx(1.0) for share in connectors)
    assert connector_inks
    connector_frames.append(max(connector_inks))
    assert connector_frames[0] == pytest.approx(0.0)
    assert connector_frames[1] == pytest.approx(connector_frames[2] / 2, abs=1 / 255)
    assert frames[0] != frames[1] != frames[2]
    assert not window._layout.tick_timer.isActive()


def test_staggered_link_fades_only_dirty_the_links_still_finishing(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = window_of(qapp, captions=1)
    kept_widgets.append(window)
    window.set_look(replace(window.look, word_links=WordLinks.COLOURS))
    now = [30.0]
    window.clock = lambda: now[0]
    window.frames._link_fades.clear()
    window.frames._link_fades_pending.clear()
    line = window.view.lines[-1]
    window.canvas.repaint()
    window.link_fades(line)
    first, second = sorted(window.frames._link_fades)[:2]
    window.frames._link_fades = {first: 30.0, second: 30.35}
    window.frames._link_fades_pending = {first, second}
    first_area = window.canvas._layout.link_area(line.key, {(first[1], first[2])})
    second_area = window.canvas._layout.link_area(line.key, {(second[1], second[2])})
    assert first_area is not None and second_area is not None

    updated = []
    canvas_type = type(window.canvas)
    update = canvas_type.update

    def record_update(widget: QWidget, *args: Any) -> None:
        if widget is window.canvas and args:
            updated.append(args[0])
        update(widget, *args)

    monkeypatch.setattr(canvas_type, "update", record_update)
    window._wake()
    now[0] = 30.71
    window._tick()
    assert window.frames._link_fades_pending == {second}
    assert updated[-1] == first_area.united(second_area)
    updated.clear()

    now[0] = 31.06
    window._tick()
    assert not window.frames._link_fades_pending
    assert updated == [second_area]
    assert not window._layout.tick_timer.isActive()


def test_link_fade_repaint_and_scroll_do_not_restart(qapp: QApplication) -> None:
    window = window_of(qapp, captions=8)
    kept_widgets.append(window)
    window.set_look(replace(window.look, word_links=WordLinks.ARROWS))
    now = [20.0]
    window.clock = lambda: now[0]
    window.frames._link_fades.clear()
    window.frames._link_fades_pending.clear()
    line = window.view.lines[-1]
    window.link_fades(line)
    started = dict(window.frames._link_fades)
    window.canvas.repaint()
    now[0] += 0.7
    finished_fade = window.link_fades(line)
    assert finished_fade and all(
        share == pytest.approx(1.0) for share in finished_fade.values()
    )
    wheel(window, 1)
    window.go_live()
    window.canvas.repaint()
    now[0] += 20.0  # repainting after a scroll back keeps the same start time
    finished_fade = window.link_fades(line)
    assert finished_fade and all(
        share == pytest.approx(1.0) for share in finished_fade.values()
    )
    assert all(
        window.frames._link_fades[key] == since for key, since in started.items()
    )


@pytest.mark.parametrize("reason", ["zero", "reduced-motion"])
def test_link_fade_is_instant_for_zero_or_reduced_motion(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
) -> None:
    if reason == "zero":
        monkeypatch.setattr(
            type(caption_window_module.LINK_FADE_SEC),
            "value",
            property(lambda _tunable: 0.0),
        )
    else:
        monkeypatch.setattr(caption_window_module, "reduced_motion", lambda: True)
    window = window_of(qapp, captions=1)
    kept_widgets.append(window)
    window.set_look(replace(window.look, word_links=WordLinks.COLOURS))
    window.frames._link_fades.clear()
    window.frames._link_fades_pending.clear()
    line = window.view.lines[-1]
    finished_fade = window.link_fades(line)
    assert finished_fade and all(
        share == pytest.approx(1.0) for share in finished_fade.values()
    )
    assert not window.frames._link_fades_pending


def test_video_links_show_a_contrasting_edge_over_matching_footage(
    qapp: QApplication,
) -> None:
    (line,) = lines_of(finished("a", OKAY)).lines
    marks = CaptionMarks(None)
    panel = replace(marks.panel, opacity=0.0)
    marks.set_look(WordLinks.COLOURS, panel)
    engine = engine_of(ROWS)
    laid = engine.laid(line, 500, 1.0)
    ink = Ink(panel=panel.background, panel_opacity=panel.opacity)
    scene = QImage(500, 180, QImage.Format.Format_RGB32)
    scene.fill(QColor("#a0a0a0"))
    with QPainter(scene) as painter:
        engine.paint(painter, line, laid, QPointF(0, 0), ink, marks)
    # Grey marks are on a grey scene. The contrasting edge is the only black ink.
    assert QColor("#000000").rgb() in (
        scene.pixel(x, y) for y in range(scene.height()) for x in range(scene.width())
    )


def test_joined_card_layout_and_links_match_a_fresh_paint_after_resizing(
    qapp: QApplication,
) -> None:
    (line,) = lines_of(finished("card", WEEKEND, OKAY), links=WordLinks.ARROWS).lines
    engine = engine_of(PAIRED, arrows=True)
    marks = CaptionMarks(None)

    def draw(laid: LaidLine, clip_top: int, alpha: float) -> QImage:
        image = QImage(600, 350, QImage.Format.Format_ARGB32)
        image.fill(QColor("black"))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipRect(QRectF(0, clip_top, image.width(), image.height()))
        ink = Ink(
            said_in_link_colours=True, translation_in_link_colours=True, alpha=alpha
        )
        engine.paint(painter, line, laid, QPointF(5.25, 10.5), ink, marks)
        painter.end()
        return image

    for width in (580, 575, 160, 580):
        cached = engine.laid(line, width, 1.0)
        assert engine.laid(line, width, 1.0) is cached
        fresh = engine_of(PAIRED, arrows=True).laid(line, width, 1.0)
        assert cached.height == fresh.height
        for links in (WordLinks.ARROWS, WordLinks.OFF, WordLinks.ARROWS):
            marks.set_look(links)
            for clip, alpha in ((0, 1.0), (0, 1.0), (45, 0.6), (0, 1.0)):
                assert draw(cached, clip, alpha) == draw(fresh, clip, alpha)


def test_wrapped_translation_keeps_its_words_whole(qapp: QApplication) -> None:
    clause = Clause(
        "五六七八九十。",
        {EN: "Found fifteen green flags on the other side of the great river."},
    )
    (line,) = lines_of(
        finished(
            "sample", Clause("一二三四", {EN: "Seven runners scored points."}), clause
        )
    ).lines
    laid = engine_of(PAIRED).laid(line, 260, 1.0)
    text = clause.translations[EN]
    rows = [
        r for r in laid.rows if r.row.kind is RowKind.TRANSLATION and r.row.clause == 1
    ]
    assert "".join(row.row.text for row in rows) == text
    assert len(rows) > 1 and all(row.layout.lineCount() == 1 for row in rows)
    for row in rows[1:]:
        at = row.start
        assert not (text[at - 1].isalpha() and text[at].isalpha())


def painted(engine: CaptionLayout, line: Line, width: int) -> tuple[QImage, LaidLine]:
    marks = CaptionMarks(None)
    marks.set_look(WordLinks.ARROWS)
    laid = engine.laid(line, width, 1.0)
    image = QImage(width + 20, int(laid.height) + 20, QImage.Format.Format_ARGB32)
    image.fill(QColor("#000000"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    engine.paint(painter, line, laid, QPointF(10, 10), Ink(), marks)
    painter.end()
    return image, laid


@pytest.mark.parametrize("flow", [ROWS, PAIRED])
@pytest.mark.parametrize("links", [WordLinks.ARROWS, WordLinks.COLOURS])
def test_arrows_paint_curves_without_underlines_in_every_layout(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    flow: FlowOptions,
    links: WordLinks,
) -> None:
    (line,) = lines_of(finished("a", GAME, CONTROLS), links=links).lines
    engine = engine_of(flow, arrows=links is WordLinks.ARROWS)
    marks = CaptionMarks(None)
    marks.set_look(links)
    work = {"underlines": 0, "curves": 0}

    def underlines(*args: object, **kwargs: object) -> None:
        work["underlines"] += 1

    paint_curves = caption_layout._flow_arrows

    def curves(*args: Any, **kwargs: Any) -> None:
        work["curves"] += 1
        paint_curves(*args, **kwargs)

    monkeypatch.setattr(caption_layout, "_underlines", underlines)
    monkeypatch.setattr(caption_layout, "_flow_arrows", curves)
    laid = engine.laid(line, 900, 1.0)
    image = QImage(920, int(laid.height) + 20, QImage.Format.Format_ARGB32)
    with QPainter(image) as painter:
        engine.paint(painter, line, laid, QPointF(10, 10), Ink(), marks)

    if links is WordLinks.ARROWS:
        assert work["underlines"] == 0
        assert work["curves"] > 0
    else:
        assert work["underlines"] == sum(bool(row.links) for row in line.rows)
        assert work["curves"] == 0


@pytest.mark.parametrize("flow", [ROWS, PAIRED])
def test_arrows_join_a_word_to_its_counterpart_in_every_line_pair(
    qapp: QApplication, flow: FlowOptions
) -> None:
    """Arrows were turned off whenever captions filled the width: the pour had no
    facing rows to join."""
    (line,) = lines_of(finished("a", GAME, CONTROLS), links=WordLinks.ARROWS).lines
    image, laid = painted(engine_of(flow, arrows=True), line, 900)
    said = next(r for r in laid.rows if r.row.kind is RowKind.ORIGINAL)
    meant = next(r for r in laid.rows if r.row.kind is RowKind.TRANSLATION)
    bottom = said.top + said.layout.lineAt(0).height()
    top = meant.top + meant.layout.lineAt(0).y()
    third = (top - bottom) / 3
    assert third > 3
    # the middle of the room between the two lines: only a curve is there
    crossing = sum(
        1
        for y in range(int(10 + bottom + third), int(10 + top - third))
        for x in range(image.width())
        if image.pixelColor(x, y).lightness() > 60
    )
    assert crossing > 20


# -- every character laid, whatever the options ------------------------------------------


@pytest.mark.parametrize("flow", EVERY)
def test_the_engine_lays_every_character_in_lines_inside_the_width(
    qapp: QApplication, flow: FlowOptions
) -> None:
    view = lines_of(
        finished("a", GAME, CONTROLS, WEEKEND, OKAY), live("b", FRUIT, BOUGHT)
    )
    engine = engine_of(flow)
    for width in (240, 420, 610, 900, 1500):
        for line in view.lines:
            laid = engine.laid(line, width, 1.0)
            assert laid.poured and laid.height > 0
            assert laid.breaks and laid.breaks[-1] == pytest.approx(laid.height)
            for row in laid.rows:
                layout = row.layout
                held = sum(
                    layout.lineAt(n).textLength() for n in range(layout.lineCount())
                )
                display = (
                    row.row.text.rstrip() + "..." if row.continues else row.row.text
                )
                assert layout.text() == display
                assert held == len(display)
                # A live caption's trail is added after layout and can overhang by its
                # own width.
                hang = 0.0
                if row.row.text.endswith(LIVE_TRAIL):
                    hang = QFontMetricsF(layout.font()).horizontalAdvance(LIVE_TRAIL)
                for n in range(layout.lineCount()):
                    box = layout.lineAt(n).naturalTextRect()
                    assert box.right() <= width + hang + 1.0


# -- in a caption window, within today's budgets -----------------------------------------


def a_chinese_face() -> None:
    """Fallback fonts can change the line height on Linux."""
    font = QFont()
    font.setFamilies(list(CJK_FAMILIES["zh"]))
    if not QFontMetricsF(font).inFont("我"):
        pytest.skip("no Chinese in the faces the captions name (Linux CI's fonts)")


def flow_window(qapp: QApplication, captions: int = 30) -> CaptionWindow:
    """An Everyday window with coloured word links and reduced motion."""
    look = CaptionLook(arrival=Arrival.STEP, word_links=WordLinks.COLOURS)
    window = window_of(qapp, captions=captions, look=look)
    kept_widgets.append(window)
    window.canvas.repaint()
    return window


def test_word_links_are_drawn_in_every_option(qapp: QApplication) -> None:
    """Colours in each - no option turns them off - and Arrows too."""
    window = flow_window(qapp, captions=8)
    marks = window.marks
    linked = sum(
        1
        for line, _, _ in window.canvas.placed
        for n in range(len(line.rows))
        for mark in marks(line, n)
        if mark[2].hasProperty(LINK_MARK)
    )
    assert linked > 0
    assert caption_style(CaptionLook(word_links=WordLinks.ARROWS)).arrows


@pytest.mark.timing
def test_a_resize_step_is_within_a_frame(qapp: QApplication) -> None:
    window = flow_window(qapp, captions=150)
    width, height = window.width(), window.height()

    def step(n: int) -> None:
        window.resize(width - 150 + n * 9, height + n)
        window.canvas.repaint()

    within(budgets.FRAME, lambda: sampled(qapp, [partial(step, n) for n in range(30)]))


@pytest.mark.timing
def test_a_live_update_is_within_a_new_captions_budget(qapp: QApplication) -> None:
    window = flow_window(qapp, captions=150)
    pool = finished_updates(8)
    grown = [
        replace(
            live_update("app-live"),
            clauses=tuple(
                Clause(
                    f"{c.original} {'and more ' * n}",
                    {EN: f"{c.translations[EN]} {'and more ' * n}"},
                    c.links,
                )
                for c in pool[n % 8].clauses
            ),
        )
        for n in range(12)
    ]
    # as many as the tries take: 24 a try, and a busy PC's third ran out
    updates = cycle(grown)

    def arrive() -> None:
        window.view.apply(next(updates))
        window.apply_changed(new_caption=False)
        window.canvas.repaint()

    within(budgets.NEW_CAPTION, lambda: sampled(qapp, [arrive] * 12))


@pytest.mark.parametrize(
    "links", [WordLinks.COLOURS, WordLinks.OFF], ids=["link bars", "links off"]
)
def test_a_caption_cut_off_at_the_top_shows_from_a_whole_line(
    qapp: QApplication, links: WordLinks
) -> None:
    """A caption straddling the top edge stays rendered and naturally clipped at
    PAD."""
    a_chinese_face()
    look = CaptionLook(arrival=Arrival.STEP, word_links=links)
    window = window_of(qapp, captions=20, look=look)
    kept_widgets.append(window)
    canvas = window.canvas
    cut = 0
    for height in range(150, 330, 7):
        window.resize(900, height)
        canvas.grab()
        top = canvas.clear_top
        assert top == pytest.approx(14.0)
        for _, laid, rect in canvas.placed:
            bottoms = [
                rect.top() + row.top + row.layout.boundingRect().bottom()
                for row in laid.rows
            ]
            assert any(bottom > top + 0.01 for bottom in bottoms), (
                height,
                bottoms,
                top,
            )
            cut += rect.top() < top - 0.01
    assert cut


def test_scroll_keeps_visible_rows_of_a_partly_clipped_older_caption(
    qapp: QApplication,
) -> None:
    """A short real scroll does not discard the rest of a clipped caption."""
    window = window_of(qapp, captions=20, look=CaptionLook())
    kept_widgets.append(window)
    window.resize(520, 260)
    window.show()
    window.canvas.grab()

    found = False
    for _ in range(12):
        window.canvas.scroll_by(12)
        assert not window.canvas.grab().isNull()
        top = window.canvas.clear_top
        for _, laid, rect in window.canvas.placed[:-1]:
            if rect.top() >= top:
                continue
            translated = [
                rect.top() + row.top
                for row in laid.rows
                if row.row.kind is RowKind.TRANSLATION
                and rect.top() + row.top >= 14.0
                and rect.top() + row.top + row.layout.boundingRect().bottom()
                <= window.canvas._view_height()
            ]
            if translated:
                found = True
                assert min(translated) >= top - 0.01
                break
        if found:
            break
    assert found


def test_a_translation_stays_visible_after_its_original_scrolls_out(
    qapp: QApplication,
) -> None:
    """When an original scrolls above PAD, its still-visible translation stays
    rendered and naturally clipped at PAD until bottom <= PAD."""
    window = flow_window(qapp, captions=20)
    visible_translations_past_original: list[tuple[int, int]] = []
    for height in range(150, 330, 7):
        window.resize(900, height)
        window.canvas.grab()
        top = window.canvas.clear_top
        assert top == pytest.approx(14.0)
        for _, laid, rect in window.canvas.placed:
            visible = [
                row
                for row in laid.rows
                if rect.top() + row.top + row.layout.boundingRect().bottom()
                > top + 0.01
            ]
            assert visible, (height, top)
            originals = {
                row.row.clause for row in visible if row.row.kind is RowKind.ORIGINAL
            }
            visible_translations_past_original.extend(
                (height, row.row.clause)
                for row in visible
                if row.row.kind is RowKind.TRANSLATION
                and row.row.clause not in originals
            )
    assert visible_translations_past_original


def test_the_new_layout_starts_below_the_notice_line(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Captions clip at the foot of the notice."""
    a_chinese_face()
    window = flow_window(qapp, captions=20)
    window.resize(900, 300)
    monkeypatch.setattr(window, "notice_foot", lambda: 61.0)
    window.canvas.grab()
    top = window.canvas.clear_top
    assert top == pytest.approx(61.0)
    drawn = 0
    for _, laid, rect in window.canvas.placed:
        bottoms = [
            rect.top() + row.top + row.layout.boundingRect().bottom()
            for row in laid.rows
        ]
        assert any(bottom > top + 0.01 for bottom in bottoms)
        drawn += sum(1 for bottom in bottoms if bottom > top + 0.01)
    assert drawn


def test_composer_font_width_cache_bounds_unique_tokens_and_keeps_common_words(
    qapp: QApplication,
) -> None:
    """Measured token widths stay bounded per composer font (LRU) across an evening."""
    limit = caption_layout._FlowFont.WIDTHS_KEPT
    engine = engine_of(ROWS)
    view = CaptionLines((APP,), EN, keep=20)
    view.set_models(True)
    for n in range(limit + 200):
        view.apply(
            finished(
                f"w{n}",
                Clause(f"common token{n}", {EN: f"common word{n}"}),
            )
        )
        engine.laid(view.lines[-1], 640, 1.0)
    fonts = [
        font
        for flow in engine._flows.values()
        for font in flow.fonts._fonts.values()  # type: ignore[attr-defined]
    ]
    assert fonts
    for font in fonts:
        assert len(font._widths) <= limit
    assert any("common" in font._widths for font in fonts)


def test_right_aligned_live_ellipsis_stays_inside_text_column_before_speaker_bar(
    qapp: QApplication,
) -> None:
    """Right-aligned own lines ('You') reserve the trailing ellipsis inside the text
    column so it ends where a finished line ends, before the speaker bar; left-aligned
    lines and finished lines without an ellipsis are unchanged."""
    from tools.recorded_captions import MIC

    from polyglotic_desktop.core.lexicon.readings import Reading
    from polyglotic_desktop.core.listening.captions import (
        CaptionKind,
        CaptionUpdate,
        Language,
    )
    from polyglotic_desktop.core.listening.timing import CaptionId

    def zh_readings(text: str, language: str | None) -> list[Reading]:
        pinyin = {
            "我": "wǒ",
            "今": "jīn",
            "天": "tiān",
            "去": "qù",
            "超": "chāo",
            "市": "shì",
            "买": "mǎi",
            "水": "shuǐ",
            "果": "guǒ",
        }
        return (
            [Reading(i, i + 1, pinyin[ch]) for i, ch in enumerate(text) if ch in pinyin]
            if language == "zh"
            else []
        )

    width = 520
    for flow in EVERY:
        engine = engine_of(flow, own_right=True, own_bar=True, reading_lines=("zh",))
        engine.readings = zh_readings

        view = CaptionLines(
            (APP, MIC),
            EN,
            keep=20,
            options=DisplayOptions(trail=True),
            yours=(MIC,),
        )
        view.set_models(True)

        # Finished own line vs live own line (translation carries trailing ellipsis).
        done_clause = Clause(
            "我今天去超市买水果", {EN: "I went to the supermarket to buy fruit"}
        )
        view.apply(
            CaptionUpdate(
                CaptionId("you-done"),
                MIC,
                CaptionKind.FINISHED,
                (done_clause,),
                Language("zh"),
            )
        )
        view.apply(
            CaptionUpdate(
                CaptionId("you-live"),
                MIC,
                CaptionKind.LIVE,
                (done_clause,),
                Language("zh"),
            )
        )
        # Live own line with original only (pinyin + trailing ellipsis on original).
        view.apply(
            CaptionUpdate(
                CaptionId("you-orig-live"),
                MIC,
                CaptionKind.LIVE,
                (Clause("我今天去超市买水果"),),
                Language("zh"),
            )
        )
        # Left-aligned live line must remain flush left.
        view.apply(
            CaptionUpdate(
                CaptionId("other-live"),
                APP,
                CaptionKind.LIVE,
                (done_clause,),
                Language("zh"),
            )
        )

        done_line, live_line, orig_live_line, other_live_line = view.lines
        laid_done = engine.laid(done_line, width, 1.0)
        laid_live = engine.laid(live_line, width, 1.0)
        laid_orig_live = engine.laid(orig_live_line, width, 1.0)
        laid_other = engine.laid(other_live_line, width, 1.0)

        # Finished right-aligned translation ends at the right edge of the column.
        done_tr = next(r for r in laid_done.rows if r.row.kind is RowKind.TRANSLATION)
        live_tr = next(r for r in laid_live.rows if r.row.kind is RowKind.TRANSLATION)
        assert live_tr.row.text.endswith(LIVE_TRAIL)
        done_right = done_tr.layout.lineAt(0).naturalTextRect().right()
        live_right = live_tr.layout.lineAt(0).naturalTextRect().right()
        assert live_right <= width + 0.5
        assert abs(live_right - done_right) <= 1.0
        # Live line shifted left compared to the finished line's start.
        assert live_tr.layout.lineAt(0).position().x() < (
            done_tr.layout.lineAt(0).position().x() - 4.0
        )

        # Original-only live line with pinyin also stays inside the column.
        orig_row = laid_orig_live.rows[-1]
        assert orig_row.row.kind is RowKind.ORIGINAL
        assert orig_row.row.text.endswith(LIVE_TRAIL)
        assert orig_row.layout.lineAt(0).naturalTextRect().right() <= width + 0.5
        if orig_row.above and orig_row.above_font is not None:
            metrics = QFontMetricsF(orig_row.above_font)
            for mark in orig_row.above:
                assert mark.x + metrics.horizontalAdvance(mark.text) <= width + 0.5

        # Left-aligned live line stays at x == 0.
        other_tr = next(r for r in laid_other.rows if r.row.kind is RowKind.TRANSLATION)
        assert other_tr.layout.lineAt(0).position().x() == pytest.approx(0.0)

    # Also prove through a real CaptionWindow with show_mic=True (own_right + own_bar).
    window = flow_window(qapp, captions=0)
    window.set_show_mic(True)
    window.resize(560, 260)
    window.receive(
        CaptionUpdate(
            CaptionId("win-done"),
            MIC,
            CaptionKind.FINISHED,
            (Clause("我今天去超市", {EN: "I went to the store today"}),),
            Language("zh"),
        )
    )
    window.receive(
        CaptionUpdate(
            CaptionId("win-live"),
            MIC,
            CaptionKind.LIVE,
            (Clause("我今天去超市买水果", {EN: "I am buying fruit right now"}),),
            Language("zh"),
        )
    )
    window.grab()
    live_placed = [
        (line, laid)
        for line, laid, _ in window.canvas.placed
        if line.by_you and line.live
    ]
    assert live_placed
    _, live_laid = live_placed[-1]
    last_row = live_laid.rows[-1]
    assert last_row.row.text.endswith(LIVE_TRAIL)
    assert last_row.layout.lineAt(0).naturalTextRect().right() <= live_laid.width + 0.5


def test_joining_a_finished_caption_does_not_strand_appended_words(
    qapp: QApplication,
) -> None:
    """A finished caption joined or revised on the same line key keeps appended
    words on the open final row instead of stranding them on an unpaired pair."""
    view = CaptionLines(
        (APP,), ZH, keep=20, options=DisplayOptions(word_links=WordLinks.ARROWS)
    )
    view.set_models(True)
    engine = engine_of(FlowOptions(cut=Cut.PAIRED, share=True, split=True), arrows=True)

    short = clause(
        "and all of this",
        "還有這些東西。",
        (("this", "這些"),),
        into=ZH,
    )
    view.apply(live("c1", short, language=EN))
    key = view.lines[-1].key
    engine.laid(view.lines[-1], 600, 1.0)

    view.apply(finished("c1", short, language=EN))
    assert view.lines[-1].key == key and not view.lines[-1].live
    engine.laid(view.lines[-1], 600, 1.0)
    (finished_composed,) = engine._kept[key].composed.values()

    joined = clause(
        "and all of this stuff.",
        "還有這些東西。",
        (("this", "這些"), ("stuff", "東西")),
        into=ZH,
    )
    view.apply(finished("c2", joined, language=EN, replaces=("c1",)))
    assert len(view.lines) == 1 and view.lines[-1].key == key
    final = engine.laid(view.lines[-1], 600, 1.0)

    originals = [r for r in final.rows if r.row.kind is RowKind.ORIGINAL]
    translations = [r for r in final.rows if r.row.kind is RowKind.TRANSLATION]
    assert len(final.rows) == 2
    assert [r.row.text for r in originals] == ["and all of this stuff."]
    assert [r.row.text for r in translations] == ["還有這些東西。"]
    assert final.rows[0] is originals[0] and final.rows[1] is translations[0]
    assert originals[0].top == pytest.approx(0.0)
    assert originals[0].top < translations[0].top < final.height
    assert (
        originals[0].layout.lineCount() == 1 and translations[0].layout.lineCount() == 1
    )
    assert len(final.breaks) == 2 and final.breaks[-1] == pytest.approx(final.height)
    assert finished_composed.frozen == ()


def test_live_wrap_then_shorter_finish_and_join_keep_single_paired_row(
    qapp: QApplication,
) -> None:
    """A live draft that wrapped onto two rows stays paired on one row when it
    finishes shorter, and a join via Line.replaces resets stale prior layouts."""
    view = CaptionLines(
        (APP,), ZH, keep=20, options=DisplayOptions(word_links=WordLinks.ARROWS)
    )
    view.set_models(True)
    engine = engine_of(FlowOptions(cut=Cut.PAIRED, share=True, split=True), arrows=True)

    # (a) Live ASR wraps onto 2+ pairs, then finishes shorter on the same key.
    long_live = clause(
        "and all of this extra temporary wording that definitely wraps onto line two",
        "還有這些臨時很長的文字一定會換到第二行。",
        into=ZH,
    )
    view.apply(live("c1", long_live, language=EN))
    key = view.lines[-1].key
    wrapped = engine.laid(view.lines[-1], 380, 1.0)
    assert len(wrapped.rows) >= 4
    (live_composed,) = engine._kept[key].composed.values()
    assert live_composed.frozen

    short_done = clause(
        "and all of this stuff.",
        "還有這些東西。",
        (("this", "這些"), ("stuff", "東西")),
        into=ZH,
    )
    view.apply(finished("c1", short_done, language=EN))
    final = engine.laid(view.lines[-1], 380, 1.0)
    assert [r.row.kind for r in final.rows] == [RowKind.ORIGINAL, RowKind.TRANSLATION]
    assert final.rows[0].row.text == "and all of this stuff."
    assert final.rows[1].row.text == "還有這些東西。"

    # (b) Multi-caption join via Line.replaces drops stale live _Kept.previous.
    view.apply(live("j1", long_live, language=EN))
    j1_key = view.lines[-1].key
    engine.laid(view.lines[-1], 380, 1.0)
    view.apply(live("j2", clause("stuff.", "東西。", into=ZH), language=EN))
    j2_key = view.lines[-1].key
    engine.laid(view.lines[-1], 380, 1.0)

    view.apply(finished("j2", short_done, language=EN, replaces=("j1",)))
    joined_line = view.lines[-1]
    assert joined_line.key == j1_key
    assert joined_line.replaces == (j1_key, j2_key)
    joined_laid = engine.laid(joined_line, 380, 1.0)
    assert engine._kept[j1_key].previous == {}
    assert [r.row.kind for r in joined_laid.rows] == [
        RowKind.ORIGINAL,
        RowKind.TRANSLATION,
    ]
    assert joined_laid.rows[0].row.text == "and all of this stuff."
    assert joined_laid.rows[1].row.text == "還有這些東西。"
