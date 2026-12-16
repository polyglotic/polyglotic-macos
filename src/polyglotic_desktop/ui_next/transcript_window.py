"""W2, the transcript window: one app's finished captions this session
(polyglotic-hq project 109's structure, section 3; the user, 2026-11-06:
"a different transcript per app", and its settings in the window).

A normal window - title bar, taskbar entry - in the new interface's
window theme (`ui_next.style`: today's theme's colours, which `main`
hands over), dressed by a stylesheet of its own. Its parts:
- **the app strip:** the app's dot and label (and the mic mark while its
  caption window shows my speech); its caption window's language (or
  Original only) - the same control as the caption window's; A- / A+ for
  this transcript's own text size; search;
  Copy all; Save transcript as…; Settings. Below `FOLD_BELOW` px, Copy
  all and Save as… fold into "…".
- **the line canvas** (`CaptionLineCanvas`): painted on the caption layout engine,
  only the lines that show laid out - 1,000 lines listed, never a document
  rebuilt (today's took 87-116 ms per caption; project 108). Each line:
  its time, "You" for my speech, the language spoken, "checked by the
  best model" - then what was said and its translation, with search matches
  marked. Follows the newest
  line until scrolled back ("Back to live · N new"); right-click copies a
  line - as Copy all
  writes it, what was said alone, or its translation alone (333).
  **Selecting** (polyglotic-hq 343): a drag across lines and within them
  selects what was said and translations as they show (`anchor`, `head`:
  places in the text, so lines scrolled away stay selected; above or below
  the list, a drag scrolls); Shift-click extends it; Ctrl+C, Ctrl+A and
  the right-click menu - Copy, Select all, in place of the line's while
  something is selected - copy it (`views.transcript.selected_text`).
  **The lookup:**
  the word under the mouse - by the word split - is drawn softly behind
  and looked up in the card every caption window shares (`lookup_card`,
  owned by `CaptionWindows`) once the mouse rests; a click pins it, on
  release, unless the mouse dragged (today's transcript: hover to look
  up, click to keep it open).
- **the settings rail** (`SettingsRail`): slides in from the right and
  narrows the list; below 700 px wide it opens as a popover instead. It
  holds the session's three panels (`ui_next.panels`: Languages - with
  "This window", its caption window's language and Show my speech here -
  and Look), made the first time the rail opens.
- **the foot:** "N lines · following", "· scrolled back", "N matches"; past
  the lines listed, that Copy all and Save have them all (137); and,
  while not searching, that the transcript is gone when the app quits
  unless it's saved - it's kept this session only (polyglotic-hq 228);
  the list itself gives empty Transcript and Saved instructions. During a
  search the foot alone reports the result count, including zero.

**Its own layout cache** (decided in project 116, 110's open question):
a transcript and its caption window never lay out a line at the same
width, text size and style - the transcript has its own text size, its
own width (less its rail), its own type (theme colours, 16 px, a heading
per line) and only finished captions - so a shared cache would have no
hits, while its keys would need the view in them and the two windows'
evictions would be tied. Each surface keeps its own (`CaptionLayout`),
of `LINES_LAID_OUT` lines (polyglotic-hq 239).

Holds caption text: never log it.
"""

import bisect
import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QEvent,
    QLocale,
    QObject,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QHideEvent,
    QKeyEvent,
    QKeySequence,
    QPainter,
    QPaintEvent,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.listening.history import Caption
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.listening.transcript import (
    as_csv,
    as_srt,
    as_text,
    translation_text,
)
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next import style, wheel
from polyglotic_desktop.ui_next.caption_marks import (
    Learner,
)
from polyglotic_desktop.ui_next.caption_notices import notice_text
from polyglotic_desktop.ui_next.caption_selection import (
    CaptionDetails,  # noqa: F401
    word_rects,  # noqa: F401
)
from polyglotic_desktop.ui_next.controls import Flow
from polyglotic_desktop.ui_next.copying import (
    COPIED_MS,
    TYPING,
    copied,
    say_copied,
)
from polyglotic_desktop.ui_next.languages import (
    in_sentence,
    language_name,
    shown_name,
)
from polyglotic_desktop.ui_next.line_actions import (
    LocalKeys,
    SavedOccurrences,
    bind_window_keys,
)
from polyglotic_desktop.ui_next.line_actions import (
    actions as declared_line_actions,  # noqa: F401
)
from polyglotic_desktop.ui_next.live_pill import LivePill, live_tip
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.os_words import hotkeys_here
from polyglotic_desktop.ui_next.save_folder import SaveFolder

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
from polyglotic_desktop.ui_next.views.caption_window import (
    ORIGINAL_ONLY,
    CaptionLook,
    Notice,
    stepped,
)
from polyglotic_desktop.ui_next.views.captions import (
    Line,
    original_utterance,
)
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.scroll import Anchor
from polyglotic_desktop.ui_next.views.sentences import (
    saved_key,
)
from polyglotic_desktop.ui_next.views.transcript import (
    MIN_SIZE,
    MOST_OF_AREA,
    RAIL_WIDTH,
    SAVED_LINE_ANCHOR,
    Transcript,
    TranscriptChoices,
    rail_inline,
)
from polyglotic_desktop.ui_next.word_links_control import (
    WordLinksToggle,
    word_links_button,
)

FOLD_BELOW = 820
"""Narrower than this, Copy all and Save as… fold into "…" and Settings
shows its gear alone: the strip fits down to the minimum, 520 px."""
RAIL_SLIDE_MS = 160
SECONDARY_CONTROLS_DELAY_MS = 50
"""Milliseconds (range 1-100) before building controls outside the first
frame; 50 keeps first-map work inside the click budget without a perceptible
delay when the learner reaches Search, Copy, Save or Settings."""


def _tr(text: str) -> str:
    return QApplication.translate("TranscriptWindow", text)


def _trn(text: str, n: int) -> str:
    """A count's text in the language's form for `n` (decision 0034)."""
    return QApplication.translate("TranscriptWindow", text, None, n)


if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.ports.speaker import ClipSpeaker, Sounding
    from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
    from polyglotic_desktop.ui_next.session_page import SessionPage
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback


log = logging.getLogger(__name__)


def not_saved(name: str) -> str:
    """What Save transcript as... says when the file couldn't be written:
    open in another program (Excel locks a CSV it has open), or a folder
    that can't be written to."""
    return _tr(
        "Couldn't save {name}. It may be open in another program, or the "
        "folder may be read-only - close it or pick another folder, and "
        "try again."
    ).format(name=name)


def stylesheet(theme: style.Theme) -> str:
    """The window's own stylesheet - scoped to it, never the app's: the new
    interface's (`style.stylesheet`, which the panels in its rail need),
    and the transcript's own parts."""
    c = TranscriptColors.of(theme)
    ink = QColor(c.accent_text)
    red, green, blue = ink.red(), ink.green(), ink.blue()
    key_ink = f"{red},{green},{blue}"
    return (
        style.stylesheet(theme)
        + f"""
QWidget#transcript_window {{ background: {c.background}; }}
QWidget#transcript_window\\.strip {{ border-bottom: 1px solid {c.border}; }}
QWidget#transcript_window\\.strip QToolButton {{ border-radius: 6px; padding: 3px 6px; }}
QToolButton::menu-indicator {{ image: none; width: 0; }}
QPushButton#transcript_window\\.back_to_live {{ background: {c.accent};
  border: none; border-radius: 10px; }}
QPushButton#transcript_window\\.back_to_live QLabel#live_pill\\.words {{
  color: {c.accent_text}; background: transparent; font-weight: 600; }}
QPushButton#transcript_window\\.back_to_live QLabel#live_pill\\.keycap {{
  color: rgba({key_ink},{LivePill.KEY_INK_ALPHA}); background: rgba({key_ink},24);
  border: 1px solid rgba({key_ink},95); border-radius: {LivePill.KEY_RADIUS_PX}px;
  padding: 0px 4px; font-weight: 400; }}
QLabel#transcript_window\\.notice {{ background: {c.surface}; border: 1px solid {c.border};
  border-radius: 9px; padding: 2px 12px; }}
QLabel[foot="true"] {{ color: {c.dim}; font-size: {style.px(12)}px; }}
QLineEdit#transcript_window\\.search {{ placeholder-text-color: {c.dim}; }}
QWidget#SessionHeading {{ border-bottom: 1px solid {c.border}; }}
QWidget#SessionHeading QLineEdit#PageTitle {{
  background: transparent; border: 1px solid transparent; padding: 1px 6px; }}
QWidget#SessionHeading QLineEdit#PageTitle:hover {{ background: {c.surface}; }}
QWidget#SessionHeading QLineEdit#PageTitle:focus {{ border-color: {c.focus}; }}
QToolButton[inlineEdit="true"] {{
  background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 2px; }}
QToolButton[inlineEdit="true"]:hover:enabled {{ background: {c.surface_2}; }}
QToolButton[inlineEdit="true"]:pressed:enabled {{ background: {c.surface_3}; }}
QToolButton[inlineEdit="true"]:focus {{ border-color: {c.focus}; }}
QWidget#SessionPlayback {{ background: {c.surface}; border-bottom: 1px solid {c.border}; }}
QPushButton#SessionPlay {{ background: {c.accent}; color: {c.accent_text};
  border-radius: 12px; min-width: {style.px(40)}px; padding: 4px 12px; }}
QWidget#SessionToolbar {{ background: {c.background}; border-bottom: 1px solid {c.border}; }}
QPushButton[sourceChip="true"] {{
  background: {c.surface}; color: {c.dim}; border: 1px solid {c.border};
  border-radius: 10px; padding: 4px 12px; }}
QPushButton[sourceChip="true"]:hover {{ background: {c.surface_2}; color: {c.text}; }}
QPushButton[sourceChip="true"]:checked {{
  background: {c.surface_3}; color: {c.text}; border-color: {c.accent}; }}
QPushButton[sourceChip="true"]:focus {{ border-color: {c.focus}; }}
QWidget#session_page\\.review_drawer {{ background: {c.surface}; border-bottom: 1px solid {c.border}; }}
QWidget#session_page\\.review_drawer[column="true"] {{
  background: {c.surface}; border-bottom: none; border-left: 1px solid {c.border}; }}
QWidget#session_page\\.review_panel, QWidget#session_page\\.review_body {{ background: {c.surface}; }}
QLabel[railTitle="true"] {{ font-size: {style.px(16)}px; font-weight: 700; color: {c.text}; }}
QLabel[sectionHeading="true"] {{ font-size: {style.px(13)}px; font-weight: 700; color: {c.text}; }}
QLabel[statValue="true"] {{ font-size: {style.px(18)}px; font-weight: 700; color: {c.text}; }}
QFrame[reviewStat="true"] {{ background: {c.surface_2}; border-radius: 9px; }}
QLabel[countPill="true"] {{
  background: {c.surface_3}; color: {c.dim}; border-radius: 8px;
  padding: 1px 7px; font-size: {style.px(11)}px; font-weight: 600; }}
QFrame[metaChip="true"] {{ background: {c.surface}; border-radius: 10px; }}
QFrame[sessionState="live"] {{
  background: {c.surface_2}; border: 1px solid {c.success}; border-radius: 10px; }}
QFrame[sessionState="live"] QLabel {{ color: {c.success}; font-weight: 600; font-size: {style.px(12)}px; }}
QFrame[sessionState="ended"] {{
  background: {c.surface_2}; border: 1px solid {c.border}; border-radius: 10px; }}
QFrame[sessionState="ended"] QLabel {{ color: {c.dim}; font-weight: 600; font-size: {style.px(12)}px; }}
QLabel[keycap="true"] {{
  color: {c.dim}; border: 1px solid {c.border}; border-radius: 4px;
  padding: 1px 6px; font-size: {style.px(11)}px; }}
QWidget#session_page\\.narrow_tabs {{
  background: {c.background}; border-bottom: 1px solid {c.border}; }}
QListWidget#session_page\\.saved_list, QListWidget#session_page\\.new_words_list {{
  background: transparent; border: none; padding: 0px; }}
QListWidget#session_page\\.saved_list::item, QListWidget#session_page\\.new_words_list::item {{
  background: {c.surface_2}; border-radius: 8px; padding: 6px 8px; }}
QListWidget#session_page\\.saved_list::item:hover, QListWidget#session_page\\.new_words_list::item:hover {{
  background: {c.surface_3}; }}
QFrame[keywordChip="true"] {{
  background: {c.surface_2}; border: 1px solid {c.border}; border-radius: 10px; }}
QToolButton[keywordRemove="true"] {{
  background: transparent; border: none; border-radius: 6px; padding: 0px; color: {c.dim}; }}
QToolButton[keywordRemove="true"]:hover {{ background: {c.surface_3}; color: {c.text}; }}
QToolButton[keywordRemove="true"]:focus {{ border: 1px solid {c.focus}; }}
ArchiveList {{ background: {c.background}; border: none; border-radius: 0px; padding: 0px; }}
QScrollArea#transcript_window\\.rail {{ background: {c.background}; border: none;
  border-left: 1px solid {c.border}; }}
QWidget#transcript_window\\.rail_column {{ background: {c.background}; }}
"""
    )


# -- the settings rail -------------------------------------------------------------------


class SettingsRail(QScrollArea):
    """The transcript's settings: the session's panels - Languages (with
    "This window") and Look - one under another."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("transcript_window.rail")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        column_widget = QWidget()
        column_widget.setObjectName("transcript_window.rail_column")
        self.column = QVBoxLayout(column_widget)
        self.column.setContentsMargins(12, 12, 12, 12)
        self.column.setSpacing(12)
        self.column.addStretch(1)
        self.setWidget(column_widget)
        self.panels: list[QWidget] = []
        wheel.guard(self)  # the wheel scrolls the rail, never a setting (304)

    def add_panel(self, panel: QWidget) -> None:
        """A panel under the others (each its own card)."""
        self.column.insertWidget(len(self.panels), panel)
        self.panels.append(panel)


class _AppTag(QWidget):
    """The app's colour dot and label, and the mic mark while its caption
    window shows my speech."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.label = SourceLabel("", YOU)
        self.mic = False
        self.color = "#e9ecf1"
        self._font = QFont()
        self._font.setFamilies(style.UI_FAMILIES)
        self._font.setPixelSize(style.px(13))
        self._font.setWeight(QFont.Weight.DemiBold)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(style.px(48))

    def restyle(self) -> None:
        """At the text size now."""
        self._font.setPixelSize(style.px(13))
        self.setMinimumWidth(style.px(48))
        self.updateGeometry()

    def show_label(self, label: SourceLabel, mic: bool, color: str) -> None:
        self.label, self.mic, self.color = label, mic, color
        self.setToolTip(
            _tr("{app} - shows my speech").format(app=label.name) if mic else label.name
        )
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        width = 16 + QFontMetrics(self._font).horizontalAdvance(self.label.name[:28])
        return QSize(width + (20 if self.mic else 0) + 4, style.px(26))

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.label.color))
        painter.drawEllipse(QRectF(2, self.height() / 2 - 4.5, 9, 9))
        painter.setPen(QColor(self.color))
        painter.setFont(self._font)
        metrics = QFontMetrics(self._font)
        room = self.width() - 16 - (20 if self.mic else 0)
        name = metrics.elidedText(self.label.name, Qt.TextElideMode.ElideRight, room)
        painter.drawText(
            QRectF(16, 0, room, self.height()), Qt.AlignmentFlag.AlignVCenter, name
        )
        if self.mic:  # a small microphone: the window shows my speech
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(YOU))
            x = 16 + metrics.horizontalAdvance(name) + 8
            mid = self.height() / 2
            painter.drawRoundedRect(QRectF(x, mid - 7, 6, 9), 3, 3)
            painter.drawRect(QRectF(x + 2.5, mid + 3, 1, 3))
            painter.drawRect(QRectF(x - 1, mid + 6, 8, 1))
        painter.end()


# -- the window -----------------------------------------------------------------------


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
        self.theme = theme or style.current()
        # Applying the sheet before the child tree is built avoids a repolish
        # and first-frame delay when the learner opens the window.
        self.setStyleSheet(stylesheet(self.theme))
        self.setWindowTitle(title)

    def apply_theme(self, theme: style.Theme) -> None:
        """Apply a Light or Dark window theme stylesheet to this transcript shell."""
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


def live_playback(
    audio: "RecordedSession", speaker: "ClipSpeaker", sounding: "Sounding"
) -> tuple["SessionPlayback", Callable[["RecordedSession"], None]]:
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback

    player = SessionPlayback(audio, speaker, sounding)
    player.setObjectName("LiveRecording")
    player.timeline.setObjectName("LiveRecordingPosition")
    return player, player.update_audio


class TranscriptWindow(TranscriptShell):
    """One app's transcript window. `choices` are what it remembers (text
    size, rail); its caption window's choices and the session's are shown
    by `follow`, and asked for through its signals."""

    changed = Signal()
    """Its choices changed (text size, rail open)."""
    language_wanted = Signal(str)
    """Its caption window's language (ORIGINAL_ONLY: none), from the strip."""
    links_wanted = Signal(bool)
    """Word links toggled from the transcript strip."""
    back_wanted = Signal(str, int)
    attach_wanted = Signal()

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
        """`theme`: the window theme (default: the new interface's now);
        `card`: the lookup card the caption windows share (none: no lookup);
        `panels`: what makes each of the session's panels for its rail -
        made one per turn of the event loop once the window shows
        (`_prepare_rail`), or all at once if the rail opens first;
        `save_folder`: where Save transcript as... opens (none: Documents,
        this window's last save remembered while it's open)."""
        super().__init__(_tr("{app} - Transcript").format(app=label.name), theme)
        self._local_keys = local_keys or LocalKeys()
        self.key = key
        self.transcript = transcript
        self.label = label
        self.choices = choices
        self.colors = TranscriptColors.of(self.theme)
        self._links = WordLinksToggle(look)
        self._defer_secondary_controls = defer_secondary_controls
        self._makers = list(panels)
        self._preparing = False
        self._predrawn = 0  # steps of drawing the rail unseen done (of 2)
        self.translate_into = (
            str(transcript.target) if transcript.target else ORIGINAL_ONLY
        )
        self._language_actions: dict[str, QAction] = {}
        self.save_folder = save_folder or SaveFolder()
        self.kept = kept
        self.notice_shown: Notice | None = None
        self.animate = True  # the rail slides (off in the lab and tests)
        self._slide = QVariantAnimation(self)
        self._slide.setDuration(RAIL_SLIDE_MS)
        self._slide.valueChanged.connect(self._rail_width)
        self._slide.finished.connect(self._slid)
        self._area: Rect | None = None  # the work area it opened on (`keep_to`)
        self.popover_open = False
        """The rail floats over the list's right (narrower than 700 px)."""
        self._keep_minimum()

        workspace_layout = QVBoxLayout(self)
        workspace_layout.setContentsMargins(0, 0, 0, 0)
        self._workspace = QStackedWidget()
        workspace_layout.addWidget(self._workspace)
        self._live_view = QWidget()
        self._workspace.addWidget(self._live_view)
        bind_window_keys(
            self._live_view,
            self._local_keys,
            {
                WindowAction.FIND: self._focus_search,
                WindowAction.BACK: self._back_by_key,
            },
        )
        column = QVBoxLayout(self._live_view)
        self._column = column
        self.recording_key: Callable[[], str | None] = lambda: None
        self.read_recording: Callable[[str], RecordedSession | None] | None = None
        self.make_playback: (
            Callable[
                [RecordedSession],
                tuple[SessionPlayback, Callable[[RecordedSession], None]],
            ]
            | None
        ) = None
        self.recording_position: Callable[[int | None], None] = lambda _position: None
        self.live_player: SessionPlayback | None = None
        self._live_recording: str | None = None
        self._update_audio: Callable[[RecordedSession], None] | None = None
        self._reviewing_recording = False
        from polyglotic_desktop.ui_next.session_playback import (
            LIVE_RECORDING_POLL_MS,
            _RecordingRead,
        )

        self._recording_read = _RecordingRead()
        self._recording_read.ready.connect(self._show_recording)
        self._recording_poll = QTimer(self)
        self._recording_poll.setInterval(LIVE_RECORDING_POLL_MS)
        self._recording_poll.timeout.connect(self.poll_recording)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._build_strip())
        self.line_navigation: QWidget = None  # type: ignore[assignment]
        self._navigation_keys: tuple[int, ...] = ()
        self._return_to: tuple[str, int] | None = None
        self._saved_tab_return: tuple[Anchor | None, str] | None = None
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.list = CaptionLineCanvas(
            transcript,
            learner,
            you,
            self,
            look=look,
            saved_occurrences=saved_occurrences,
        )
        self.list.search_count_in_footer = True
        self.list.card = card
        if learner is not None:
            from polyglotic_desktop.ui_next.transcript_editing import TranscriptEditing

            self.list.editing = TranscriptEditing(self)
            self.list.line_marker = self.list.editing.marker
        self.list.copy_wanted.connect(self._copy_line)
        self.list.text_step.connect(self.step_text)
        self.list.scrolled.connect(self.refresh)
        self.list.line_clicked.connect(self._saved_line_clicked)
        self.list.saved_changed.connect(self._sync_tabs)
        column.insertWidget(1, self._build_tabs())
        body.addWidget(self.list, 1)
        self.rail = SettingsRail(self)
        self.rail.setFixedWidth(0)
        self.rail.hide()
        body.addWidget(self.rail)
        self.body = body
        column.addLayout(body, 1)
        self._editor_slot = QVBoxLayout()
        self._editor_slot.setContentsMargins(PAD, 0, PAD, 0)
        self._editor_slot.setSpacing(0)
        self.save_strip: SaveStripWidget | None = None
        self._session_epoch = 0
        self.list.on_save_strip = self.open_save_strip_for_line
        self.list.on_drag_select = self.open_save_strip_for_selection
        column.addLayout(self._editor_slot)
        self.foot = QLabel(self)
        self.foot.setObjectName("transcript_window.foot")
        self.foot.setProperty("foot", True)
        self.foot.setWordWrap(True)  # narrow, the longest foot takes two lines
        self.foot.setContentsMargins(PAD, 4, PAD, 6)
        column.addWidget(self.foot)

        self.pill = LivePill(self.list)
        self.pill.setObjectName("transcript_window.back_to_live")
        self.pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pill.clicked.connect(self.go_live)
        self.pill.setToolTip(live_tip(""))
        self._live_text = ""
        self._live_short = ""
        """Back to live's words without the count, for a narrow window."""
        self.pill.hide()
        self.notice = QLabel(self.list)
        self.notice.setObjectName("transcript_window.notice")
        self.notice.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.notice.hide()

        self.resize(720, 520)
        self.show_label(label, False)
        self._sync_strip()
        self.refresh()
        if self._defer_secondary_controls:
            QTimer.singleShot(
                SECONDARY_CONTROLS_DELAY_MS, self, self._build_secondary_controls
            )

    def _build_tabs(self) -> QWidget:
        tabs, self.transcript_tab, self.saved_tab = self._transcript_tabs(
            self._show_tab
        )
        self._sync_tabs()
        return tabs

    def _sync_tabs(self) -> None:
        count = sum(
            saved_key(line) in self.list._saved_occurrences
            for line in self.transcript.lines
        )
        self.saved_tab.setText(self._saved_tab_text(count))
        self.transcript_tab.setChecked(not self.list.saved_only)
        self.saved_tab.setChecked(self.list.saved_only)
        if self._saved_tab_return is not None:
            self._navigation_keys = self._saved_line_keys()
            self._sync_saved_marks()
            self._sync_saved_position()

    def _saved_line_keys(self) -> tuple[int, ...]:
        return tuple(
            line.key
            for line in self.transcript.all_lines
            if saved_key(line) in self.list._saved_occurrences
        )

    def _show_tab(self, saved: bool) -> None:
        if saved:
            self._close_line_navigation()
        self.list.show_saved(saved)
        self._sync_tabs()
        self.refresh()

    def _saved_line_clicked(self, key: int) -> None:
        if not self.list.saved_only:
            return
        self._build_secondary_controls()
        place = (self.transcript.scroll.anchor, self.search.text())
        if self.show_saved_line(key, self._saved_line_keys()):
            self._return_to = None
            self._saved_tab_return = place

    def _build_line_navigation(self) -> QWidget:
        """The controls shown while a saved occurrence is being inspected."""
        bar = QWidget(self)
        bar.setObjectName("transcript_window.line_navigation")
        row = Flow(bar, spacing=6)
        row.setContentsMargins(12, 4, 12, 4)
        self.line_back = QPushButton(_tr("Back"), bar)
        self.line_previous = QPushButton(_tr("Previous saved line"), bar)
        self.line_next = QPushButton(_tr("Next saved line"), bar)
        self.line_find = QPushButton(_tr("Find"), bar)
        self.search.installEventFilter(self)
        self._sync_find()
        self.line_count = QLabel(bar)
        self.line_count.setObjectName("transcript_window.saved_position")
        for button in (self.line_back, self.line_previous, self.line_next):
            row.addWidget(button)
        row.addWidget(self.line_count)
        row.addWidget(self.line_find)
        self.line_previous.clicked.connect(lambda: self._step_saved(-1))
        self.line_next.clicked.connect(lambda: self._step_saved(1))
        self.line_find.clicked.connect(self._focus_search)
        self.line_back.clicked.connect(self._back_to_words)
        bar.hide()
        self.line_navigation = bar
        return bar

    def _ensure_line_navigation(self) -> None:
        """Build the normally hidden saved-line controls on their first use."""
        if self.line_navigation is not None:
            return
        self._build_secondary_controls()
        self._column.insertWidget(1, self._build_line_navigation())

    def _sync_find(self) -> None:
        """Wrapping Search, or hiding its window, still leaves a field to use."""
        self.line_find.setVisible(self.search.isHidden())

    def show_saved_line(
        self, key: int, saved_keys: Sequence[int], *, row_id: str = "", offset: int = 0
    ) -> bool:
        """Open and tint a live line, retaining the exact Words viewport place."""
        if not self.show_line(key):
            return False
        self._ensure_line_navigation()
        available = {line.key for line in self.transcript.all_lines}
        self._navigation_keys = tuple(sorted(available.intersection(saved_keys)))
        self._return_to = (row_id, offset)
        assert self.line_navigation is not None
        self.line_navigation.show()
        self.list.inspecting_saved_line = True
        self._column.activate()
        self.list.show_line(key, anchor=SAVED_LINE_ANCHOR.value)
        self._sync_saved_marks()
        self._sync_saved_position()
        return True

    def _step_saved(self, amount: int) -> bool:
        current = self.list.focused_line
        if current is None:
            return False
        if self.line_navigation is not None and not self.line_navigation.isHidden():
            if not self._navigation_keys:
                return False
            at = bisect.bisect_left(self._navigation_keys, current)
            if amount > 0 and (
                at == len(self._navigation_keys) or self._navigation_keys[at] != current
            ):
                at -= 1
            key = self._navigation_keys[(at + amount) % len(self._navigation_keys)]
            if self.transcript.search_pattern is not None and all(
                line.key != key for line in self.transcript.lines
            ):
                self.search.clear()
            shown = self.list.show_line(key, anchor=SAVED_LINE_ANCHOR.value)
            self._sync_saved_position()
            return shown

        lines = self.transcript.lines
        at = bisect.bisect_left(lines, current, key=lambda line: line.key)
        if amount > 0 and (at == len(lines) or lines[at].key != current):
            at -= 1
        learner = self.list.learner
        saved: dict[tuple[Vocabulary, str], set[int]] = {}
        for offset in range(1, len(lines) + 1):
            line = lines[(at + amount * offset) % len(lines)]
            if saved_key(line) in self.list._saved_occurrences:
                return self.show_line(line.key)
            reference = self.list.line_for(line.caption_id)
            if learner is None or reference is None:
                continue
            utterance = original_utterance(line)
            if utterance is None:
                continue
            vocabulary = learner.of(utterance[1]).vocabulary
            session = (vocabulary, reference.session_id)
            if session not in saved:
                saved[session] = set(
                    vocabulary.saved_sentence_lines(reference.session_id)
                )
            if reference.line_number in saved[session]:
                return self.show_line(line.key)
        return False

    def _sync_saved_marks(self) -> None:
        """Expose saved positions to the scrollbar and accessibility tools."""
        keys = (
            {line.key: i for i, line in enumerate(self.transcript.all_lines)}
            if self._navigation_keys or self.transcript.search_pattern is not None
            else {}
        )
        positions = tuple(keys[key] for key in self._navigation_keys if key in keys)
        hits = (
            tuple(keys[line.key] for line in self.transcript.lines)
            if self.transcript.search_pattern is not None
            else ()
        )
        self.list.bar.set_marks(positions, hits, len(keys))
        self.list.bar.setAccessibleDescription(
            _tr("Saved line marks: {count}").format(count=len(positions))
        )

    def _sync_saved_position(self) -> None:
        key = self.list.focused_line
        keys = self._navigation_keys
        self.line_count.setText(
            _tr("{position} of {total} saved").format(
                position=keys.index(key) + 1, total=len(keys)
            )
            if key is not None and key in keys
            else ""
        )
        self.line_previous.setEnabled(bool(keys))
        self.line_next.setEnabled(bool(keys))

    def _back_to_words(self) -> None:
        external, saved_tab = self._return_to, self._saved_tab_return
        self._close_line_navigation()
        if external is not None:
            self.back_wanted.emit(*external)
        elif saved_tab is not None:
            anchor, query = saved_tab
            self.search.setText(query)
            self._show_tab(True)
            self.transcript.scroll.anchor = anchor
            self.refresh()
            self.list.setFocus()

    def _close_line_navigation(self) -> None:
        if self.line_navigation is not None and not self.line_navigation.isHidden():
            self.line_navigation.hide()
            self._navigation_keys = ()
            self._return_to = None
            self._saved_tab_return = None
            self.list.inspecting_saved_line = False
            self.list.update()
            self._sync_saved_marks()

    def show_line(self, key: int) -> bool:
        """Show one live-session caption at the top of the transcript."""
        if self.list.saved_only:
            self.list.show_saved(False)
            self._sync_tabs()
        if not self.list.show_line(key):
            return False
        self._close_line_navigation()
        self.list.setFocus()
        return True

    def show_caption(self, caption_id: CaptionId) -> bool:
        """Show the line with this caption identity as `show_line` shows a key."""
        keys = {line.caption_id: line.key for line in self.transcript.lines}
        key = keys.get(caption_id)
        return key is not None and self.show_line(key)

    # -- the app strip --------------------------------------------------------------

    def _tool(
        self,
        name: str,
        text: str,
        tip: str = "",
        *,
        chip: bool = False,
        icon: bool = False,
    ) -> QToolButton:
        button = QToolButton(self)
        button.setObjectName(f"transcript_window.{name}")
        button.setText(text)
        button.setToolTip(tip or text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setProperty("kind", "ghost" if chip else ("icon" if icon else "quiet"))
        button.setProperty("chip", chip)
        button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.buttons[name] = button
        return button

    def _build_strip(self) -> QWidget:
        strip = QWidget(self)
        strip.setObjectName("transcript_window.strip")
        column = QVBoxLayout(strip)
        column.setContentsMargins(12, 8, 12, 8)
        column.setSpacing(6)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        column.addLayout(row)
        self._strip_column = column
        self._strip_row = row
        self._search_holder = QWidget(strip)
        self._search_holder_row = QHBoxLayout(self._search_holder)
        self._search_holder_row.setContentsMargins(0, 0, 0, 0)
        self._search_holder_row.setSpacing(0)
        self._search_holder.hide()
        column.addWidget(self._search_holder)
        self._strip_spacer: QSpacerItem | None = None
        self._search_wrapped = False
        self._attach_action: QAction | None = None
        self.buttons: dict[str, QToolButton] = {}
        self._copied_shown = QTimer(self)  # Copy all's "✓ Copied", a moment
        self._copied_shown.setSingleShot(True)
        self._copied_shown.timeout.connect(self._copied_done)
        self.tag = _AppTag(strip)
        row.addWidget(self.tag)
        self.attach = self._tool("attach", _tr("Pop out"), _tr("Pop out transcript"))
        self.attach.clicked.connect(self.attach_wanted)
        row.addWidget(self.attach)
        language = self._tool("language", "", chip=True)
        language.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        language.clicked.connect(self._show_language_menu)
        row.addWidget(language)
        smaller = self._tool(
            "smaller", "A-", hotkeys_here(_tr("Smaller text (Ctrl+wheel)")), icon=True
        )
        smaller.clicked.connect(lambda: self.step_text(-1))
        row.addWidget(smaller)
        bigger = self._tool(
            "bigger", "A+", hotkeys_here(_tr("Bigger text (Ctrl+wheel)")), icon=True
        )
        bigger.clicked.connect(lambda: self.step_text(1))
        row.addWidget(bigger)
        self.links_button = word_links_button(strip, "transcript_window.links")
        self.links_button.setChecked(self._links.is_on)
        self.links_button.clicked.connect(self._toggle_links)
        self.buttons["links"] = self.links_button
        row.addWidget(self.links_button)
        if not self._defer_secondary_controls:
            self._build_secondary_controls()
        return strip

    def _toggle_links(self, on: bool) -> None:
        updated = self._links.toggle(bool(on))
        self.list.set_look(updated)
        self.refresh()
        self.links_wanted.emit(bool(on))

    def follow_look(self, look: CaptionLook) -> None:
        """Follow the caption setting for word links, readings, and tone."""
        self._links.sync(look)
        with QSignalBlocker(self.links_button):
            self.links_button.setChecked(self._links.is_on)
        self.list.set_look(look)
        self.refresh()

    def _ensure_language_menu(self) -> dict[str, QAction]:
        """Build the language menu once, importing its choices on first use."""
        if not self._language_actions:
            from polyglotic_desktop.ui_next.transcript_menus import build_language_menu

            self._language_actions = build_language_menu(
                self.buttons["language"],
                self.language_wanted.emit,
                self.translate_into,
            )
        return self._language_actions

    def _show_language_menu(self) -> None:
        self._ensure_language_menu()
        self.buttons["language"].showMenu()

    @property
    def language_actions(self) -> dict[str, QAction]:
        return self._ensure_language_menu()

    def _focus_search(self) -> None:
        """Build deferred header controls on demand and focus Find."""
        self._build_secondary_controls()
        self.search.show()
        self.search.setFocus()

    def _build_secondary_controls(self) -> None:
        """Add actions not needed to paint the transcript's first frame."""
        if "copy" in self.buttons:
            return
        row = self._strip_row
        self.search = QLineEdit(self)
        self.search.setObjectName("transcript_window.search")
        self.search.setPlaceholderText(_tr("Search the transcript"))
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName(_tr("Search the transcript"))
        clear = self.search.findChild(QToolButton)
        if clear is not None:  # the field's own x: named, and reached by Tab
            clear.setAccessibleName(_tr("Clear the search"))
            clear.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.search.setMinimumWidth(90)
        self.search.textChanged.connect(self.set_search)
        row.addWidget(self.search, 1)
        copy = self._tool("copy", _tr("Copy all"))
        copy.clicked.connect(self._copy_all_clicked)
        row.addWidget(copy)
        save = self._tool(
            "save",
            _tr("Save transcript as…"),
            _tr("Save the finished captions as text, subtitles (SRT) or CSV"),
        )
        save.clicked.connect(self.save_as)
        row.addWidget(save)
        more = self._tool("more", "…", _tr("Copy all, Save transcript as…"), icon=True)
        more.setAccessibleName(_tr("More: Copy all, Save transcript as…"))
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._more_menu_ready = False
        more.hide()
        row.addWidget(more)
        settings = self._tool("settings", "⚙ " + _tr("Settings"), _tr("Settings"))
        settings.setAccessibleName(_tr("Settings"))
        settings.setCheckable(True)
        settings.setChecked(self._rail_showing())
        settings.clicked.connect(self.toggle_rail)
        row.addWidget(settings)
        self.search.show()
        settings.show()
        self._fold()

    def mount_editor(self, editor: QWidget) -> None:
        self._editor_slot.addWidget(editor)

    def open_save_strip_for_line(self, line: Line) -> "SaveStripWidget | None":
        from polyglotic_desktop.ui_next.save_strip_hosts import (
            open_transcript_window_strip,
        )

        return open_transcript_window_strip(self, line_key=line.key)

    def open_save_strip_for_selection(
        self, start_key: int, start_char: int, end_key: int, end_char: int
    ) -> "SaveStripWidget | None":
        from polyglotic_desktop.ui_next.save_strip_hosts import (
            open_transcript_window_strip,
        )

        return open_transcript_window_strip(
            self, char_selection=(start_key, start_char, end_key, end_char)
        )

    def close_save_strip(self) -> None:
        strip = self.save_strip
        if strip is not None and isValid(strip):
            strip.close_strip()
        self.save_strip = None

    def closeEvent(self, event: QCloseEvent) -> None:
        self.close_save_strip()
        if self.list.editing is not None:
            self.list.editing.close_editor()
        if self.live_player is not None:
            self.live_player.stop()
        active = self._workspace.currentWidget()
        if active is not None and active is not self._live_view:
            active.close()
        super().closeEvent(event)

    def poll_recording(self) -> None:
        key, read = self.recording_key(), self.read_recording
        if key != self._live_recording:
            self._clear_recording()
            self._live_recording = key
        if not self.isVisible() or self.isMinimized() or self._recording_read.busy:
            return
        if key is None or read is None:
            self._recording_poll.stop()
            return
        self._recording_poll.start()
        self._recording_read.start(key, lambda: read(key))

    def _show_recording(self, key: str, audio: "RecordedSession | None") -> None:
        self._recording_read.busy = False
        if key != self.recording_key():
            self.poll_recording()
            return
        if audio is None:
            self._clear_recording()
        if audio is None or not self.isVisible():
            return
        if self._update_audio is not None:
            self._update_audio(audio)
        elif self.make_playback is not None:
            player, self._update_audio = self.make_playback(audio)
            self.live_player = player
            player.playing_position.connect(self._playing_recording)
            self._column.insertWidget(self._column.count() - 1, player)
            player.show()

    def _clear_recording(self) -> None:
        if self.live_player is not None:
            self.go_live()
            self.live_player.hide()
            self._column.removeWidget(self.live_player)
            self.live_player.deleteLater()
            self.live_player = None
            self._update_audio = None

    def _playing_recording(self, position: int | None) -> None:
        if position is None:
            self.recording_position(None)
            return
        if not self._reviewing_recording:
            self._reviewing_recording = True
            self.refresh()
        self.recording_position(position)

    def show_recorded(self, session: "SessionPage") -> None:
        """Keep the existing Attach control and host while replaying."""
        index = self._strip_row.indexOf(self.attach)
        self._strip_row.removeWidget(self.attach)
        session.setParent(self._workspace, Qt.WindowType.Widget)
        self._workspace.addWidget(session)
        session.navigation.addWidget(self.attach)

        def return_to_live() -> None:
            session.navigation.removeWidget(self.attach)
            self._strip_row.insertWidget(index, self.attach)
            self._workspace.setCurrentWidget(self._live_view)
            self._workspace.removeWidget(session)
            self.attach.show()

        session.closed.connect(return_to_live)
        self._workspace.setCurrentWidget(session)
        self.attach.show()

    def show_attached(self, attached: bool) -> None:
        """Show the action that changes the transcript's window mode."""
        text = _tr("Pop out") if attached else _tr("Attach")
        tip = _tr("Pop out transcript") if attached else _tr("Attach transcript")
        self.attach.setText(text)
        self.attach.setToolTip(tip)
        if self._attach_action is not None:
            self._attach_action.setText(text)
        self._fold()

    def _sync_strip(self) -> None:
        """The strip shows the caption window's language."""
        code = self.translate_into
        chip = self.buttons["language"]
        chip.setText(f"{code.upper() if code else _tr('Original only')} ▾")
        chip.setToolTip(
            in_sentence(_tr("Translate into: {language}"), language=language_name(code))
            if code
            else _tr("Original only - no translation")
        )
        action = self._language_actions.get(code)
        if action is not None:
            action.setChecked(True)
        settings = self.buttons.get("settings")
        if settings is not None:
            settings.setChecked(self._rail_showing())
        self._fold()

    def _widget_min_width(self, widget: QWidget) -> int:
        """Minimum horizontal width `widget` requires in `_strip_row`."""
        policy = widget.sizePolicy().horizontalPolicy()
        if policy in (QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum):
            return max(widget.minimumWidth(), widget.sizeHint().width())
        return max(widget.minimumWidth(), widget.minimumSizeHint().width())

    def _strip_row_min_width(self, widgets: Sequence[QWidget], extra: int = 0) -> int:
        margins = self._strip_column.contentsMargins()
        spacing = self._strip_row.spacing()
        return (
            margins.left()
            + margins.right()
            + spacing * max(0, len(widgets) - 1)
            + sum(self._widget_min_width(widget) for widget in widgets)
            + extra
        )

    def _unfolded_strip_width(self) -> int:
        """Minimum width needed with Copy, Save and full Settings visible."""
        settings = self.buttons["settings"]
        full = "⚙ " + _tr("Settings")
        extra = 0
        if settings.text() != full:
            metrics = settings.fontMetrics()
            extra = max(
                0,
                metrics.horizontalAdvance(full)
                - metrics.horizontalAdvance(settings.text()),
            )
        widgets: tuple[QWidget, ...] = (
            self.tag,
            self.attach,
            self.buttons["language"],
            self.buttons["smaller"],
            self.buttons["bigger"],
            self.buttons["links"],
            self.search,
            self.buttons["copy"],
            self.buttons["save"],
            settings,
        )
        return self._strip_row_min_width(widgets, extra=extra)

    def _ensure_more_menu(self) -> None:
        if self._more_menu_ready:
            return
        more = self.buttons["more"]
        menu = QMenu(more)
        self._attach_action = menu.addAction(
            self.attach.text(), self.attach_wanted.emit
        )
        self._attach_action.setVisible(False)
        menu.addAction(_tr("Copy all"), self._copy_all_chosen)
        menu.addAction(_tr("Save transcript as…"), self.save_as)
        more.setMenu(menu)
        self._more_menu_ready = True

    def _set_search_wrapped(self, wrapped: bool) -> None:
        if wrapped == self._search_wrapped:
            return
        if wrapped:
            at = self._strip_row.indexOf(self.search)
            self._strip_row.removeWidget(self.search)
            spacer = QSpacerItem(
                0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
            )
            self._strip_row.insertItem(at, spacer)
            self._strip_spacer = spacer
            self._search_holder_row.addWidget(self.search)
            self._search_holder.show()
        else:
            self._search_holder_row.removeWidget(self.search)
            self._search_holder.hide()
            if self._strip_spacer is not None:
                at = self._strip_row.indexOf(self._strip_spacer)
                self._strip_row.removeItem(self._strip_spacer)
                self._strip_spacer = None
            else:
                at = self._strip_row.indexOf(self.buttons["links"]) + 1
            self._strip_row.insertWidget(at, self.search, 1)
        self._search_wrapped = wrapped

    def _fold(self) -> None:
        """Copy all and Save as… on the strip, or folded into "…" - and
        Settings its gear alone - with Search wrapping to a second row (and
        Pop out folding into "…") if a long translation still needs room."""
        if "more" not in self.buttons:
            return
        width = self.width()
        narrow = width < max(style.px(FOLD_BELOW), self._unfolded_strip_width())
        if narrow:
            self._ensure_more_menu()
        settings_text = "⚙" if narrow else "⚙ " + _tr("Settings")
        self.buttons["copy"].setVisible(not narrow)
        self.buttons["save"].setVisible(not narrow)
        self.buttons["more"].setVisible(narrow)
        if self.buttons["settings"].text() != settings_text:
            self.buttons["settings"].setText(settings_text)
        wrap_search = False
        fold_attach = False
        if narrow:
            folded_row: list[QWidget] = [
                self.tag,
                self.attach,
                self.buttons["language"],
                self.buttons["smaller"],
                self.buttons["bigger"],
                self.buttons["links"],
                self.search,
                self.buttons["more"],
                self.buttons["settings"],
            ]
            wrap_search = self._strip_row_min_width(folded_row) > width
            if wrap_search:
                top_row = [w for w in folded_row if w is not self.search]
                fold_attach = (
                    self._strip_row_min_width(top_row, extra=self._strip_row.spacing())
                    > width
                )
        self._set_search_wrapped(wrap_search)
        self.attach.setVisible(not fold_attach)
        if self._attach_action is not None:
            self._attach_action.setVisible(fold_attach)

    # -- what it shows ----------------------------------------------------------------

    def show_label(self, label: SourceLabel, show_mic: bool) -> None:
        """The app's label (name and colour), and whether its caption
        window shows my speech."""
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
        """Its caption window's choices and the session's, as they are now."""
        self.show_label(label, show_mic)
        self.translate_into = translate_into
        if you != self.list.you:
            self.list.you = you
            self.list.update()
        self._sync_strip()
        self.refresh()

    def set_notice(self, notice: Notice | None) -> None:
        """The session's state over the list's top (Paused, Reconnecting, ...)."""
        self.notice_shown = notice
        if notice is None:
            self.notice.hide()
        else:
            self.notice.setText(notice_text(notice, None))
            self.notice.adjustSize()
            self.notice.show()
        self._place_overlays()

    def set_theme(self, theme: style.Theme) -> None:
        """The window theme changed: dressed and painted in it."""
        if theme == self.theme:
            return
        self.theme, self.colors = theme, TranscriptColors.of(theme)
        self.setStyleSheet(stylesheet(theme))
        self.tag.show_label(self.label, self.tag.mic, self.colors.text)

    def restyle(self) -> None:
        """At the text size now (Windows' changed while it ran): dressed
        again, its minimum and the rail at it, the strip folded to fit."""
        self.setStyleSheet(stylesheet(self.theme))
        self._keep_minimum()
        self.tag.restyle()
        if self.rail.width() > 0:
            self.rail.setFixedWidth(style.px(RAIL_WIDTH))
        self.notice.adjustSize()  # measured again, at the text size now
        self.pill.adjustSize()  # (placed by the resize)
        self.resizeEvent(QResizeEvent(self.size(), self.size()))
        self.list.update()

    def close_save_strip_for_reset(self) -> None:
        """Advance session epoch and close any open Save Strip / editor before reset."""
        self._session_epoch += 1
        self.close_save_strip()
        if self.list.editing is not None:
            self.list.editing.close_editor()

    def reset_transcript(self, transcript: Transcript) -> None:
        """Swap in a fresh session ``Transcript`` and clear stale view state."""
        self.close_save_strip_for_reset()
        self.transcript = transcript
        self.list.transcript = transcript
        search = getattr(self, "search", None)
        if search is not None and isValid(search):
            with QSignalBlocker(search):
                search.clear()
        self.transcript.search("")
        self._close_line_navigation()
        self.list.reset_view()
        self._sync_saved_marks()
        self._sync_tabs()
        self.refresh()

    def refresh(self) -> None:
        """After the transcript changed: the foot, Back to live, a repaint."""
        foot = self.transcript.foot()
        if foot.searching:
            text = _trn("%Ln match(es)", foot.count)
            if foot.heard_match or foot.edited_match:
                from polyglotic_desktop.ui_next.transcript_editing import match_label

                text += " · " + match_label(
                    heard=foot.heard_match, edited=foot.edited_match
                )
            if foot.earlier:  # the list's lines are searched, not the earlier
                text += " " + _trn("in the newest %Ln line(s)", foot.listed)
        elif not foot.count:
            text = ""  # the list says "Nothing yet - ..."
        elif foot.earlier:  # more kept than listed: say where they are (137)
            text = _tr(
                "the newest {n} of {total} lines · all in Copy all and Save"
            ).format(
                n=QLocale().toString(foot.count),
                total=QLocale().toString(foot.count + foot.earlier),
            )
        else:
            text = _trn("%Ln line(s)", foot.count)
        if foot.count:
            text += " · " + (
                _tr("following") if foot.following else _tr("scrolled back")
            )
        if foot.count and not foot.searching and not self.kept:
            text += " · " + _tr("not kept after you quit")
        if text != self.foot.text():
            self.foot.setText(text)
        if foot.following and not self._reviewing_recording:
            self.pill.hide()
        else:
            self._live_text = (
                _tr("Back to live · {n} new").format(n=foot.new)
                if foot.new
                else _tr("Back to live")
            )
            self._live_short = _tr("Back to live")
            self._fit_live_pill()
            self.pill.adjustSize()
            self.pill.show()
        self._place_overlays()
        self.list.changed()

    def _place_overlays(self) -> None:
        width = self.list.width() - self.list.bar.width()
        if self.pill.isVisible():
            self._fit_live_pill()
            self.pill.adjustSize()
            self.pill.move(
                (width - self.pill.width()) // 2,
                self.list.height() - self.pill.height() - 10,
            )
        if self.notice.isVisible():
            self.notice.move((width - self.notice.width()) // 2, 6)

    # -- the learner's choices ----------------------------------------------------------

    def set_search(self, query: str) -> None:
        with spans.span("transcript.search"):
            self.transcript.search(query)
            self._sync_saved_marks()
            self.refresh()

    def set_text_size(self, size: float) -> None:
        """This transcript's own text size: live, the window keeps its size."""
        with spans.span("transcript.text_size"):
            self.transcript.set_text_size(size)
            if self.transcript.text_size == self.choices.text_size:
                return
            self.choices = replace(self.choices, text_size=self.transcript.text_size)
            self.refresh()
        self.changed.emit()

    def step_text(self, steps: int) -> None:
        self.set_text_size(stepped(self.transcript.text_size, steps))

    def go_live(self) -> None:
        if self.live_player is not None:
            self.live_player.stop()
        if self.list.said_now:
            self.list.said_now = {}
        if self._reviewing_recording:
            self._reviewing_recording = False
            self.list.focused_line = None
        self.transcript.go_live()
        self.refresh()

    def set_live_keys(self, keys: str) -> None:
        """Cache Back to live's OS-written key for its pill and tip."""
        self.pill.set_key(keys)
        self.pill.setToolTip(live_tip(keys))
        self._fit_live_pill()

    def _fit_live_pill(self) -> None:
        width = self.list.width() - self.list.bar.width() - 12
        self.pill.setText(self._live_text, self._live_short)
        self.pill.fit(width)

    # -- the rail -------------------------------------------------------------------------

    def _rail_showing(self) -> bool:
        return self.popover_open or (
            rail_inline(self.width(), style.text_scale()) and self.choices.rail_open
        )

    def toggle_rail(self) -> None:
        """Settings: the rail slides in or out - or, narrower than 700 px,
        opens as a popover over the list."""
        with spans.span("transcript.rail"):
            if rail_inline(self.width(), style.text_scale()):
                self.choices = replace(
                    self.choices, rail_open=not self.choices.rail_open
                )
                self._show_rail(self.choices.rail_open, self.animate)
                self.changed.emit()
            elif self.popover_open:
                self.close_popover()
            else:
                self._open_popover()
            self._sync_strip()

    def _show_rail(self, shown: bool, animate: bool) -> None:
        """The rail beside the list, or not; sliding, if `animate`."""
        if self.popover_open:
            self.close_popover()
        if shown:
            self._fill_rail()
        self._slide.stop()
        target = style.px(RAIL_WIDTH) if shown else 0
        if shown:
            self.rail.show()
        if not animate:
            self._rail_width(target)
            self._slid()
            return
        self._slide.setStartValue(self.rail.width() if self.rail.isVisible() else 0)
        self._slide.setEndValue(target)
        self._slide.start()

    def _fill_rail(self) -> None:
        """Every panel not made yet, now: the rail is opening."""
        while self._makers:
            self._make_panel()

    def _make_panel(self) -> None:
        with spans.span("transcript.rail_panel"):
            panel = self._makers.pop(0)()
            self.rail.add_panel(panel)
            panel.ensurePolished()  # dressed now, not when the rail opens

    def _prepare_rail(self) -> None:
        """One step of making the rail ready, then the next on the next turn
        of the event loop: each panel made, the rail laid out at the size it
        opens at, then its first screenful drawn once out of sight. No one
        slot does it all (a fresh process's first Look panel reads the
        system's fonts), and the first click on Settings only shows it."""
        self._preparing = False
        if self._makers:
            self._make_panel()
        elif self._predrawn < 2:
            self._predraw_rail()
        else:
            return
        if self._makers or self._predrawn < 2:
            self._preparing = True
            QTimer.singleShot(0, self, self._prepare_rail)

    def _predraw_rail(self) -> None:
        """The rail sized as it will open and laid out (the first call), then
        its first screenful drawn once, unseen (the second): its words
        wrapped at the width they'll show at, its glyphs ready. A hidden
        rail takes no room beside the list, whatever its width."""
        if not self.rail.panels or self.rail.isVisible():
            self._predrawn = 2
            return
        column = self.rail.widget()
        if column is None:
            self._predrawn = 2
            return
        if self._predrawn == 0:
            with spans.span("transcript.rail_layout"):
                self.rail.ensurePolished()
                self.rail.setFixedWidth(style.px(RAIL_WIDTH))
                self.rail.resize(style.px(RAIL_WIDTH), max(1, self.list.height()))
                QApplication.sendEvent(
                    self.rail, QResizeEvent(self.rail.size(), QSize())
                )  # the scroll area places its viewport and column now
                layout = column.layout()
                if layout is not None:
                    layout.activate()
        else:
            with spans.span("transcript.rail_predraw"):
                shown = min(column.height(), max(1, self.list.height()))
                column.grab(QRect(0, 0, column.width(), shown))
        self._predrawn += 1

    def _rail_width(self, width: object) -> None:
        self.rail.setFixedWidth(int(width))  # type: ignore[call-overload]

    def _slid(self) -> None:
        if self.rail.width() == 0:
            self.rail.hide()

    def _open_popover(self) -> None:
        """The rail over the list's right, under the strip: the same widget,
        taken out of the row beside the list - never given another parent,
        which would dress its panels afresh."""
        self._slide.stop()
        self._fill_rail()
        self.body.removeWidget(self.rail)
        self.rail.setFixedWidth(style.px(RAIL_WIDTH))
        self.popover_open = True
        self._place_popover()
        self.rail.show()
        self.rail.raise_()
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)  # a press elsewhere closes it

    def _place_popover(self) -> None:
        column = self.rail.widget()
        wanted = column.sizeHint().height() if column is not None else 0
        height = min(self.list.height(), max(200, wanted))
        width = style.px(RAIL_WIDTH)
        self.rail.setGeometry(self.width() - width, self.list.y(), width, height)

    def close_popover(self) -> None:
        """The popover closed; the rail back beside the list, hidden."""
        if not self.popover_open:
            return
        self.popover_open = False
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self.rail.hide()
        self.rail.setFixedWidth(0)
        self.body.addWidget(self.rail)
        self._sync_strip()

    def _in_rail(self, widget: QObject) -> bool:
        """`widget` is the rail or inside it - a list one of its choices
        drops down included."""
        found: QObject | None = widget
        while found is not None:
            if found is self.rail:
                return True
            found = found.parent()
        return False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent)
            and self.line_navigation is not None
            and watched is self.search
        ):
            self._sync_find()
        if (
            self.popover_open
            and event.type() == QEvent.Type.MouseButtonPress
            and not self._in_rail(watched)
            and watched is not self.buttons.get("settings")
        ):
            self.close_popover()
        return False

    def _back_by_key(self) -> bool:
        if self.line_navigation is None or not self.line_navigation.isVisible():
            return False
        self._back_to_words()
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._workspace.currentWidget() is not self._live_view:
            # A replayed session (`show_recorded`) has its own Find and keys;
            # the live view's hidden controls never take them (HQ 2841).
            super().keyPressEvent(event)
            return
        if event.key() == Qt.Key.Key_Escape and self.popover_open:
            self.close_popover()
            return
        search = getattr(self, "search", None)
        if (
            event.key() == Qt.Key.Key_Escape
            and search is not None
            and search.hasFocus()
            and search.text()
        ):  # Esc in the search clears it: every line again (polyglotic-hq 133)
            search.clear()
            return
        window_action = self._local_keys.window_action(self, event)
        if window_action is WindowAction.FIND:
            self._focus_search()
            event.accept()
            return
        typing = isinstance(QApplication.focusWidget(), TYPING)
        if window_action is WindowAction.BACK and self._back_by_key():
            event.accept()
            return
        if not typing and event.text() in ("[", "]"):
            self._step_saved(-1 if event.text() == "[" else 1)
            event.accept()
            return
        if (
            event.matches(QKeySequence.StandardKey.Copy)
            and not event.isAutoRepeat()
            and not typing
            and self.list.copy_by_key()
        ):
            event.accept()
            return
        super().keyPressEvent(event)

    # -- copy and save -------------------------------------------------------------------

    def _export(self, captions: list[Caption], kind: str) -> str:
        languages = self.transcript.languages()
        seconds = self.transcript.seconds()
        names = {str(code): shown_name(str(code)) for code in languages}
        you = self.list.you.name
        if kind == "srt":
            return as_srt(captions, languages, self.transcript.started_at, seconds)
        # the times the list shows: this PC's (the exports' own default is
        # UTC, as stored)
        zone = self.list.zone or datetime.now().astimezone().tzinfo
        if kind == "csv":
            # its "source" column names the app - or "You" - on every row: it
            # was always empty, so two apps' saved files couldn't be told
            # apart (polyglotic-hq 184, 203; 062's #86 put it there)
            sources = {
                caption.source_id: you if caption.by_you else self.label.name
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

    def text(self) -> str:
        """What Copy all copies: the whole session's lines (or, searching,
        the matches shown), as text."""
        return self._export(self.transcript.captions_kept(), "text")

    def copy_all(self) -> None:
        QGuiApplication.clipboard().setText(self.text())

    def _copy_all_clicked(self) -> None:
        """Copy all on the strip: copied, and the button says "✓ Copied" for
        a moment, as the lookup card's Copy does (polyglotic-hq 333, 360) -
        never narrower meanwhile, so the strip doesn't shift under the mouse."""
        self.copy_all()
        button = self.buttons["copy"]
        button.setMinimumWidth(button.sizeHint().width())
        button.setText(f"✓ {copied()}")
        self._copied_shown.start(COPIED_MS)

    def _copy_all_chosen(self) -> None:
        """Copy all in "…": copied, and "Copied" by the mouse (the menu has
        closed)."""
        self.copy_all()
        say_copied(QCursor.pos(), self)

    def _copied_done(self) -> None:
        button = self.buttons["copy"]
        button.setText(_tr("Copy all"))
        button.setMinimumWidth(0)

    def _copy_line(self, key: int, part: str = "both") -> None:
        """Copy the line's text, with optional original-only or translation-only copies."""
        line = next((ln for ln in self.transcript.lines if ln.key == key), None)
        if line is None:
            return
        captions = self.transcript.captions.captions_of([line])
        languages = self.transcript.languages()
        seconds = self.transcript.seconds()
        rows = []
        for caption in captions:
            if part != "translation":
                rows.append(caption.original)
            if part != "said":
                rows.append(translation_text(caption, languages, seconds))
        text = "\n".join(filter(None, rows))
        if text:
            QGuiApplication.clipboard().setText(text)
            say_copied(QCursor.pos(), self)

    def save_as(self) -> bool:
        """Save transcript as...: Windows' save dialog, opening in the folder
        saved to last or Documents - never the install folder an update
        replaces (polyglotic-hq 244) - and the transcript written where it
        says, or a message saying why it couldn't be. True if it was saved
        (Quit's question goes on then: polyglotic-hq 334)."""
        return self._save_document(
            self.save_folder,
            self.save_to,
            _tr("Text (*.txt);;Subtitles (*.srt);;Spreadsheet (*.csv)"),
        )

    def save_to(self, path: Path) -> None:
        """The transcript - the whole session's, or as searched - saved to
        `path`: text, SRT or CSV by its extension."""
        suffix = path.suffix.lower()
        kind = {".srt": "srt", ".csv": "csv"}.get(suffix, "text")
        content = self._export(self.transcript.captions_kept(), kind)
        # CSV with a byte-order mark, so Excel reads it as UTF-8
        encoding = "utf-8-sig" if kind == "csv" else "utf-8"
        path.write_text(content, encoding=encoding, newline="")

    # -- events ---------------------------------------------------------------------------

    def keep_to(self, area: Rect) -> None:
        """On the work area `area`: its minimum kept to it (`_keep_minimum`)."""
        self._area = area
        self._keep_minimum()

    def _keep_minimum(self) -> None:
        """Its minimum at the text size now (MIN_SIZE times it), but never
        more than MOST_OF_AREA of its work area: at a large text size on a
        small screen the minimum was taller than the screen, and the window
        opened at it - arrows on every edge, none moving (polyglotic-hq
        586, as the main window's)."""
        width, height = style.px(MIN_SIZE.width), style.px(MIN_SIZE.height)
        if self._area is not None:
            width = min(width, round(self._area.width * MOST_OF_AREA))
            height = min(height, round(self._area.height * MOST_OF_AREA))
        self.setMinimumSize(width, height)

    def resizeEvent(self, event: QResizeEvent) -> None:
        if (
            self.isVisible()
            and self.parentWidget() is None
            and not self.isMaximized()
            and not self.isMinimized()
        ):
            size = (self.width(), self.height())
            if size != self.choices.size:  # opened at it next time (586)
                self.choices = replace(self.choices, size=size)
                self.changed.emit()
        self._fold()
        inline = rail_inline(self.width(), style.text_scale())
        if self.popover_open:
            if inline:
                self.close_popover()
            else:
                self._place_popover()
        if not inline and not self.popover_open and self.rail.isVisible():
            self._slide.stop()
            self._rail_width(0)
            self.rail.hide()
        elif inline and self.choices.rail_open and not self.rail.isVisible():
            self._show_rail(True, animate=False)
        self._sync_strip()
        self._place_overlays()

    def hideEvent(self, event: QHideEvent) -> None:
        self._recording_poll.stop()
        self.close_popover()

    def showEvent(self, event: QShowEvent) -> None:
        self.poll_recording()
        if rail_inline(self.width(), style.text_scale()) and self.choices.rail_open:
            self._show_rail(True, animate=False)
        elif self._makers and not self._preparing:
            self._preparing = True
            QTimer.singleShot(0, self, self._prepare_rail)
        self._fold()
        self.refresh()
