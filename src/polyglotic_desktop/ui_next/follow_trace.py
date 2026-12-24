"""Content-free caption-window actions in the owner's detail trace."""

import json
import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, ClassVar, cast

from PySide6.QtCore import QEvent, QObject

from polyglotic_desktop.perf import trace

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow


def record(window: int, action: str, state: Mapping[str, Any]) -> None:
    """Write an action when detail tracing is enabled; otherwise do one check."""
    if not trace.tracer().detail:
        return
    payload = {"kind": "follow", "window": window, "action": action, **state}
    logging.getLogger(trace.TRACE_LOG).info(
        json.dumps(payload, separators=(",", ":"), sort_keys=True)
    )


def record_window(window: "CaptionWindow", action: str) -> None:
    """Measure and record a caption window without caption-bearing values."""
    if not trace.tracer().detail:
        return
    maximum, offset, _page = window.canvas._layout.scroll_bar_metrics()
    placed = window.canvas.placed
    newest_bottom = max(
        (float(rect.bottom()) for _line, _opacity, rect in placed), default=0.0
    )
    # The newest caption's height stands for a line: the zones' own line
    # measure went with Steady.
    line_height = float(placed[-1][2].height()) if placed else 0.0
    record(
        window.index,
        action,
        {
            "joined": window.host is not None,
            "source_count": len(window._sources()),
            "following": window.view.scroll.following,
            "pill": window.pill.isVisible(),
            "view_height": round(window.canvas._view_height(), 1),
            "scroll_range": maximum,
            "scroll_offset": offset,
            "newest_bottom": round(newest_bottom, 1),
            "line_height": round(line_height, 1),
        },
    )


class _WindowEvents(QObject):
    """Record native window transitions without expanding CaptionWindow."""

    ACTIONS: ClassVar[dict[QEvent.Type, str]] = {
        QEvent.Type.Show: "opened",
        QEvent.Type.Resize: "resized",
        QEvent.Type.FocusIn: "focus_gained",
        QEvent.Type.FocusOut: "focus_lost",
        QEvent.Type.Close: "closed",
    }

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        action = self.ACTIONS.get(event.type())
        if action is not None:
            record_window(cast("CaptionWindow", watched), action)
        return False


def watch_window(window: QObject) -> None:
    """Attach the content-free native-transition recorder to ``window`` while
    the owner's detail trace is on. Off (every learner), nothing is installed:
    a Python event filter would sit in each caption window's event path, mouse
    moves included, for a trace no one reads."""
    if not trace.tracer().detail:
        return
    watcher = _WindowEvents(window)
    window.installEventFilter(watcher)
    setattr(window, "_follow_trace_watcher", watcher)  # noqa: B010
