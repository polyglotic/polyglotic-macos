"""Made-up caption updates for the new interface's tests, from the
recorded conversation in `tools.recorded_captions` - never real calls."""

import time
from collections.abc import Iterator
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QApplication, QWidget
from tools.recorded_captions import APP, recorded_captions

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.speaker import Ended, Sounding, Voice
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, JoinedChoices
from polyglotic_desktop.ui_next.views.panels import (
    LanguagesView,
    LookView,
    SessionLanguages,
)
from polyglotic_desktop.ui_next.views.transcript import Transcript
from tools import busy_pc

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.words_page import WordsPage

EN = Language("en")
ZH = Language("zh")
OTHER_APP = SourceId("other-app")
SEPARATE = JoinedChoices(on=False, chosen=True)
"""Windows start joined, so tests of separate windows must opt out."""
DISCORD = SourceLabel("Discord", "#4dd0e1")


def made_up(count: int = 10, **options: object) -> Transcript:
    """A transcript over `count` finished captions from the app."""
    found = Transcript(APP, EN, mic=SourceId("mic"), **options)  # type: ignore[arg-type]
    for update in finished_updates(count):
        found.apply(update)
    return found


class Views:
    """The session's panels' views, as `main.Panels` holds them."""

    def __init__(self) -> None:
        self.languages = LanguagesView(SessionLanguages())
        self.look = LookView(CaptionLook())


class FakeSpeaker:
    def __init__(self) -> None:
        self.said: list[tuple[str, str]] = []
        self.ended: Ended | None = None
        self.stops = 0

    def voices(self) -> tuple[Voice, ...]:
        return (Voice("made-up", "Made-up voice", "zh"),)

    def say(
        self, text: str, voice: Voice, rate: float, sounding: Sounding, ended: Ended
    ) -> None:
        self.said.append((text, voice.language))
        self.ended = ended

    def stop(self) -> None:
        self.stops += 1


def finished_updates(
    count: int, source: SourceId = APP, start: int = 0
) -> list[CaptionUpdate]:
    """`count` finished captions from `source`, each with its own id,
    cycling through the conversation's finished lines from the app."""
    pool = [
        update
        for _, update in recorded_captions()
        if update.kind is CaptionKind.FINISHED and update.source_id == APP
    ]
    return [
        replace(
            pool[n % len(pool)],
            caption_id=CaptionId(f"{source}-{n:05d}"),
            source_id=source,
            replaces=(),
        )
        for n in range(start, start + count)
    ]


def arriving(
    per_pass: int, source: SourceId = APP, start: int = 0
) -> Iterator[CaptionUpdate]:
    """New finished captions for a timed arrival of `per_pass` captions, for every try
    the budget judge may take: a warm-up pass and the timed one in each of
    `busy_pc.MOST_TRIES` tries - up to 4 on a busy runner, not 2. Made up front, so
    the timed arrivals don't time their making."""
    return iter(finished_updates(per_pass * 2 * busy_pc.MOST_TRIES, source, start))


def at_one_moment(window: "CaptionWindow") -> None:
    """`window` on a clock that stands still from now: the captions a test gives it
    arrive at one moment, as on a fast PC, and step into place. On a busy runner a
    pause of 0.1 s or more between two of them made the later one slide in - drawn
    below the window's foot, with nothing above it - and a point found on the words,
    or a press there, missed them. A test of the motion moves its own clock."""
    still = time.monotonic()
    window.clock = lambda: still


def live_update(caption_id: str, source: SourceId = APP) -> CaptionUpdate:
    """A live update: the first finished line, still being spoken."""
    first = finished_updates(1, source)[0]
    return replace(first, caption_id=CaptionId(caption_id), kind=CaptionKind.LIVE)


def withdrawn(caption_id: str, source: SourceId = APP) -> CaptionUpdate:
    return CaptionUpdate(CaptionId(caption_id), source, CaptionKind.WITHDRAWN)


def tab_stops(window: QWidget) -> list[QWidget]:
    """The widgets Tab visits in `window`, in the UI lab's order."""
    from tools.ui_lab.checks import tab_order

    return tab_order(window)


def export_written(page: "WordsPage") -> None:
    """Words' export written on its own thread and said: waits for the thread, then
    for its answer on this one."""
    exporting = page.exporting
    if exporting is not None:
        exporting.join(timeout=30)
    for _ in range(100):
        if page.exporting is None:
            return
        QApplication.processEvents()
    raise AssertionError("the export wasn't said")
