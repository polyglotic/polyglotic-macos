"""W4 Study states: live captions and Side panel hosted in Polyglotic (rows 13-15)."""

from dataclasses import replace

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QAbstractButton, QApplication, QSplitter, QWidget

from polyglotic_desktop.core.listening.captions import Language, WordLink
from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.main import (
    Interface,
    new_interface,
    wire_caption_windows,
    wire_transcripts,
)
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui_next.kit.toast import hide_toast
from polyglotic_desktop.ui_next.side_panel import SidePanel
from tools.recorded_captions import clause, finished
from tools.ui_lab.home import MadeUpApps, Memory, scaled
from tools.ui_lab.lab import Lab, State
from tools.ui_lab.lookup import sample_tools

STUDY_SIZE = (1100, 680)
APP_A = SourceId("app-1")
APP_B = SourceId("app-2")


def _study_interface(
    lab: Lab,
    *,
    joined: bool = False,
    settings: dict[str, object] | None = None,
) -> tuple[Interface, QSplitter]:
    base: dict[str, object] = {
        "learning": "zh",
        "whole_system": False,
        "apps": ["Browser", "Video"] if joined else ["Discord"],
        "history_enabled": False,
    }
    if settings:
        base.update(settings)
    store = Memory(base)
    tools = sample_tools()
    desktop = DesktopApp(store, tools, MadeUpApps())
    built = new_interface(desktop, store, tools, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    wire_transcripts(built.transcripts, desktop)
    if joined:
        built.windows.set_labels(
            {
                APP_A: SourceLabel("Browser", "#6acbe9"),
                APP_B: SourceLabel("Video", "#c98ad8"),
            },
            "You",
        )
        built.windows.set_captioned([("Browser", APP_A), ("Video", APP_B)])
        built.windows.join()
    else:
        built.windows.set_labels(
            {APP_A: SourceLabel("Discord", "#4dd0e1")},
            "You",
        )
        built.windows.set_captioned([("Discord", APP_A)])
    for caption in built.windows.windows.values():
        caption.always_shown = True
    desktop.set_connection(ConnectionState.LISTENING)
    listener = QtListener(desktop, None)
    listener.caption_updated(
        finished(
            "study-1",
            clause("请把蓝色笔记本带过来。", "Bring the blue notebook."),
            source=APP_A,
        )
    )
    listener.caption_updated(
        finished(
            "study-2",
            clause("我们下午三点开会。", "We have a meeting at three."),
            source=APP_B if joined else APP_A,
        )
    )
    first_caption = next(iter(built.windows.windows.values()))
    if first_caption.view.lines:
        first_caption.save_line(first_caption.view.lines[0].key)
        hide_toast()
    built.hub.window.resize(*scaled(STUDY_SIZE))
    built.hub.window.show()
    lab.pump()
    built.hub.window.live_strips[0].click()
    lab.pump()
    split = built.hub.window.findChild(QSplitter, "study.divider")
    assert split is not None
    panel = split.findChild(SidePanel)
    assert panel is not None
    panel.tabs["transcript"].click()
    lab.pump()

    def close() -> None:
        desktop.close()
        built.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    lab.closing.append(close)
    return built, split


def _press(lab: Lab, split: QSplitter, action: str) -> None:
    button = split.window().findChild(QAbstractButton, f"study.{action}")
    assert button is not None and button.isVisible()
    button.click()
    lab.pump()


def together(lab: Lab) -> QWidget:
    """Captions and Side panel side by side in Polyglotic (row 13)."""
    built, _ = _study_interface(lab)
    return built.hub.window


def together_swapped(lab: Lab) -> QWidget:
    """Side panel on the left, captions on the right (row 14)."""
    built, split = _study_interface(lab)
    _press(lab, split, "swap")
    return built.hub.window


def together_captions_only(lab: Lab) -> QWidget:
    """Captions expanded to fill Study (row 14)."""
    built, split = _study_interface(lab)
    _press(lab, split, "expand_captions")
    return built.hub.window


def together_panel_only(lab: Lab) -> QWidget:
    """Side panel expanded to fill Study (row 14)."""
    built, split = _study_interface(lab)
    _press(lab, split, "expand_panel")
    return built.hub.window


def together_popped_out(lab: Lab) -> QWidget:
    """Captions floating in their own window while Side panel stays in Study (row 15)."""
    built, split = _study_interface(lab)
    _press(lab, split, "detach")
    return built.hub.window


def together_joined(lab: Lab) -> QWidget:
    """Joined caption columns and shared Side panel in Study (rows 13, 79)."""
    built, _ = _study_interface(lab, joined=True)
    return built.hub.window


def together_word_links(lab: Lab) -> QWidget:
    """Study Side panel transcript with word-links toggle enabled."""
    built, split = _study_interface(
        lab,
        settings={"word_links": WordLinks.OFF.value},
    )
    en = Language("en")
    panel = split.findChild(SidePanel)
    assert panel is not None
    # Deliver a linked caption into the live transcript, then switch the Side
    # panel's viewing mode so both captions and the panel draw arrows.
    links = (
        WordLink((0, 1), (0, 6), True, 0.95),
        WordLink((2, 4), (17, 21), True, 0.95),
        WordLink((5, 8), (22, 30), True, 0.95),
        WordLink((8, 11), (7, 12), True, 0.95),
    )
    linked = finished(
        "study-links",
        replace(
            clause("请把蓝色的笔记本带过来。", "Please bring the blue notebook over."),
            links={en: links},
        ),
        source=APP_A,
    )
    built.windows.apply(linked)
    built.transcripts.apply(linked)
    from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplayMode

    panel.local_view._choose_mode(SurfaceDisplayMode.ALL_LINKS)
    panel.refresh()
    lab.pump()
    return built.hub.window


STATES = [
    State("ui_next.w4_together", together, gated=True),
    State("ui_next.w4_together_swapped", together_swapped, gated=True),
    State("ui_next.w4_together_captions_only", together_captions_only, gated=True),
    State("ui_next.w4_together_panel_only", together_panel_only, gated=True),
    State("ui_next.w4_together_popped_out", together_popped_out, gated=True),
    State("ui_next.w4_together_joined", together_joined, gated=True),
    State("ui_next.w4_together_word_links", together_word_links, gated=True),
]
