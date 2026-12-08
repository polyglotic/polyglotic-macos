"""The one layout in the caption layout engine and a caption window
(polyglotic-hq 340, decision 0132): word links keep their colours and
their arrows in every way of filling the window, and a resize step and a
new caption stay in today's budgets. Captions running on into each other
and their parts lined up went with the Lab in 0.2.0 (2405). Offscreen,
made-up captions."""

from collections.abc import Iterator
from dataclasses import replace
from functools import partial
from itertools import cycle
from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget
from tests.budget_judge import sampled, within
from tests.ui_next.hand_clock import wheel
from tests.ui_next.made_up import EN, finished_updates, live_update
from tests.ui_next.test_caption_window import window_of

from polyglotic_desktop.core.listening.captions import Clause
from polyglotic_desktop.core.listening.display import (
    LIVE_TRAIL,
    DisplayOptions,
    RowKind,
    WordLinks,
)
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ui.recorded_captions import (
    APP,
    BOUGHT,
    CONTROLS,
    FRUIT,
    GAME,
    OKAY,
    WEEKEND,
    finished,
    live,
)
from polyglotic_desktop.ui_next import caption_layout
from polyglotic_desktop.ui_next import caption_window as caption_window_module
from polyglotic_desktop.ui_next.caption_layout import (
    CJK_FAMILIES,
    LINK_MARK,
    CaptionLayout,
    CaptionStyle,
    Ink,
    LaidLine,
)
from polyglotic_desktop.ui_next.caption_marks import CaptionMarks, link_colour
from polyglotic_desktop.ui_next.caption_window import (
    CaptionWindow,
    caption_style,
)
from polyglotic_desktop.ui_next.views.arrivals import Arrival
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Line
from polyglotic_desktop.ui_next.views.flow import FlowOptions
from polyglotic_desktop.ui_next.views.lab import CaptionLab

ROWS = FlowOptions()
PAIRED = FlowOptions(share=True, split=True)
EVERY = (ROWS, PAIRED)

MADE: list[QWidget] = []


@pytest.fixture(autouse=True)
def deleted() -> Iterator[None]:
    """Each window deleted when its test ends (261)."""
    yield
    while MADE:
        made = MADE.pop()
        if shiboken6.isValid(made):
            made.close()
            shiboken6.delete(made)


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
    MADE.append(window)
    window.set_look(replace(window.look, word_links=style))
    now = [10.0]
    window.clock = lambda: now[0]
    window._link_fades.clear()
    window._link_fades_pending.clear()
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
        arrows = caption_layout._arrows
        arrow_curves = caption_layout._arrow_curves

        def record_arrows(*args: Any, **kwargs: Any) -> Any:
            fades = args[8]
            clause = args[7]
            assert isinstance(fades, dict)
            connectors.extend(fades[(clause, linked[3])] for linked in args[3])
            return arrows(*args, **kwargs)

        monkeypatch.setattr(caption_layout, "_arrows", record_arrows)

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
    dirty = window.canvas.link_area(line.key)
    whole = window.canvas.line_area(line.key)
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
    assert not window._link_fades_pending
    assert updated and dirty in updated and whole not in updated
    assert glyphs and all(share == pytest.approx(1.0) for _, _, share in glyphs)
    assert connectors and all(share == pytest.approx(1.0) for share in connectors)
    assert connector_inks
    connector_frames.append(max(connector_inks))
    assert connector_frames[0] == pytest.approx(0.0)
    assert connector_frames[1] == pytest.approx(connector_frames[2] / 2, abs=1 / 255)
    assert frames[0] != frames[1] != frames[2]
    assert not window._tick_timer.isActive()


def test_staggered_link_fades_only_dirty_the_links_still_finishing(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = window_of(qapp, captions=1)
    MADE.append(window)
    window.set_look(replace(window.look, word_links=WordLinks.COLOURS))
    now = [30.0]
    window.clock = lambda: now[0]
    window._link_fades.clear()
    window._link_fades_pending.clear()
    line = window.view.lines[-1]
    window.canvas.repaint()
    window.link_fades(line)
    first, second = sorted(window._link_fades)[:2]
    window._link_fades = {first: 30.0, second: 30.35}
    window._link_fades_pending = {first, second}
    first_area = window.canvas.link_area(line.key, {(first[1], first[2])})
    second_area = window.canvas.link_area(line.key, {(second[1], second[2])})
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
    assert window._link_fades_pending == {second}
    assert updated[-1] == first_area.united(second_area)
    updated.clear()

    now[0] = 31.06
    window._tick()
    assert not window._link_fades_pending
    assert updated == [second_area]
    assert not window._tick_timer.isActive()


def test_link_fade_repaint_and_scroll_do_not_restart(qapp: QApplication) -> None:
    window = window_of(qapp, captions=8)
    MADE.append(window)
    window.set_look(replace(window.look, word_links=WordLinks.ARROWS))
    now = [20.0]
    window.clock = lambda: now[0]
    window._link_fades.clear()
    window._link_fades_pending.clear()
    line = window.view.lines[-1]
    window.link_fades(line)
    started = dict(window._link_fades)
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
    assert all(window._link_fades[key] == since for key, since in started.items())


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
    MADE.append(window)
    window.set_look(replace(window.look, word_links=WordLinks.COLOURS))
    window._link_fades.clear()
    window._link_fades_pending.clear()
    line = window.view.lines[-1]
    finished_fade = window.link_fades(line)
    assert finished_fade and all(
        share == pytest.approx(1.0) for share in finished_fade.values()
    )
    assert not window._link_fades_pending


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
        card = engine.laid_card(line, width, 1.0)
        fresh = engine.laid(line, width, 1.0)
        assert card.height == fresh.height
        for links in (WordLinks.ARROWS, WordLinks.OFF, WordLinks.ARROWS):
            marks.set_look(links)
            for clip, alpha in ((0, 1.0), (0, 1.0), (45, 0.6), (0, 1.0)):
                assert draw(card, clip, alpha) == draw(fresh, clip, alpha)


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
    laid = engine_of(PAIRED).laid_card(line, 260, 1.0)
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

    def curves(*args: object, **kwargs: object) -> None:
        work["curves"] += 1

    monkeypatch.setattr(caption_layout, "_underlines", underlines)
    monkeypatch.setattr(caption_layout, "_arrows", curves)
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
    """Arrows were turned off whenever captions filled the width: the pour
    had no facing rows to join (309)."""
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
                # a live caption's trail is added after its words are
                # placed, so it may hang past the width - by itself at most
                # (by 189 + 69.5 - 240 = 18.5 px in Linux's fonts, 357)
                hang = 0.0
                if row.row.text.endswith(LIVE_TRAIL):
                    hang = QFontMetricsF(layout.font()).horizontalAdvance(LIVE_TRAIL)
                for n in range(layout.lineCount()):
                    box = layout.lineAt(n).naturalTextRect()
                    assert box.right() <= width + hang + 1.0


# -- in a caption window, within today's budgets -----------------------------------------


LABS = {
    "rows": CaptionLab(),
}


def a_chinese_face() -> None:
    """Skips a test of a caption window's lines on a machine where the
    faces the captions name for Chinese have no Chinese (Linux CI, 357).
    There it comes from a fallback whose lines are taller than the face
    the layout measured, so the window's lines overlap and no top edge
    clears them. Windows always has a Chinese face."""
    font = QFont()
    font.setFamilies(list(CJK_FAMILIES["zh"]))
    if not QFontMetricsF(font).inFont("我"):
        pytest.skip("no Chinese in the faces the captions name (Linux CI's fonts)")


def flow_window(
    qapp: QApplication, lab: CaptionLab, captions: int = 30, **choices: object
) -> CaptionWindow:
    """`choices`: the window's own (`WindowChoices`), as `window_of`'s."""
    look = CaptionLook(lab=lab, arrival=Arrival.STEP, word_links=WordLinks.COLOURS)
    window = window_of(qapp, captions=captions, look=look, **choices)
    MADE.append(window)
    window.canvas.repaint()
    return window


@pytest.mark.parametrize("lab", list(LABS))
def test_word_links_are_drawn_in_every_option(qapp: QApplication, lab: str) -> None:
    """Colours in each - no option turns them off - and Arrows too."""
    window = flow_window(qapp, LABS[lab], captions=8)
    marks = window.marks
    linked = sum(
        1
        for line, _, _ in window.canvas.placed
        for n in range(len(line.rows))
        for mark in marks(line, n)
        if mark[2].hasProperty(LINK_MARK)
    )
    assert linked > 0
    assert caption_style(CaptionLook(lab=LABS[lab], word_links=WordLinks.ARROWS)).arrows


@pytest.mark.parametrize("lab", list(LABS))
@pytest.mark.timing
def test_a_resize_step_is_within_a_frame(qapp: QApplication, lab: str) -> None:
    window = flow_window(qapp, LABS[lab], captions=150)
    width, height = window.width(), window.height()

    def step(n: int) -> None:
        window.resize(width - 150 + n * 9, height + n)
        window.canvas.repaint()

    within(budgets.FRAME, lambda: sampled(qapp, [partial(step, n) for n in range(30)]))


@pytest.mark.parametrize("lab", list(LABS))
@pytest.mark.timing
def test_a_live_update_is_within_a_new_captions_budget(
    qapp: QApplication, lab: str
) -> None:
    window = flow_window(qapp, LABS[lab], captions=150)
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
    # as many as the tries take: 24 a try, and a busy PC's third ran out (437)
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
    """A top-clipped caption starts with a whole row and its decorations."""
    a_chinese_face()
    look = CaptionLook(lab=LABS["rows"], arrival=Arrival.STEP, word_links=links)
    window = window_of(qapp, captions=20, look=look)
    MADE.append(window)
    canvas = window.canvas
    cut = 0
    for height in range(150, 330, 7):
        window.resize(900, height)
        canvas.grab()
        top = canvas.clear_top
        for _, laid, rect in canvas.placed:
            cut += rect.top() < top - 0.01
            for row in laid.rows:
                for n in range(row.layout.lineCount()):
                    shaped = row.layout.lineAt(n)
                    at = rect.top() + row.top + shaped.y()
                    if at + shaped.height() > top + 0.01:
                        assert at >= top - 0.01, (height, at, top)
    assert cut


def test_scroll_keeps_visible_rows_of_a_partly_clipped_older_caption(
    qapp: QApplication,
) -> None:
    """A short real scroll does not discard the rest of a clipped caption."""
    window = window_of(qapp, captions=20, look=CaptionLook(lab=LABS["rows"]))
    MADE.append(window)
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


def test_a_translation_never_shows_without_the_line_it_translates(
    qapp: QApplication,
) -> None:
    """Instant starts at an original/translation pair, never its lower half."""
    window = flow_window(qapp, LABS["rows"], captions=20)
    halved: list[tuple[int, int, int]] = []
    for height in range(150, 330, 7):
        window.resize(900, height)
        window.canvas.grab()
        top = window.canvas.clear_top
        for _, laid, rect in window.canvas.placed:
            visible = [
                row
                for row in laid.rows
                if rect.top() + row.top + row.layout.boundingRect().bottom()
                > top + 0.01
            ]
            originals = {
                row.row.clause for row in visible if row.row.kind is RowKind.ORIGINAL
            }
            halved.extend(
                (height, row.row.clause, len(originals))
                for row in visible
                if row.row.kind is RowKind.TRANSLATION
                and row.row.clause not in originals
            )
    assert not halved


def test_the_new_layout_starts_below_the_notice_line(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """350's room above the captions and 340's layout together: captions
    start below the notice line, at a whole pair, and no cut line's link
    bars are left under it (the spoken-language question that first took
    this room was retired, 1663 U4)."""
    a_chinese_face()
    window = flow_window(qapp, LABS["rows"], captions=20)
    window.resize(900, 300)
    monkeypatch.setattr(window, "notice_foot", lambda: 61.0)
    window.canvas.grab()
    top = window.canvas.clear_top
    assert top >= 61.0
    under = window.canvas._under()
    drawn = 0
    for _, laid, rect in window.canvas.placed:
        for row in laid.rows:
            for n in range(row.layout.lineCount()):
                line = row.layout.lineAt(n)
                at = rect.top() + row.top + line.y()
                if at < top - 0.01:
                    assert at + line.height() + under <= top + 0.01
                else:
                    drawn += 1
    assert drawn
