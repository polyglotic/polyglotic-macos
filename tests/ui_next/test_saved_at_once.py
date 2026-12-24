"""Saving a word marks its occurrences in live, provisional and finished captions.

The production Caption and Transcript surfaces are exercised together. Live,
provisional and finished caption rows carry the saved cue, while transcript
rows retain their ordinary ink.

The windows are left to paint themselves as on screen. Nothing is laid out
again. Offscreen, made-up captions, the sample dictionary."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from itertools import cycle

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QImage, QMouseEvent, QTextCharFormat
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import chinese_tools
from tests.ui.test_caption_marks import EN, colours, dashed, dotted, saved_in
from tests.ui_next.colour_palettes import BY_KEY
from tests.ui_next.made_up import SEPARATE
from tools.recorded_captions import APP, MIC, clause, finished, live

from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.listening.display import DisplayOptions, WordLinks
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.render.caption_layout import CaptionLayout, cursor_x
from polyglotic_desktop.ui_next.render.caption_marks import CaptionMarks
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.arrivals import Arrival
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, WindowChoices
from polyglotic_desktop.ui_next.views.captions import CaptionLines
from polyglotic_desktop.ui_next.views.placement import Rect

AREA = Rect(0, 0, 1920, 1040)
WORD = "电脑"
LINES = (
    ("我的电脑又卡了，", "My computer froze again,"),
    ("这个游戏的画面很漂亮。", "This game's graphics are beautiful."),
    ("电脑坏了怎么办？", "What if the computer breaks?"),
)


@dataclass
class Painted:
    """What each paint drew since `clear`: per surface and line, the
    colours the word was drawn in (saved words' only)."""

    seen: dict[tuple[int, int], frozenset[str]] = field(default_factory=dict)

    def clear(self) -> None:
        self.seen.clear()


@pytest.fixture
def painted(monkeypatch: pytest.MonkeyPatch) -> Painted:
    found = Painted()
    paint = CaptionLayout.paint

    def recorded(self, painter, line, laid, at, ink, marks=None, **kwargs):
        colours: set[str] = set()
        for index, row in enumerate(line.rows):
            for start, end, format_ in marks(line, index) if marks else ():
                assert isinstance(format_, QTextCharFormat)
                if WORD in row.text[start:end] and (
                    format_.foreground().style() is not Qt.BrushStyle.NoBrush
                ):
                    colours.add(format_.foreground().color().name())
        found.seen[(id(self), line.key)] = frozenset(colours)
        return paint(self, painter, line, laid, at, ink, marks, **kwargs)

    monkeypatch.setattr(CaptionLayout, "paint", recorded)
    return found


@dataclass
class Shown:
    tools: LearningTools
    windows: CaptionWindows
    transcripts: Transcripts

    @property
    def window(self) -> CaptionWindow:
        return self.windows.windows["app"]

    @property
    def other(self) -> CaptionWindow:
        return self.windows.windows["other"]


def showing(qapp: QApplication, look: CaptionLook, last: str = "") -> Shown:
    """Two caption windows (an app's, and the mic's in a second), the
    app's transcript, three finished captions each - two with the word -
    and with `last` "live", a live update holding it too."""
    tools = chinese_tools()
    windows = CaptionWindows(None, MIC, lambda: [AREA], learner=tools)
    windows.stored.joined = SEPARATE  # on their own: windows start joined
    tools.changed.connect(windows.learning_changed)
    transcripts = Transcripts(windows, None, learner=tools, areas=lambda: [AREA])
    tools.changed.connect(transcripts.learning_changed)
    windows.set_look(look)
    windows.set_captioned([("app", APP), ("other", MIC)])
    for n, (said, meant) in enumerate(LINES):
        for source, key in ((APP, "c"), (MIC, "m")):
            update = finished(f"{key}{n}", clause(said, meant), source=source)
            windows.apply(update)
            transcripts.apply(update)
    if last == "live":
        windows.apply(live("c9", clause("我的电脑又", "My computer")))
    windows.windows["app"].setGeometry(100, 150, 900, 420)
    windows.windows["other"].setGeometry(1000, 150, 800, 420)
    for each in windows.windows.values():
        each.show()
    transcripts.show("app")
    transcripts.shown["app"].resize(900, 500)
    qapp.processEvents()
    for each in windows.windows.values():
        each.canvas.repaint()
    transcripts.shown["app"].list.repaint()
    return Shown(tools, windows, transcripts)


@pytest.fixture
def shown(qapp: QApplication, request: pytest.FixtureRequest) -> Iterator[Shown]:
    look, last = (
        request.param
        if hasattr(request, "param")
        else (CaptionLook(arrival=Arrival.STEP), "")
    )
    found = showing(qapp, look, last)
    yield found
    found.transcripts.close()
    found.windows.close()


def holding(window: CaptionWindow) -> set[int]:
    return {
        line.key
        for line, _, _ in window.canvas.placed
        if any(WORD in row.text for row in line.rows)
    }


def pin(shown: Shown, qapp: QApplication) -> None:
    """A click on the word in the newest line holding it: the card pinned."""
    window = shown.window
    for _, laid, rect in reversed(window.canvas.placed):
        for row in laid.rows:
            at = row.row.text.find(WORD)
            if at < 0 or rect.top() + row.top < window.canvas.clear_top:
                continue
            text_line = row.layout.lineForTextPosition(at)
            pos = QPointF(
                rect.x() + cursor_x(text_line, at) + 3,
                rect.y() + row.top + text_line.y() + text_line.height() / 2,
            )
            for kind, held in (
                (QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton),
                (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton),
            ):
                event = QMouseEvent(
                    kind, pos, window.mapToGlobal(pos), Qt.MouseButton.LeftButton,
                    held, Qt.KeyboardModifier.NoModifier,
                )  # fmt: skip
                if kind is QEvent.Type.MouseButtonPress:
                    window.mousePressEvent(event)
                else:
                    window.mouseReleaseEvent(event)
            qapp.processEvents()
            assert shown.windows.card is not None and shown.windows.card.pinned
            return
    raise LookupError(WORD)


def drawn_at_once(
    shown: Shown,
    painted: Painted,
    qapp: QApplication,
    action: Callable[[], object],
    saved: bool,
) -> None:
    """Check the colour on each completed caption that holds the word."""
    laid = [w.canvas.engine.laid_out for w in shown.windows.windows.values()]
    painted.clear()
    action()
    for _ in range(3):
        qapp.processEvents()
    for window in (shown.window, shown.other):
        visible_words = holding(window)
        assert visible_words
        for line in window.view.lines:
            if line.key in visible_words:
                expected = {"#6fc3ff"} if saved else set()
                assert painted.seen[(id(window.canvas.engine), line.key)] == expected
            for row, text in enumerate(line.rows):
                at = text.text.find(WORD)
                if at >= 0:
                    found_colours = [
                        (start, stop, fmt.foreground().color().name())
                        for start, stop, fmt in window.marks(line, row)
                        if fmt.hasProperty(QTextCharFormat.Property.ForegroundBrush)
                    ]
                    if saved:
                        assert (at, at + len(WORD), "#6fc3ff") in found_colours
                    else:
                        assert not found_colours
    transcript = shown.transcripts.shown["app"].list
    for line in transcript.lines:
        for row, text in enumerate(line.rows):
            if WORD in text.text:
                assert transcript.marks(line, row) == []
    assert [w.canvas.engine.laid_out for w in shown.windows.windows.values()] == laid


def click_card_action(card: LookupCard, action: str) -> None:
    (rect,) = (rect for rect, hit in card.card_layout.hits if hit == action)
    QTest.mouseClick(card, Qt.MouseButton.LeftButton, pos=rect.center().toPoint())


PREVIEW = (CaptionLook(preview=True, arrival=Arrival.STEP), "live")
"""The provisional line: Quick preview's, and Steady's at the longest wait
for text."""
CASES = [
    (CaptionLook(arrival=Arrival.STEP), ""),
    (CaptionLook(arrival=Arrival.STEP), "live"),
    PREVIEW,
]
IDS = ["finished", "a live line", "a provisional line"]


@pytest.mark.parametrize("shown", CASES, ids=IDS, indirect=True)
def test_saving_from_the_card_colours_every_showing_line_at_once(
    shown: Shown, painted: Painted, qapp: QApplication
) -> None:
    pin(shown, qapp)
    card = shown.windows.card
    assert card is not None
    drawn_at_once(shown, painted, qapp, lambda: click_card_action(card, "save"), True)
    drawn_at_once(
        shown, painted, qapp, lambda: click_card_action(card, "remove"), False
    )


@pytest.mark.parametrize("shown", CASES, ids=IDS, indirect=True)
def test_saving_or_unsaving_elsewhere_colours_every_showing_line_at_once(
    shown: Shown, painted: Painted, qapp: QApplication
) -> None:
    """From Words, another device's sync: any Learning change but the
    card's own repaints what shows."""
    entry = shown.tools.lookup(WORD)[0]
    vocabulary = shown.tools.vocabulary
    drawn_at_once(
        shown,
        painted,
        qapp,
        lambda: vocabulary.save(
            entry.entry_id,
            entry.headword,
            entry.traditional,
            entry.reading,
            "",
            LookupContext(""),
        ),
        True,
    )
    drawn_at_once(
        shown, painted, qapp, lambda: vocabulary.unsave(entry.entry_id), False
    )


def test_joined_columns_take_the_colour_at_once(
    qapp: QApplication, painted: Painted
) -> None:
    shown = showing(qapp, CaptionLook(preview=True, arrival=Arrival.STEP), "live")
    try:
        shown.windows.join()
        joined = shown.windows.joined_window
        assert joined is not None
        joined.setGeometry(100, 150, 760, 420)
        joined.show()
        qapp.processEvents()
        transcript = shown.transcripts.shown["app"]
        # Joining initially takes both columns' full widths. Request Attach
        # once the joined window leaves room for the companion.
        if transcript.parentWidget() is None:
            transcript.attach.click()
            qapp.processEvents()
        assert transcript.parentWidget() is joined
        for each in shown.windows.windows.values():
            each.canvas.repaint()
        pin(shown, qapp)
        assert transcript.isVisible() and transcript.list.isVisible()
        card = shown.windows.card
        assert card is not None
        drawn_at_once(
            shown,
            painted,
            qapp,
            lambda: click_card_action(card, "save"),
            True,
        )
    finally:
        shown.transcripts.close()
        shown.windows.close()


@pytest.mark.timing
def test_a_provisional_line_changing_with_saved_words_within_its_budget(
    qapp: QApplication,
) -> None:
    """Provisional changes keep their ordinary ink and stay within NEW_CAPTION.
    The default window includes 30 finished captions and two saved words.
    """
    from tests.budget_judge import sampled, within
    from tests.ui_next.made_up import finished_updates

    from polyglotic_desktop.perf import budgets

    tools = chinese_tools()
    for word in ("电脑", "游戏"):  # the sample dictionary's
        entry = tools.lookup(word)[0]
        tools.vocabulary.save(
            entry.entry_id, entry.headword, entry.traditional, entry.reading, "",
            LookupContext(""),
        )  # fmt: skip
    windows = CaptionWindows(None, MIC, lambda: [AREA], learner=tools)
    windows.set_look(CaptionLook(preview=True, arrival=Arrival.STEP))
    windows.set_captioned([("app", APP)])
    window = windows.windows["app"]
    window.setGeometry(100, 100, 960, 300)
    for update in finished_updates(30):
        windows.apply(update)
    window.show()
    qapp.processEvents()
    window.canvas.repaint()
    assert len(window.view.lines) >= 30
    texts = cycle(f"我的电脑又卡了，我们周末一起玩游戏吧{'。' * n}" for n in range(5))

    def changes() -> None:
        windows.apply(live("p1", clause(next(texts), "My computer froze again")))
        window.canvas.repaint()

    try:
        within(budgets.NEW_CAPTION, lambda: sampled(qapp, [changes] * 10))
        provisional = window.view.lines[-1]
        assert provisional.provisional
        assert [(s, e) for s, e, _, _ in colours(window.marks(provisional, 0))] == [
            (2, 4),
            (15, 17),
        ]
    finally:
        windows.close()


def test_the_provisional_line_budget_has_text_for_every_judge_try(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A busy runner can make the judge take every try without exhausting
    the changing provisional line's distinct consecutive texts."""
    from tests import budget_judge

    from tools import busy_pc

    monkeypatch.setattr(budget_judge, "fits", lambda budget, sample: False)
    monkeypatch.setattr(busy_pc, "saturated", lambda share, level=0.0: True)
    monkeypatch.setattr(budget_judge, "beside_main", lambda *_: "")
    monkeypatch.setattr(budget_judge, "JUDGED", [])
    with pytest.raises(AssertionError, match=f"in all {busy_pc.MOST_TRIES} tries"):
        test_a_provisional_line_changing_with_saved_words_within_its_budget(qapp)


def test_the_provisional_line_shows_saved_words_and_nothing_else(
    qapp: QApplication,
) -> None:
    """A changing line marks saved words and nothing else."""
    tools = chinese_tools()
    computer = tools.lookup("电脑")[0]
    tools.vocabulary.save(
        computer.entry_id, computer.headword, computer.traditional,
        computer.reading, "", LookupContext(""),
    )  # fmt: skip
    tools.vocabulary.set_status(tools.lookup("游戏")[0].entry_id, WordStatus.LEARNING)
    view = CaptionLines((APP,), EN, keep=10, options=DisplayOptions(preview=True))
    view.apply(live("a", clause("我的电脑又卡了，打游戏", "My computer froze")))
    line = view.lines[0]
    assert line.provisional
    marks = CaptionMarks(tools)
    found = marks(line, 0)
    assert tools.vocabulary.saved_word(computer.entry_id) is not None
    assert [(s, e, colour) for s, e, colour, _ in colours(found)] == [(2, 4, "#6fc3ff")]
    assert dashed(found) == [] and dotted(found) == []


def _box_diff_pixels(
    a: QImage, b: QImage, x0: int, y0: int, x1: int, y1: int, threshold: int = 12
) -> int:
    """Count pixels in `[x0, x1) x [y0, y1)` differing by > `threshold` in RGB."""
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(a.width(), b.width(), x1), min(a.height(), b.height(), y1)
    diff = 0
    for y in range(y0, y1):
        for x in range(x0, x1):
            ca, cb = a.pixelColor(x, y), b.pixelColor(x, y)
            if (
                max(
                    abs(ca.red() - cb.red()),
                    abs(ca.green() - cb.green()),
                    abs(ca.blue() - cb.blue()),
                )
                > threshold
            ):
                diff += 1
    return diff


@pytest.mark.parametrize("theme_key", ["classic", "paper"])
def test_saved_mark_survives_colour_links_in_both_themes_and_at_half_scale(
    qapp: QApplication, theme_key: str
) -> None:
    """With colour links on, a linked saved word keeps a visible saved cue in both
    themes and at 0.5x ad scale without disturbing neighbouring linked words, and a
    live caption paints the saved mark before it finishes."""
    preset = BY_KEY[theme_key]
    look = CaptionLook(
        background=preset.background,
        original=preset.original,
        translation=preset.translation,
        opacity=preset.opacity,
        word_links=WordLinks.COLOURS,
        said_in_link_colours=True,
        translation_in_link_colours=True,
        arrival=Arrival.STEP,
        show_source=False,
        show_language=False,
    )

    def render(
        save_word: bool,
    ) -> tuple[QImage, QImage, dict[str, tuple[int, int, int, int]]]:
        tools = chinese_tools()
        if save_word:
            saved_in(tools, "电脑")
        window = CaptionWindow(
            "saved-links",
            APP,
            WindowChoices(),
            SourceLabel("Discord", "#4dd0e1"),
            look,
            areas=lambda: [AREA],
            learner=tools,
        )
        try:
            now = 1_000.0
            window.clock = lambda: now
            window.always_shown = True
            window.setGeometry(100, 100, 720, 260)
            window.view.apply(
                finished(
                    "linked-saved",
                    clause(
                        "我的电脑又卡了，",
                        "My computer froze again,",
                        (("电脑", "computer"), ("卡", "froze")),
                    ),
                )
            )
            window.view.apply(
                live("live-saved", clause("电脑又卡了", "Computer froze"))
            )
            window.apply_changed(new_caption=True)
            window.show()
            qapp.processEvents()
            window.canvas.repaint()
            now += 2.0  # settle link fade-in
            window.canvas.repaint()

            full = window.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
            half = full.scaled(
                full.width() // 2,
                full.height() // 2,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ).convertToFormat(QImage.Format.Format_ARGB32)
            finished_entry = next(
                entry for entry in window.canvas.placed if not entry[0].live
            )
            live_entry = next(entry for entry in window.canvas.placed if entry[0].live)

            def word_box(entry, token: str) -> tuple[int, int, int, int]:
                _, laid, rect = entry
                row = laid.rows[0]
                start = row.row.text.index(token)
                boxes = row.rectangles(start, start + len(token))
                assert boxes
                b = boxes[0].translated(
                    window.canvas.x() + rect.x(), window.canvas.y() + rect.y() + row.top
                )
                return (
                    int(b.left()) - 3,
                    int(b.top()) - 2,
                    int(b.right()) + 4,
                    int(b.bottom()) + 2,
                )

            boxes = {
                "linked_saved": word_box(finished_entry, "电脑"),
                "linked_unsaved": word_box(finished_entry, "卡"),
                "live_saved": word_box(live_entry, "电脑"),
                "live_unsaved": word_box(live_entry, "卡"),
            }
            return full, half, boxes
        finally:
            window.close()

    unsaved_full, unsaved_half, _ = render(False)
    saved_full, saved_half, boxes = render(True)

    # 1.0x: saved pill visibly changes the linked saved word and live saved word,
    # while leaving unsaved words untouched.
    assert _box_diff_pixels(saved_full, unsaved_full, *boxes["linked_saved"]) >= 120
    assert _box_diff_pixels(saved_full, unsaved_full, *boxes["live_saved"]) >= 120
    assert _box_diff_pixels(saved_full, unsaved_full, *boxes["linked_unsaved"]) == 0
    assert _box_diff_pixels(saved_full, unsaved_full, *boxes["live_unsaved"]) == 0

    # 0.5x phone-ad scale: saved cue stays clearly visible on both finished linked
    # and live words in both dark and light themes.
    half_linked = tuple(v // 2 for v in boxes["linked_saved"])
    half_live = tuple(v // 2 for v in boxes["live_saved"])
    assert _box_diff_pixels(saved_half, unsaved_half, *half_linked) >= 30
    assert _box_diff_pixels(saved_half, unsaved_half, *half_live) >= 30
