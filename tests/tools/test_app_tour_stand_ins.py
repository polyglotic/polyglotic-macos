"""The app tour's stand-ins take what the app hands its OS adapters."""

import dataclasses
import inspect
from collections.abc import Callable, Iterator
from typing import Any

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import chinese_tools
from tests.ui_next.made_up import EN, ZH
from tests.ui_next.test_caption_window import areas
from tools.recorded_captions import APP, MIC

from polyglotic_desktop import main
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
)
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ui_next.caption.wording import word_hint
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.views.caption_window import WindowChoices
from tools import app_tour


def _stand_ins() -> Any:
    real = dataclasses.make_dataclass(
        "Real", [(f.name, Any, None) for f in dataclasses.fields(main.OsAdapters)]
    )
    os_adapters: Callable[..., Any] = app_tour.adapters(
        lambda _system: real(), np.zeros(16, dtype=np.float32)
    )
    return os_adapters()


def test_the_tours_speaker_takes_the_recordings_main_hands_it() -> None:
    from polyglotic_desktop.platform.recorded_voices import Recordings

    speaker = _stand_ins().speaker
    inspect.signature(speaker).bind(Recordings())  # as main calls it


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    app = QApplication.instance() or QApplication(["test"])
    assert isinstance(app, QApplication)
    yield app


def test_a_word_finds_lookup_word_on_compact_caption_window_with_hint(
    qapp: QApplication,
) -> None:
    """A compact window showing the first-run hint still renders its caption
    below notice_foot so app_tour.a_word finds a clickable word."""
    window = CaptionWindow(
        "Stand-in player",
        APP,
        WindowChoices(),
        SourceLabel("Stand-in player", "#4dd0e1"),
        mic=MIC,
        areas=areas,
        learner=chinese_tools(),
    )
    try:
        window.resize(400, 228)
        window.show()
        window.set_hint(word_hint())
        window.view.apply(
            CaptionUpdate(
                CaptionId("tour-1"),
                APP,
                CaptionKind.FINISHED,
                (
                    Clause(
                        "北京的研究生在电脑上研究生命的起源，还打游戏踢足球。",
                        {
                            EN: (
                                "The graduate student in Beijing researches the origin "
                                "of life on the computer, and plays games and soccer."
                            )
                        },
                    ),
                ),
                ZH,
                (ZH,),
            )
        )
        window.apply_changed(new_caption=True)
        window.canvas.finish_glide()
        qapp.processEvents()
        window.grab()
        qapp.processEvents()

        assert window.notice_foot() > 0
        assert window.canvas.placed
        spot = app_tour.a_word(window)
        assert spot is not None
        marked = window._interactions.marked_at(spot)
        assert marked is not None
        assert window.word_at(marked) is not None
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()
