"""Settings rail animation, popover, key/filter handling, and export/copy owner."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QRect, QSize, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QCursor, QKeySequence, QResizeEvent
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.listening.transcript import (
    as_csv,
    as_srt,
    as_text,
    translation_text,
)
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.copying import (
    COPIED_MS,
    TYPING,
    copied,
    say_copied,
)
from polyglotic_desktop.ui_next.kit.languages import shown_name
from polyglotic_desktop.ui_next.views.transcript import RAIL_WIDTH, rail_inline

if TYPE_CHECKING:
    from PySide6.QtCore import QObject
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QWidget

    from polyglotic_desktop.core.listening.history import Caption
    from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow

RAIL_SLIDE_MS = 160


def _tr(text: str) -> str:
    return QApplication.translate("TranscriptWindow", text)


class WindowRail:
    """Owns settings-rail panel preparation, slide animation, popover, keys, and export."""

    def __init__(
        self,
        window: TranscriptWindow,
        *,
        panels: Sequence[Callable[[], QWidget]],
        is_valid: Callable[[object], bool],
    ) -> None:
        self._window = window
        self._is_valid = is_valid
        self.makers = list(panels)
        self.preparing = False
        self.predrawn = 0
        self.popover_open = False
        self.slide = QVariantAnimation(window)
        self.slide.setDuration(RAIL_SLIDE_MS)
        self.slide.valueChanged.connect(self.set_rail_width)
        self.slide.finished.connect(self.slid)

    def slid(self) -> None:
        if self._window.rail.width() == 0:
            self._window.rail.hide()

    def toggle_rail(self) -> None:
        w = self._window
        with spans.span("transcript.rail"):
            if rail_inline(w.width(), style.text_scale()):
                w.choices = replace(w.choices, rail_open=not w.choices.rail_open)
                self.show_rail(w.choices.rail_open, w.animate)
                w.changed.emit()
            elif self.popover_open:
                self.close_popover()
            else:
                self.open_popover()
            w._strip.sync_strip()

    def set_rail_width(self, width: object) -> None:
        if isinstance(width, int | float):
            self._window.rail.setFixedWidth(int(width))

    def show_rail(self, shown: bool, animate: bool) -> None:
        w = self._window
        if self.popover_open:
            self.close_popover()
        if shown:
            self.fill_rail()
        self.slide.stop()
        target = style.px(RAIL_WIDTH) if shown else 0
        if shown:
            w.rail.show()
        if not animate:
            self.set_rail_width(target)
            self.slid()
            return
        self.slide.setStartValue(w.rail.width() if w.rail.isVisible() else 0)
        self.slide.setEndValue(target)
        self.slide.start()

    def fill_rail(self) -> None:
        while self.makers:
            self.make_panel()

    def make_panel(self) -> None:
        with spans.span("transcript.rail_panel"):
            panel = self.makers.pop(0)()
            self._window.rail.add_panel(panel)
            panel.ensurePolished()

    def prepare_rail(self) -> None:
        w = self._window
        if not self._is_valid(w):
            return
        self.preparing = False
        if self.makers:
            self.make_panel()
        elif self.predrawn < 2:
            self.predraw_rail()
        else:
            return
        if self.makers or self.predrawn < 2:
            self.preparing = True
            QTimer.singleShot(0, w, lambda: self.prepare_rail())

    def predraw_rail(self) -> None:
        w = self._window
        if not w.rail.panels or w.rail.isVisible():
            self.predrawn = 2
            return
        column = w.rail.widget()
        if column is None:
            self.predrawn = 2
            return
        if self.predrawn == 0:
            with spans.span("transcript.rail_layout"):
                w.rail.ensurePolished()
                w.rail.setFixedWidth(style.px(RAIL_WIDTH))
                w.rail.resize(style.px(RAIL_WIDTH), max(1, w.list.height()))
                QApplication.sendEvent(w.rail, QResizeEvent(w.rail.size(), QSize()))
                layout = column.layout()
                if layout is not None:
                    layout.activate()
        else:
            with spans.span("transcript.rail_predraw"):
                shown = min(column.height(), max(1, w.list.height()))
                column.grab(QRect(0, 0, column.width(), shown))
        self.predrawn += 1

    def open_popover(self) -> None:
        w = self._window
        self.slide.stop()
        self.fill_rail()
        w.body.removeWidget(w.rail)
        w.rail.setFixedWidth(style.px(RAIL_WIDTH))
        self.popover_open = True
        self.place_popover()
        w.rail.show()
        w.rail.raise_()
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(w)

    def place_popover(self) -> None:
        w = self._window
        column = w.rail.widget()
        wanted = column.sizeHint().height() if column is not None else 0
        height = min(w.list.height(), max(200, wanted))
        width = style.px(RAIL_WIDTH)
        w.rail.setGeometry(w.width() - width, w.list.y(), width, height)

    def close_popover(self) -> None:
        if not self.popover_open:
            return
        w = self._window
        self.popover_open = False
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(w)
        w.rail.hide()
        w.rail.setFixedWidth(0)
        w.body.addWidget(w.rail)
        w._strip.sync_strip()

    def in_rail(self, widget: QObject) -> bool:
        rail = self._window.rail
        found: QObject | None = widget
        while found is not None:
            if found is rail:
                return True
            found = found.parent()
        return False

    def handle_event_filter(self, watched: QObject, event: QEvent) -> bool:
        w = self._window
        if (
            event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent)
            and w.line_navigation is not None
            and watched is w.search
        ):
            w._navigation.sync_find()
        if (
            self.popover_open
            and event.type() == QEvent.Type.MouseButtonPress
            and not self.in_rail(watched)
            and watched is not w.buttons.get("settings")
        ):
            self.close_popover()
        return False

    def handle_key_press(
        self, event: QKeyEvent, fallback: Callable[[QKeyEvent], None]
    ) -> None:
        w = self._window
        if event.key() == Qt.Key.Key_Escape and self.popover_open:
            self.close_popover()
            return
        search = getattr(w, "search", None)
        if (
            event.key() == Qt.Key.Key_Escape
            and search is not None
            and search.hasFocus()
            and search.text()
        ):
            search.clear()
            return
        window_action = w._local_keys.window_action(w, event)
        if window_action is WindowAction.FIND:
            w._strip.focus_search()
            event.accept()
            return
        typing = isinstance(QApplication.focusWidget(), TYPING)
        if window_action is WindowAction.BACK and w._navigation.back_by_key():
            event.accept()
            return
        if not typing and event.text() in ("[", "]"):
            w._navigation.step_saved(-1 if event.text() == "[" else 1)
            event.accept()
            return
        if (
            event.matches(QKeySequence.StandardKey.Copy)
            and not event.isAutoRepeat()
            and not typing
            and w.list._input.copy_by_key()
        ):
            event.accept()
            return
        fallback(event)

    def export_captions(self, captions: Sequence[Caption], kind: str) -> str:
        w = self._window
        languages = w.transcript.languages()
        seconds = w.transcript.seconds()
        names = {str(code): shown_name(str(code)) for code in languages}
        you = w.list.you.name
        if kind == "srt":
            return as_srt(captions, languages, w.transcript.started_at, seconds)
        zone = w.list.zone or datetime.now().astimezone().tzinfo
        if kind == "csv":
            sources = {
                caption.source_id: you if caption.by_you else w.label.name
                for caption in captions
            }
            return as_csv(captions, languages, zone, sources, seconds)
        return as_text(
            captions,
            languages,
            names,
            you,
            zone,
            seconds=seconds,
            respoken=_tr("re-spoken"),
        )

    def copy_all_clicked(self) -> None:
        w = self._window
        w.copy_all()
        button = w.buttons["copy"]
        button.setMinimumWidth(button.sizeHint().width())
        button.setText(f"✓ {copied()}")
        w._strip.copied_shown.start(COPIED_MS)

    def copy_all_chosen(self) -> None:
        w = self._window
        w.copy_all()
        say_copied(QCursor.pos(), w)

    def copied_done(self) -> None:
        button = self._window.buttons["copy"]
        button.setText(_tr("Copy all"))
        button.setMinimumWidth(0)

    def copy_line(self, key: int, part: str = "both") -> None:
        w = self._window
        line = next((ln for ln in w.transcript.lines if ln.key == key), None)
        if line is None:
            return
        captions = w.transcript.captions.parent_captions_of([line])
        languages = w.transcript.languages()
        seconds = w.transcript.seconds()
        rows = []
        for caption in captions:
            if part != "translation":
                rows.append(caption.original)
            if part != "said":
                rows.append(translation_text(caption, languages, seconds))
        text = "\n".join(filter(None, rows))
        if text:
            QApplication.clipboard().setText(text)
            say_copied(QCursor.pos(), w)

    def save_to(self, path: Path) -> None:
        w = self._window
        suffix = path.suffix.lower()
        kind = {".srt": "srt", ".csv": "csv"}.get(suffix, "text")
        content = self.export_captions(w.transcript.captions_kept(), kind)
        encoding = "utf-8-sig" if kind == "csv" else "utf-8"
        path.write_text(content, encoding=encoding, newline="")

    def handle_resize(self) -> None:
        w = self._window
        if (
            w.isVisible()
            and w.parentWidget() is None
            and not w.isMaximized()
            and not w.isMinimized()
        ):
            size = (w.width(), w.height())
            if size != w.choices.size:
                w.choices = replace(w.choices, size=size)
                w.changed.emit()
        w._strip.fold()
        inline = rail_inline(w.width(), style.text_scale())
        if self.popover_open:
            if inline:
                self.close_popover()
            else:
                self.place_popover()
        if not inline and not self.popover_open and w.rail.isVisible():
            self.slide.stop()
            self.set_rail_width(0)
            w.rail.hide()
        elif inline and w.choices.rail_open and not w.rail.isVisible():
            self.show_rail(True, animate=False)
        w._strip.sync_strip()
        w._navigation.place_overlays()
        w._mark_feedback.place_undo()
