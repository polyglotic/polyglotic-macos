"""One app's live transcript, with search and export of finished captions.

CaptionLineCanvas follows speech until the learner scrolls back. Each
surface keeps its own layouts because widths, headings and text sizes
differ. Selection uses stable line keys even outside the viewport.

The app strip folds Copy all and Save below FOLD_BELOW. The settings
rail opens beside the list or as a popover on narrow windows.

Holds caption text: never log it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.line_actions import (
    LocalKeys,
    SavedOccurrences,
    bind_window_keys,
)
from polyglotic_desktop.ui_next.kit.line_actions import (
    actions as declared_line_actions,  # noqa: F401
)
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.render.caption_marks import Learner
from polyglotic_desktop.ui_next.render.caption_selection import (
    CaptionDetails,  # noqa: F401
    word_rects,  # noqa: F401
)
from polyglotic_desktop.ui_next.render.live_pill import LivePill, live_tip
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.surfaces.transcript_surface import (
    close_host_save_strip,
    create_viewing_mode,
    current_display,
    look_with_background,
)

# Keep the canvas API available to existing transcript_window callers.
from polyglotic_desktop.ui_next.transcript_canvas import (  # noqa: F401
    GAP,
    HEADING_GAP,
    HEADING_PX,
    LINES_LAID_OUT,
    PAD,
    SELECTED,
    STYLE,
    WHEEL_STEP,
    YOU,
    CaptionLineCanvas,
    CaptionSurface,
    TranscriptColors,
    _Heading,
    _style_for,
)
from polyglotic_desktop.ui_next.transcript_window_parts.chrome import (
    SettingsRail,
    _AppTag,
    live_playback,  # noqa: F401
    not_saved,
    stylesheet,
)
from polyglotic_desktop.ui_next.transcript_window_parts.navigation import (
    WindowNavigation,
)
from polyglotic_desktop.ui_next.transcript_window_parts.rail import (
    RAIL_SLIDE_MS,  # noqa: F401
    WindowRail,
)
from polyglotic_desktop.ui_next.transcript_window_parts.strip import (
    FOLD_BELOW,  # noqa: F401
    WindowStrip,
)
from polyglotic_desktop.ui_next.views.caption_window import (
    ORIGINAL_ONLY,
    CaptionLook,
    Notice,
    stepped,
)
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.transcript import (
    MIN_SIZE,
    MOST_OF_AREA,
    Transcript,
    TranscriptChoices,
    rail_inline,
)

if TYPE_CHECKING:
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtGui import (
        QAction,
        QCloseEvent,
        QHideEvent,
        QKeyEvent,
        QResizeEvent,
        QShowEvent,
    )
    from PySide6.QtWidgets import QLabel, QLineEdit, QToolButton

    from polyglotic_desktop.core.listening.sources import SourceLabel
    from polyglotic_desktop.core.listening.timing import CaptionId

SECONDARY_CONTROLS_DELAY_MS = 50
"""Milliseconds (range 1-100) before building controls outside the first frame."""


def _tr(text: str) -> str:
    return QApplication.translate("TranscriptWindow", text)


if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback
    from polyglotic_desktop.ui_next.surfaces.transcript_surface import MarkFeedback


log = logging.getLogger(__name__)


class TranscriptShell(QWidget):
    """Window or embedded container and tabs shared by live and kept transcripts."""

    def __init__(
        self,
        title: str,
        theme: style.Theme | None = None,
        *,
        owner: QWidget | None = None,
        as_window: bool = True,
    ) -> None:
        flags = Qt.WindowType.Window if as_window else Qt.WindowType.Widget
        super().__init__(owner, flags)
        self.setObjectName("transcript_window")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.apply_theme(theme or style.current())
        self.setWindowTitle(title)

    def apply_theme(self, theme: style.Theme) -> None:
        self.theme = theme
        self.setStyleSheet(stylesheet(theme))

    def _transcript_tabs(
        self, show: Callable[[bool], None]
    ) -> tuple[QWidget, QPushButton, QPushButton]:
        tabs = QWidget(self)
        tabs.setObjectName("Segmented")
        row = QHBoxLayout(tabs)
        row.setContentsMargins(4, 4, 4, 4)
        row.setSpacing(4)
        transcript = QPushButton(_tr("Transcript"), tabs)
        saved = QPushButton(tabs)
        for button in (transcript, saved):
            button.setCheckable(True)
            row.addWidget(button)
        tabs.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        transcript.clicked.connect(lambda: show(False))
        saved.clicked.connect(lambda: show(True))
        return tabs, transcript, saved

    @staticmethod
    def _saved_tab_text(count: int) -> str:
        return _tr("Saved ({count})").format(count=count)

    def _save_document(
        self, folder: SaveFolder, write: Callable[[Path], None], formats: str
    ) -> bool:
        path, _ = QFileDialog.getSaveFileName(
            self, _tr("Save transcript"), folder.start("transcript.txt"), formats
        )
        if not path:
            return False
        target = Path(path)
        try:
            write(target)
        except OSError:
            log.warning("Could not write the transcript export")
            QMessageBox.warning(self, _tr("Save transcript"), not_saved(target.name))
            return False
        folder.saved(target)
        return True


class TranscriptWindow(TranscriptShell):
    """One app's transcript window."""

    changed = Signal()
    language_wanted = Signal(str)
    links_wanted = Signal(bool)
    back_wanted = Signal(str, int)
    attach_wanted = Signal()

    buttons: dict[str, QToolButton]
    tag: _AppTag
    attach: QToolButton
    search: QLineEdit
    line_back: QPushButton
    line_previous: QPushButton
    line_next: QPushButton
    line_find: QPushButton
    line_count: QLabel
    recording_key: Callable[[], str | None]
    read_recording: Callable[[str], RecordedSession | None] | None
    make_playback: (
        Callable[
            [RecordedSession],
            tuple[SessionPlayback, Callable[[RecordedSession], None]],
        ]
        | None
    )
    recording_position: Callable[[int | None], None]
    live_player: SessionPlayback | None
    transcript_tab: QPushButton
    saved_tab: QPushButton
    line_navigation: QWidget
    list: CaptionLineCanvas
    _mark_feedback: MarkFeedback
    rail: SettingsRail
    body: QHBoxLayout
    _editor_slot: QVBoxLayout
    save_strip: SaveStripWidget | None
    _session_epoch: int
    foot: QLabel
    pill: LivePill
    notice: QLabel

    def __init__(
        self,
        key: str,
        transcript: Transcript,
        label: SourceLabel,
        choices: TranscriptChoices,
        theme: style.Theme | None = None,
        learner: Learner | None = None,
        you: SourceLabel | None = None,
        card: LookupCard | None = None,
        panels: Sequence[Callable[[], QWidget]] = (),
        save_folder: SaveFolder | None = None,
        kept: bool = True,
        look: CaptionLook | None = None,
        defer_secondary_controls: bool = False,
        *,
        saved_occurrences: SavedOccurrences | None = None,
        local_keys: LocalKeys | None = None,
    ) -> None:
        super().__init__(_tr("{app} - Transcript").format(app=label.name), theme)
        self._local_keys = local_keys or LocalKeys()
        self.key = key
        self.transcript = transcript
        self.label = label
        self.choices = choices
        self.colors = TranscriptColors.of(self.theme)
        self._theme_pending = False
        self._look = look or CaptionLook()
        self.local_view = create_viewing_mode(
            self,
            look_with_background(self._look, self.colors.background),
            "transcript_window.view",
            compact=True,
        )
        self.local_view.changed.connect(self._apply_view)
        self.translate_into = (
            str(transcript.target) if transcript.target else ORIGINAL_ONLY
        )
        self.save_folder = save_folder or SaveFolder()
        self.kept = kept
        self.notice_shown: Notice | None = None
        self.animate = True
        self._area: Rect | None = None
        self._keep_minimum()

        self._navigation = WindowNavigation(self, is_valid=isValid)
        self._strip = WindowStrip(
            self, defer_secondary_controls=defer_secondary_controls, is_valid=isValid
        )
        self._rail = WindowRail(self, panels=panels, is_valid=isValid)

        bind_window_keys(
            self,
            self._local_keys,
            {
                WindowAction.FIND: self._strip.focus_search,
                WindowAction.BACK: self._navigation.back_by_key,
            },
        )
        column = QVBoxLayout(self)
        self._column = column
        self._strip.build_body(
            column, transcript, label, learner, you, card, saved_occurrences
        )
        self._navigation.refresh()
        if defer_secondary_controls:
            QTimer.singleShot(
                SECONDARY_CONTROLS_DELAY_MS,
                self,
                self._strip.build_secondary_controls,
            )

    @property
    def popover_open(self) -> bool:
        return self._rail.popover_open

    @property
    def language_actions(self) -> dict[str, QAction]:
        return self._strip.ensure_language_menu()

    def show_saved_line(
        self, key: int, saved_keys: Sequence[int], *, row_id: str = "", offset: int = 0
    ) -> bool:
        return self._navigation.show_saved_line(
            key, saved_keys, row_id=row_id, offset=offset
        )

    def show_line(self, key: int) -> bool:
        return self._navigation.show_line(key)

    def show_caption(self, caption_id: CaptionId) -> bool:
        return self._navigation.show_caption(caption_id)

    def _apply_view(self) -> None:
        self.list.set_display(
            replace(current_display(self.local_view), base=self._look)
        )
        self.local_view.restyle()
        self._navigation.refresh()

    def follow_look(self, look: CaptionLook) -> None:
        self._look = look
        self.local_view.follow(look_with_background(look, self.colors.background))
        self._apply_view()

    def mount_editor(self, editor: QWidget) -> None:
        self._editor_slot.addWidget(editor)

    def open_save_strip_for_line(self, line: Line) -> SaveStripWidget | None:
        from polyglotic_desktop.ui_next.save_strip_hosts import (
            open_transcript_window_strip,
        )

        return open_transcript_window_strip(self, line_key=line.key)

    def open_save_strip_for_selection(
        self, start_key: int, start_char: int, end_key: int, end_char: int
    ) -> SaveStripWidget | None:
        from polyglotic_desktop.ui_next.save_strip_hosts import (
            open_transcript_window_strip,
        )

        return open_transcript_window_strip(
            self, char_selection=(start_key, start_char, end_key, end_char)
        )

    def close_save_strip(self) -> None:
        close_host_save_strip(self, self.list)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._mark_feedback.stop()
        self.local_view.dismiss()
        self.close_save_strip()
        if self.list.editing is not None:
            self.list.editing.close_editor()
        if self.live_player is not None:
            self.live_player.stop()
        super().closeEvent(event)

    def poll_recording(self) -> None:
        self._strip.poll_recording()

    def show_attached(self, attached: bool) -> None:
        self._strip.show_attached(attached)

    def show_label(self, label: SourceLabel, show_mic: bool) -> None:
        if label != self.label:
            self.label = label
            self.setWindowTitle(_tr("{app} - Transcript").format(app=label.name))
        self.list.source_color = label.color
        self.tag.show_label(label, show_mic, self.colors.text)

    def follow(
        self,
        label: SourceLabel,
        translate_into: str,
        show_mic: bool,
        you: SourceLabel,
    ) -> None:
        self.show_label(label, show_mic)
        self.translate_into = translate_into
        if you != self.list.you:
            self.list.you = you
            self.list.update()
        self._strip.sync_strip()
        self._navigation.refresh()

    def set_notice(self, notice: Notice | None) -> None:
        self._navigation.set_notice(notice)

    def apply_theme(self, theme: style.Theme) -> None:
        super().apply_theme(theme)
        if hasattr(self, "local_view"):
            self._navigation.apply_view_theme()

    def set_theme(self, theme: style.Theme) -> None:
        if theme == self.theme:
            return
        self.theme, self.colors = theme, TranscriptColors.of(theme)
        self._navigation.style_if_visible()

    def restyle(self) -> None:
        self._navigation.restyle()

    def close_save_strip_for_reset(self) -> None:
        self._session_epoch += 1
        self.close_save_strip()
        if self.list.editing is not None:
            self.list.editing.close_editor()

    def reset_transcript(self, transcript: Transcript) -> None:
        self._navigation.reset_transcript(transcript)

    def refresh(self) -> None:
        self._navigation.refresh()

    def set_search(self, query: str) -> None:
        with spans.span("transcript.search"):
            self.transcript.search(query)
            self._navigation.sync_saved_marks()
            self._navigation.refresh()

    def set_text_size(self, size: float) -> None:
        with spans.span("transcript.text_size"):
            self.transcript.set_text_size(size)
            if self.transcript.text_size == self.choices.text_size:
                return
            self.choices = replace(self.choices, text_size=self.transcript.text_size)
            self._navigation.refresh()
        self.changed.emit()

    def step_text(self, steps: int) -> None:
        self.set_text_size(stepped(self.transcript.text_size, steps))

    def go_live(self) -> None:
        self._navigation.go_live()

    def set_live_keys(self, keys: str) -> None:
        self.pill.set_key(keys)
        self.pill.setToolTip(live_tip(keys))
        self._navigation.fit_live_pill()

    def toggle_rail(self) -> None:
        self._rail.toggle_rail()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        return self._rail.handle_event_filter(watched, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        self._rail.handle_key_press(event, super().keyPressEvent)

    def text(self) -> str:
        return self._rail.export_captions(self.transcript.captions_kept(), "text")

    def copy_all(self) -> None:
        QGuiApplication.clipboard().setText(self.text())

    def save_as(self) -> bool:
        return self._save_document(
            self.save_folder,
            self._rail.save_to,
            _tr("Text (*.txt);;Subtitles (*.srt);;Spreadsheet (*.csv)"),
        )

    def save_to(self, path: Path) -> None:
        self._rail.save_to(path)

    def keep_to(self, area: Rect) -> None:
        self._area = area
        self._keep_minimum()

    def _keep_minimum(self) -> None:
        width, height = style.px(MIN_SIZE.width), style.px(MIN_SIZE.height)
        if self._area is not None:
            width = min(width, round(self._area.width * MOST_OF_AREA))
            height = min(height, round(self._area.height * MOST_OF_AREA))
        self.setMinimumSize(width, height)

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._rail.handle_resize()

    def hideEvent(self, event: QHideEvent) -> None:
        self._mark_feedback.stop()
        self.local_view.dismiss()
        self._strip.recording_poll.stop()
        self._rail.close_popover()

    def showEvent(self, event: QShowEvent) -> None:
        if self._theme_pending:
            self._navigation.restyle()
        self._strip.poll_recording()
        if rail_inline(self.width(), style.text_scale()) and self.choices.rail_open:
            self._rail.show_rail(True, animate=False)
        elif self._rail.makers and not self._rail.preparing:
            self._rail.preparing = True
            QTimer.singleShot(0, self, lambda: self._rail.prepare_rail())
        self._strip.fold()
        self._navigation.refresh()
