"""A live update re-measures only the clause that changed, and the composer
finds its line breaks by bisection (polyglotic-hq 1941; 1720's findings 9
and 10): the same composition, with fewer measurements and fewer steps.
Made-up captions; the real caption window for the measuring, a fixed-pitch
stand-in for the fonts for the breaks."""

import math
from collections.abc import Callable, Iterator
from dataclasses import replace

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import chinese_tools
from tests.ui_next.test_caption_window import areas
from tests.ui_next.test_flow import ALL, PAIRED, STACKED, Pitch, models, one

from polyglotic_desktop.core.listening.captions import Clause, Language
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ui.recorded_captions import (
    APP,
    CONTROLS,
    GAME,
    MIC,
    clause,
    finished,
    live,
)
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.views import flow
from polyglotic_desktop.ui_next.views.flow import Flow, FlowOptions

# -- 1. a live update measures only its changed clause ---------------------------------


@pytest.fixture
def windows(qapp: QApplication) -> Iterator[CaptionWindows]:
    found = CaptionWindows(None, MIC, areas, learner=chinese_tools())
    found.set_captioned([("app", APP)])
    yield found
    found.close()


def _decoded(*clauses: Clause) -> tuple[Clause, ...]:
    """Clauses as the protocol decodes each update: new objects, equal to
    the last update's where nothing changed."""
    return tuple(replace(each) for each in clauses)


def _measured(window: CaptionWindow) -> int:
    """Sides measured so far by the window's composers (`CaptionLayout._flows`)."""
    return sum(found.measured for found in window.canvas.engine._flows.values())


def _said(
    window: CaptionWindow, qapp: QApplication, *clauses: Clause, new: bool
) -> None:
    window.view.apply(live("a", *_decoded(*clauses)))
    window.apply_changed(new_caption=new)
    window.canvas.repaint()
    qapp.processEvents()


def test_a_live_update_measures_only_its_changed_clause(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    window = windows.windows["app"]
    window.show()
    _said(window, qapp, GAME, CONTROLS, clause("我的电脑", "My computer"), new=True)
    at_first = _measured(window)
    assert at_first > 0 and at_first % 3 == 0, at_first
    sides = at_first // 3  # each clause's sides: what said, and what meant

    grown = clause("我的电脑又卡了，", "My computer froze again,")
    _said(window, qapp, GAME, CONTROLS, grown, new=False)

    assert _measured(window) - at_first == sides  # the third clause's only


# -- 3. the breaks are a linear scan's, on every corpus line ---------------------------


def _linear_unit_at(self: object, char: int) -> int:
    starts: list[int] = self.starts  # type: ignore[attr-defined]
    for n, start in enumerate(starts):
        if start >= char:
            return n
    return len(starts)


def _linear_fitting(self: object, first: int, end: int, room: float) -> int:
    width: Callable[[int, int], float] = self.width  # type: ignore[attr-defined]
    fits = first
    while fits < end and width(first, fits + 1) <= room + flow.FIT:
        fits += 1
    return fits


def _composed(options: FlowOptions) -> list[object]:
    captions = one(*ALL)
    composer = Flow(Pitch())
    return [composer.compose(captions, width, options) for width in range(120, 901, 7)]


@pytest.mark.parametrize("options", [PAIRED, STACKED], ids=["paired", "stacked"])
def test_breaks_match_a_linear_scan_on_every_corpus_line(
    options: FlowOptions, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = _composed(options)
    with monkeypatch.context() as scan:
        scan.setattr(flow._Side, "unit_at", _linear_unit_at)
        scan.setattr(flow._Side, "fitting", _linear_fitting)
        reference = _composed(options)
    assert found == reference


# -- 4. fitting reads logarithmically many widths --------------------------------------


def test_fitting_reads_logarithmically_many_widths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    words = " ".join(f"w{n}" for n in range(300))
    (model,) = models(finished("a", clause(words, words), language=Language("en")))
    side = Flow(Pitch())._side(model.clauses[0], RowKind.ORIGINAL, Language("en"))
    assert len(side.starts) == 300
    read: list[tuple[int, int]] = []
    real = flow._Side.width

    def counted(self: object, first: int, end: int) -> float:
        read.append((first, end))
        return real(self, first, end)  # type: ignore[arg-type]

    monkeypatch.setattr(flow._Side, "width", counted)
    room = real(side, 0, 300) / 2
    fits = side.fitting(0, 300, room)

    assert 0 < fits < 300
    assert real(side, 0, fits) <= room + flow.FIT < real(side, 0, fits + 1)
    assert len(read) <= 2 * math.ceil(math.log2(300)) + 2, len(read)
