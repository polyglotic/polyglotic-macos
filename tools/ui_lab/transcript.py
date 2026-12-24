"""W2, the live transcript surface states, held to their budgets: 1,000 lines,
searching (with matches, and none), empty, scrolled back, my speech with an
ordinary corrected line, paused, at minimum size, and a word looked up (the
card the caption windows share, on the sample dictionary, inside SidePanel).
"""

import gc
import itertools
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial

from PySide6.QtCore import QElapsedTimer, QPoint
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QRegion
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    WordLink,
)
from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.caption_window import CaptionWindow, Marked
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.render.live_pill import LivePill
from polyglotic_desktop.ui_next.session_parts.shell import TranscriptShell
from polyglotic_desktop.ui_next.surfaces.transcript_controls import make_search_edit
from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import (
    CaptionLook,
    Notice,
    stepped,
)
from polyglotic_desktop.ui_next.views.transcript import Transcript
from tools.recorded_captions import APP, MIC
from tools.ui_lab.caption_window import LABELS, _areas
from tools.ui_lab.caption_window import window as caption_window
from tools.ui_lab.lab import Lab, State
from tools.ui_lab.lookup import sample_tools
from tools.ui_lab.new_parts import CAPTIONS, finished
from tools.ui_lab.panels import margin_dark

EN = Language("en")
SIZE = (900, 600)


class _LabTranscript(TranscriptShell):
    """Minimal shell hosting CaptionLineCanvas for live transcript lab states."""

    def __init__(
        self,
        lines: Transcript,
        *,
        theme: style.Theme,
        learner: LearningTools | None = None,
        you: SourceLabel | None = None,
    ) -> None:
        super().__init__(LABELS[APP].name, theme)
        self.transcript = lines
        self.list = CaptionLineCanvas(lines, learner=learner, parent=self)
        self.list.zone = UTC
        if you is not None:
            self.list.you = you
        self.list.motion_reduced = lambda: True
        self.search: QLineEdit = make_search_edit(
            self,
            "Search",
            clear_label=QApplication.translate("Words", "Clear search"),
        )
        self.search.textChanged.connect(self._apply_search)
        self.notice = QLabel(self)
        self.notice.setObjectName("transcript_window.notice")
        self.notice.hide()
        self.pill = LivePill(self.list)
        self.pill.clicked.connect(self.go_live)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(self.search)
        header.addWidget(self.notice)
        header.addStretch(1)
        root.addLayout(header)
        root.addWidget(self.list, 1)
        self.list.scrolled.connect(self._sync_pill)
        self._sync_pill()

    def _apply_search(self, query: str) -> None:
        self.transcript.search(query)
        self.refresh()

    def refresh(self) -> None:
        self.list.changed()
        self._sync_pill()

    def _sync_pill(self) -> None:
        self.pill.setVisible(not self.transcript.scroll.following)
        self.pill.raise_()

    def go_live(self) -> None:
        self.transcript.scroll.follow()
        self.refresh()

    def set_live_keys(self, keys: str) -> None:
        self.pill.set_key(keys)
        self.pill.show()

    def set_text_size(self, size: float) -> None:
        self.transcript.set_text_size(size)
        self.list._paint.drawn_revision = -1
        self.list.update()

    def step_text(self, steps: int) -> None:
        self.set_text_size(stepped(self.transcript.text_size, steps))

    def follow_look(self, look: CaptionLook) -> None:
        self.list.set_look(look)

    def set_notice(self, notice: Notice | None) -> None:
        self.notice.setText(notice.value if notice is not None else "")
        self.notice.setVisible(notice is not None)


def made_up_clock() -> Callable[[], datetime]:
    """Made-up times, the same every run (the goldens compare pixels): from
    09:30 on the day the lab was written, 4 s apart."""
    ticks = itertools.count()
    start = datetime(2026, 11, 7, 9, 30, tzinfo=UTC)
    return lambda: start + timedelta(seconds=4 * next(ticks))


def transcript(captions: int = CAPTIONS, show_mic: bool = False) -> Transcript:
    found = Transcript(APP, EN, mic=MIC, show_mic=show_mic, clock=made_up_clock())
    for n, update in enumerate(finished(captions)):
        if show_mic and n % 4 == 3:
            update = replace(update, source_id=MIC)
        found.apply(update)
    return found


def window(
    lab: Lab,
    captions: int = CAPTIONS,
    size: tuple[int, int] = SIZE,
    show_mic: bool = False,
    lines: Transcript | None = None,
    learner: LearningTools | None = None,
) -> _LabTranscript:
    """A live transcript canvas host over `lines` (made here if not given)."""
    theme = margin_dark()
    style.use(theme)
    shown = _LabTranscript(
        lines or transcript(captions, show_mic),
        theme=theme,
        learner=learner,
        you=LABELS[MIC],
    )
    shown.resize(*size)
    shown.show()
    lab.pump()
    return shown


def resize_steps(lab: Lab, shown: _LabTranscript) -> None:
    width, height = shown.width(), shown.height()

    def step(n: int) -> None:
        shown.resize(width - 150 + n * 9, height + n)
        shown.repaint()

    for n in range(30):
        lab.time("resize_step", partial(step, n), budget=budgets.FRAME)
    shown.resize(width, height)


def scroll_steps(lab: Lab, shown: _LabTranscript) -> None:
    def step(dy: float) -> None:
        shown.list.scroll_by(dy)
        shown.list.repaint()

    for n in range(20):
        lab.time(
            "scroll_step", partial(step, 60 if n < 15 else -60), budget=budgets.FRAME
        )


def text_steps(lab: Lab, shown: _LabTranscript) -> None:
    def step(steps: int) -> None:
        shown.step_text(steps)
        shown.list.repaint()

    for steps in (3, -2, 4, -5, 2, -2):
        lab.time("text_size", partial(step, steps), budget=budgets.DISPLAY_CHANGE)


def new_captions(
    lab: Lab, shown: _LabTranscript, beside: CaptionWindow | None = None
) -> None:
    """A new caption to the transcript and to its caption window if open."""
    arriving = iter(finished(10, start=CAPTIONS))

    def arrive() -> None:
        update = next(arriving)
        if beside is not None:
            beside.receive(update)
            beside.canvas.repaint()
        if shown.transcript.apply(update):
            shown.refresh()
        shown.list.repaint()

    budget = budgets.NEW_CAPTION_WITH_TRANSCRIPT if beside else budgets.NEW_CAPTION
    lab.time("new_caption", arrive, repeat=10, budget=budget)


def searches(lab: Lab, shown: _LabTranscript, queries: tuple[str, ...]) -> None:
    def search(query: str) -> None:
        shown.search.setText(query)
        shown.list.repaint()

    for query in queries:
        lab.time("search", partial(search, query), budget=budgets.CLICK)


# -- the states --------------------------------------------------------------------------


def lines_1000(lab: Lab) -> QWidget:
    beside = caption_window(lab)
    lab.closing.append(beside.close)

    collected = [transcript(), transcript()]  # collected before it opens

    def open_window() -> _LabTranscript:
        return window(lab, lines=collected.pop())

    gc.collect()
    lab.time("open_first", open_window)
    lab.time("open", open_window, budget=budgets.CLICK)
    shown = window(lab)
    resize_steps(lab, shown)
    scroll_steps(lab, shown)
    shown.go_live()
    text_steps(lab, shown)
    shown.set_text_size(1.0)
    new_captions(lab, shown, beside)
    searches(lab, shown, ("f", "fr", "fru", "fruit", "", "水果", ""))
    settled(lab)
    return shown


def settled(lab: Lab) -> None:
    """Let Qt finish fading the search field's clear button before capture."""
    clock = QElapsedTimer()
    clock.start()
    while clock.elapsed() < 400:
        lab.pump()


def searching(lab: Lab) -> QWidget:
    shown = window(lab)
    searches(lab, shown, ("c", "co", "com", "comp", "computer"))
    scroll_steps(lab, shown)
    shown.go_live()
    settled(lab)
    return shown


def no_matches(lab: Lab) -> QWidget:
    shown = window(lab)
    searches(lab, shown, ("x", "xy", "xyz"))
    settled(lab)
    return shown


def empty(lab: Lab) -> QWidget:
    return window(lab, captions=0)


def saved_nav_bar(lab: Lab) -> QWidget:
    shown = window(lab, 60, learner=sample_tools())
    lines = shown.transcript.lines[7:43:3]
    for line in lines:
        shown.list.save_line(line)
    shown.list.show_saved(True)
    lab.pump()
    return shown


def line_hovered(lab: Lab) -> QWidget:
    shown = window(lab, 30, learner=sample_tools())
    line, rect = shown.list.placed[-2]
    shown.list.save_line(line)
    QTest.mouseMove(shown.list, QPoint(20, round(rect.center().y())))
    lab.pump()
    return shown


def scrolled_back(lab: Lab) -> QWidget:
    beside = caption_window(lab)
    lab.closing.append(beside.close)
    shown = window(lab)
    shown.set_live_keys("Space")
    shown.list.scroll_by(2_000)
    shown.refresh()
    new_captions(lab, shown, beside)
    scroll_steps(lab, shown)
    return shown


def respoken(lab: Lab) -> QWidget:
    """Lines the learner said again for the app: theirs,
    marked re-spoken in the heading."""
    found = Transcript(APP, EN, mic=MIC, clock=made_up_clock())
    updates = finished(CAPTIONS, APP)
    for n, update in enumerate(updates):
        found.apply(replace(update, respoken=n % 3 == 1))
    return window(lab, lines=found)


def my_speech(lab: Lab) -> QWidget:
    shown = window(lab, show_mic=True)
    newest = shown.transcript.all_lines[-2]
    first = finished(1, start=7)[0]
    shown.transcript.apply(
        replace(first, caption_id=newest.caption_id, source_id=newest.source)
    )
    shown.refresh()
    shown.list.repaint()
    lab.pump()
    return shown


def paused(lab: Lab) -> QWidget:
    shown = window(lab)
    shown.set_notice(Notice.PAUSED)
    lab.pump()
    return shown


def minimum(lab: Lab) -> QWidget:
    shown = window(lab, size=(520, 320))
    resize_steps(lab, shown)
    shown.resize(520, 320)
    lab.pump()
    return shown


def _word(canvas: CaptionLineCanvas, text: str) -> Marked:
    """`text` in the newest lines drawn."""
    for line, laid, _ in reversed(canvas.drawn):
        for row in laid.rows:
            at = row.row.text.find(text)
            if at >= 0:
                return Marked(line.key, row.index, at, at + len(text))
    raise LookupError(text)


def lookup(lab: Lab) -> QWidget:
    """A word in the live side-panel transcript looked up: hovered, then pinned."""
    tools = sample_tools()
    windows = CaptionWindows(None, MIC, _areas, learner=tools)
    windows.set_labels(LABELS, "You")
    found = Transcripts(
        windows, None, learner=tools, areas=_areas, clock=made_up_clock()
    )
    windows.set_captioned([("lab", APP)])
    windows.windows["lab"].setGeometry(200, 200, 420, SIZE[1])
    windows.windows["lab"].show()
    for update in finished(60):
        found.apply(update)
    found.show("lab")
    panel = found.side_panels.shown[windows.windows["lab"]]
    panel.select_tab("transcript")
    panel.canvas.zone = UTC
    lab.pump()
    panel.canvas.repaint()
    card = windows.card
    assert card is not None
    words = iter(["电脑", "游戏", "这个"] * 8)

    def hovered() -> None:
        word = _word(panel.canvas, next(words))
        panel.canvas._input.hover(word)
        card._show_pending()

    def pinned() -> None:
        request = panel.canvas.word_at(_word(panel.canvas, next(words)))
        assert request is not None
        card.pin(request)

    for _ in range(9):
        card.close_card()
        lab.time("lookup_hover", hovered, budget=budgets.LOOKUP_HOVER)
    for _ in range(9):
        card.close_card()
        lab.time("lookup_pinned", pinned, budget=budgets.LOOKUP_PINNED)
    lab.closing.append(found.close)
    lab.closing.append(windows.close)
    return _Together([panel, card])


class _Together(QWidget):
    """The transcript panel and the card over it, as on the screen."""

    def __init__(self, shown: list[QWidget]) -> None:
        super().__init__()
        self.shown = shown
        left = min(w.x() for w in shown)
        top = min(w.y() for w in shown)
        right = max(w.x() + w.width() for w in shown)
        bottom = max(w.y() + w.height() for w in shown)
        self.origin = QPoint(left, top)
        self.resize(right - left, bottom - top)

    def places(self) -> list[tuple[QWidget, QPoint, float]]:
        """Each window showing and where it's drawn (`checks.place_in`)."""
        return [
            (each, each.pos() - self.origin, 1.0)
            for each in self.shown
            if each.isVisible()
        ]

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#000000"))
        for each, at, _scale in self.places():
            each.render(painter, at, QRegion(), QWidget.RenderFlag.DrawChildren)
        painter.end()


def word_links(lab: Lab) -> QWidget:
    """Live transcript canvas with word links enabled."""
    found = Transcript(APP, EN, mic=MIC, clock=made_up_clock())
    zh = Language("zh")
    samples = (
        (
            "我们明天下午去图书馆看书。",
            "We are going to the library tomorrow afternoon to read.",
            (
                WordLink((0, 2), (0, 2), True, 0.95),
                WordLink((2, 4), (28, 36), True, 0.95),
                WordLink((7, 10), (20, 27), True, 0.95),
                WordLink((10, 12), (50, 54), True, 0.95),
            ),
        ),
        (
            "请把蓝色的笔记本带过来。",
            "Please bring the blue notebook over.",
            (
                WordLink((0, 1), (0, 6), True, 0.95),
                WordLink((2, 4), (17, 21), True, 0.95),
                WordLink((5, 8), (22, 30), True, 0.95),
                WordLink((8, 11), (7, 12), True, 0.95),
            ),
        ),
    )
    for idx, (orig, trans, links) in enumerate(samples, 1):
        found.apply(
            CaptionUpdate(
                CaptionId(f"wl-{idx}"),
                APP,
                CaptionKind.FINISHED,
                (Clause(orig, {EN: trans}, links={EN: links}),),
                zh,
                (zh,),
            )
        )
    shown = window(lab, lines=found)
    shown.follow_look(
        CaptionLook(
            word_links=WordLinks.ARROWS,
            said_in_link_colours=True,
            translation_in_link_colours=True,
        )
    )
    lab.pump()
    return shown


STATES = [
    State(f"ui_next.w2_{name}", run, gated=True)
    for name, run in (
        ("1000", lines_1000),
        ("searching", searching),
        ("no_matches", no_matches),
        ("empty", empty),
        ("scrolled_back", scrolled_back),
        ("my_speech", my_speech),
        ("respoken", respoken),
        ("paused", paused),
        ("minimum", minimum),
        ("lookup", lookup),
        ("saved_nav_bar", saved_nav_bar),
        ("line_hovered", line_hovered),
        ("word_links", word_links),
    )
]
