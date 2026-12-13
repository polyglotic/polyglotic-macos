"""Two fresh CLI processes exercise a signed pack without real network access."""

from collections.abc import Callable
from typing import Any
from urllib.request import Request, urlopen

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui.test_pack_delivery import until
from tests.ui_next.made_up import at_one_moment
from tests.ui_next.test_lookup_card import card, click, find, window

from polyglotic_desktop.adapters.pack_downloads import PackDeliveries
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.timing import CaptionId


def attach_pack_journey(
    log: Any,
    state: dict[str, Any],
    patch: pytest.MonkeyPatch,
    feed: str,
    *,
    install: bool,
) -> tuple[Callable[[QApplication], None], Callable[[Request, float], Any]]:
    closed: list[str] = []
    log.notes["pack_worker_shutdown"] = closed
    close_worker = PackDeliveries.close

    def record_close(worker: PackDeliveries) -> None:
        close_worker(worker)
        closed.append(worker.folder.folder.name)

    def open_fixture(request: Request, timeout: float) -> Any:
        assert request.full_url.startswith(feed)
        return urlopen(request, timeout=timeout)

    patch.setattr(PackDeliveries, "close", record_close)

    def drive(app: QApplication) -> None:
        import traceback

        hub = state["interface"].hub
        desktop = state["desktop"]
        try:
            if install:
                hub.window.go_to("learning")
                packs = hub.packs
                assert packs is not None
                until(lambda: bool(packs.line("ru").size))
                page = hub.learning
                index = page.choices.findData("ru")
                assert index >= 0
                page.choices.setCurrentIndex(index)
                assert page.add.isVisible() and page.add.isEnabled()
                QTest.mouseClick(page.add, Qt.MouseButton.LeftButton)

            assert desktop.tools is not None
            until(lambda: "ru" in desktop.tools.basic)
            assert desktop.settings.value.learning_languages.learns("ru")
            caption = window(state["interface"].windows)
            caption.setGeometry(80, 160, 760, 420)
            caption.show()
            at_one_moment(caption)
            caption.set_language("en")
            russian = Language("ru")
            english = Language("en")
            desktop.feed.apply(
                CaptionUpdate(
                    CaptionId("signed-dictionary-caption"),
                    caption.source,
                    CaptionKind.FINISHED,
                    (Clause("дом", {english: "Synthetic caption."}),),
                    russian,
                    (russian,),
                )
            )
            app.processEvents()
            caption.canvas.repaint()
            _, point = find(caption, "дом")
            click(caption, point)
            lookup = card(state["interface"].windows)
            app.processEvents()
            lookup.repaint()
            shown = lookup.model.card()
            assert lookup.isVisible() and shown.pinned
            log.notes["pack_lookup"] = {
                "word": shown.word,
                "basic": shown.basic,
                "senses": [
                    sense for reading in shown.readings for sense in reading.senses
                ],
            }
            frame = hub.window.grab()
            assert not frame.isNull() and frame.width() > 0 and frame.height() > 0
            log.notes["main_window_grab"] = [frame.width(), frame.height()]
        except Exception:  # noqa: BLE001 - return the actual failure from the Qt callback
            log.notes["pack_journey_error"] = traceback.format_exc()
        finally:
            desktop.quit.trigger()

    return drive, open_fixture
