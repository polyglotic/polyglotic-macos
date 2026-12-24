"""Manage live transcripts, their windows and side panels.

Transcripts follow their caption windows; preferences share the settings file.
Never log caption text.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from polyglotic_desktop.app.settings import SettingsSection
from polyglotic_desktop.core.learning.vocabulary import Changed
from polyglotic_desktop.core.listening.captions import CaptionKind, CaptionUpdate
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ports.history import LineRef, SessionIndex, SessionLine
from polyglotic_desktop.ports.settings import SettingsStore
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.above_all import (
    ScreenWorkArea,
    screen_work_areas,
    to_rect,
)
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.panels import LanguagesPanel
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.side_panels import SidePanels
from polyglotic_desktop.ui_next.views.caption_window import Notice
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.views.panels import (
    LanguagesView,
    LookView,
    WindowLanguage,
    WindowLanguageView,
)
from polyglotic_desktop.ui_next.views.placement import Rect, Size, area_for
from polyglotic_desktop.ui_next.views.sentences import SavedKey
from polyglotic_desktop.ui_next.views.transcript import (
    DEFAULT_SIZE,
    GAP,
    STORED_KEY,
    StoredTranscripts,
    Transcript,
    TranscriptChoices,
    TranscriptEdit,
    beside,
    clear_of,
)

if TYPE_CHECKING:
    from typing import Any

    from polyglotic_desktop.app.transcript_player import RecordedSession, TimedLine
    from polyglotic_desktop.core.collections import CollectionStore
    from polyglotic_desktop.ports.speaker import ClipSpeaker, Sounding
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback
    from polyglotic_desktop.ui_next.side_panel import SidePanel
    from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
    from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
    from polyglotic_desktop.ui_next.views.word_actions import WordActions

    _LivePlayer = tuple[SessionPlayback, Callable[[RecordedSession], None]]

_YOU_COLOUR = "#7c9cff"
SAVE_AFTER_MS = 400
ATTACHED_KEY, FREE_PLACES_KEY = "transcript_attached", "transcript_free_places"
DOCK_GAP_PX = GAP  # gap between caption and transcript in logical pixels (0-24)


class SessionPanels(Protocol):
    """The views the session's panels bind to (`main.Panels`)."""

    @property
    def languages(self) -> LanguagesView: ...

    @property
    def look(self) -> LookView: ...


def _tr(text: str) -> str:
    return QApplication.translate("Transcripts", text)


def _area_for(near: Rect | None, areas: list[Rect]) -> Rect:
    found = area_for(near, areas) if near is not None else None
    return found or (areas[0] if areas else Rect(0, 0, 1920, 1040))


def _align_frame(shown: TranscriptWindow, x: int, y: int) -> None:
    frame = shown.frameGeometry()
    shown.move(shown.x() + x - frame.x(), shown.y() + y - frame.y())


class _RecordingFollower:
    """Highlight the currently spoken word (and linked translation) in a transcript."""

    def __init__(self, owner: Transcripts, shown: TranscriptWindow) -> None:
        self._owner, self._shown = owner, shown
        self._cached: (
            tuple[str, SessionLine, TimedLine | None, Line | None, int] | None
        ) = None

    def _clear(self) -> None:
        self._cached = None
        if self._shown.list.said_now:
            self._shown.list.said_now = {}
            self._shown.list.update()

    def follow(self, position: int | None) -> None:
        owner, shown = self._owner, self._shown
        archive, session = owner._recordings, owner._recording_session(shown)
        if position is None or archive is None or session is None:
            return self._clear() if position is None else None
        from polyglotic_desktop.app.transcript_player import current_word

        cached = self._cached
        if (
            cached is not None
            and cached[0] == session
            and cached[4] == shown.transcript.revision
            and cached[1].start_ms is not None
            and cached[1].end_ms is not None
            and cached[1].start_ms <= position < cached[1].end_ms
        ):
            _, row, timed, line, _ = cached
        else:
            number = archive.timed_line_at(session, position)
            if number is None:
                return self._clear()
            ref = LineRef(session, number)
            found_row = owner._open_recorded_row(ref)
            if found_row is None:
                self._cached = None
                return
            row = found_row
            from polyglotic_desktop.ui_next.archive_presentation import _timed_line

            timed = _timed_line(row)
            line = next(
                (
                    i
                    for i in shown.list.lines
                    if owner.windows.line_for(i.caption_id) == ref
                ),
                None,
            )
            self._cached = (session, row, timed, line, shown.transcript.revision)
            if line is not None:
                shown.list.show_line(line.key)
        if line is None or not line.rows:
            return
        edited = (
            shown.list.editing is not None and line.caption_id in shown.transcript.edits
        )
        if timed is not None and not edited:
            match = current_word((timed,), position)
            span = match.span if match is not None else None
        else:
            text = line.rows[0].text
            span = (0, len(text)) if text else None
        from polyglotic_desktop.ui_next.line_karaoke import karaoke_words_for_line
        from polyglotic_desktop.ui_next.views.sentence_links import word_links_active

        words = karaoke_words_for_line(
            line, span, links_active=word_links_active(shown.local_view.look)
        )
        if words != shown.list.said_now:
            shown.list.said_now = words
            shown.list.update()


class Transcripts(QObject):
    opened = Signal()
    """A transcript window was opened or brought forward."""
    links_wanted = Signal(bool)
    """Word links toggled in a transcript window or side panel."""
    line_edited = Signal(object)

    def __init__(
        self,
        windows: CaptionWindows,
        store: SettingsStore | None,
        learner: Learner | None = None,
        areas: Callable[[], list[Rect]] | None = None,
        screens: Callable[[], list[ScreenWorkArea]] | None = None,
        parent: QObject | None = None,
        clock: Callable[[], datetime] | None = None,
        save_folder: SaveFolder | None = None,
        finished_caption: Callable[[CaptionUpdate], None] | None = None,
        kept: bool = True,
        edit_line: Callable[[LineRef, tuple[str, str] | None], None] | None = None,
    ) -> None:
        self._clock, self._finished_caption, self._persist_line_edit = (
            clock,
            finished_caption,
            edit_line,
        )
        self._line_edits: dict[SavedKey, TranscriptEdit] = {}
        self.kept = kept
        super().__init__(parent)
        self.windows, self.learner = windows, learner
        self.save_folder = save_folder or SaveFolder(store)
        self.theme = style.current()
        self.panels: SessionPanels | None = None
        self._own: dict[str, WindowLanguageView] = {}
        self.paused = False
        self.notice: Notice | None = None
        self.transcripts: dict[str, Transcript] = {}
        self._labels: dict[str, SourceLabel] = {}
        self.shown: dict[str, TranscriptWindow] = {}
        self._closed_windows: set[str] = set()
        self._had_windows = self._session_ended = False
        self.live_keys = ""
        self.say_it: SelectionReading | None = None
        self.line_speaker: LineSpeaker | None = None
        self._word_actions: WordActions | None = None
        self.collections: CollectionStore | None = None
        self._recording_sessions: dict[SourceId, str] = {}
        self._recordings: SessionIndex | None = None
        self._read_recording: (
            Callable[[str, SourceId], RecordedSession | None] | None
        ) = None
        self._make_playback: Callable[[RecordedSession], _LivePlayer] | None = None
        if areas is not None and screens is not None:
            raise ValueError("supply areas or screens, not both")
        self._screens = screens or (
            (lambda: [ScreenWorkArea(area) for area in areas()])
            if areas is not None
            else screen_work_areas
        )
        self._settings = SettingsSection(store)
        self.attached = self._settings.values.get(ATTACHED_KEY) is True
        self._anchors: dict[QObject, set[str]] = {}
        raw_places = self._settings.values.get(FREE_PLACES_KEY, {})
        self._free_places: dict[str, tuple[int, int, int, int]] = (
            {
                k: (v[0], v[1], v[2], v[3])
                for k, v in raw_places.items()
                if isinstance(k, str)
                and isinstance(v, list)
                and len(v) == 4
                and all(isinstance(i, int) for i in v)
            }
            if isinstance(raw_places, dict)
            else {}
        )
        self.stored = StoredTranscripts.from_stored(self._settings.values)
        self.menu = QMenu(_tr("Transcript"))
        self.menu.setObjectName("transcripts.menu")
        self._menu_names: list[tuple[str, str]] | None = None
        self._save = QTimer(self, singleShot=True, interval=SAVE_AFTER_MS)
        self._save.timeout.connect(self.save_now)
        windows.languages_changed.connect(self.follow)
        windows.labels_changed.connect(self.follow)
        windows.look_changed.connect(self._follow_look)
        windows.joined_changed.connect(self._joined_changed)
        self.side_panels = SidePanels(self, self._settings)
        self.follow()

    def _each(
        self,
        window_fn: Callable[[TranscriptWindow], object],
        panel_fn: Callable[[SidePanel], object],
    ) -> None:
        for shown in self.shown.values():
            window_fn(shown)
        for panel in self.side_panels.shown.values():
            panel_fn(panel)

    def wire_canvas(self, canvas: CaptionLineCanvas[Any]) -> None:
        """Bind shared history, vocabulary, editing, and word-action hooks to a canvas."""
        canvas.line_for = lambda caption_id: self.windows.line_for(caption_id)
        canvas.archive_row_for = self._archive_row_for
        canvas.sentence_vocabulary = lambda language, save: (
            self.windows.sentence_vocabulary(language, save)
        )
        if canvas.editing is not None:
            canvas.editing.persist = self._persist_edit
            canvas.editing.changed = self._line_edit_changed
        canvas.word_actions = self.word_actions

    @property
    def word_actions(self) -> WordActions | None:
        return self._word_actions

    @word_actions.setter
    def word_actions(self, actions: WordActions | None) -> None:
        self._word_actions = actions
        self._each(
            lambda w: setattr(w.list, "word_actions", actions),
            lambda p: setattr(p.canvas, "word_actions", actions),
        )

    # -- in step with the caption windows ---------------------------------------------

    def _you(self) -> SourceLabel:
        mic = self.windows.mic
        found = self.windows.labels.get(mic) if mic else None
        return found or SourceLabel(self.windows.you, _YOU_COLOUR)

    def _joined_changed(self, _joined: bool) -> None:
        """Move open attached transcripts to the joined window (or back)."""
        self.side_panels.follow()
        if not self.attached:
            return
        for key, shown in self.shown.items():
            self._place(key, shown)
            if key not in self._closed_windows:
                shown.show()

    def set_kept(self, kept: bool) -> None:
        """Update what open transcript footers say about this session."""
        self.kept = kept
        for shown in self.shown.values():
            shown.kept = kept
            shown.refresh()

    def _clear_for_new_session(self) -> None:
        """Drop stale transcripts, strips, edits, and side-panel state from an ended session."""
        from shiboken6 import isValid

        self.windows.saved_occurrences.reset_session()
        for shown in self.shown.values():
            if isValid(shown):
                shown.close_save_strip_for_reset()
        self.side_panels.reset_session()
        self._line_edits = {}
        self.transcripts.clear()

    def reset_session(self) -> None:
        """Start fresh live transcripts for a new listening session."""
        self._session_ended = False
        self._clear_for_new_session()
        self.follow()

    def follow(self) -> None:
        """Keep each captioned app's transcript in step; close removed ones."""
        windows = self.windows
        if not windows.windows:
            if self._had_windows:
                self._session_ended = True
        else:
            if self._session_ended:
                self._session_ended = False
                self._clear_for_new_session()
            self._had_windows = True
        for key, window in windows.windows.items():
            self._labels[key] = window.label
            choices = window.choices
            target = choices.target
            second = windows.second_languages.get(target) if target else None
            found = self.transcripts.get(key)
            if found is None or found.source != window.source:
                found = self.transcripts[key] = Transcript(
                    window.source,
                    target,
                    second=second,
                    mic=windows.mic,
                    show_mic=choices.show_mic,
                    text_size=self._choices(key).text_size,
                    clock=self._clock,
                )
                found.edits = self._line_edits
            found.set_language(target, second)
            found.set_settle_after(windows.settle_after)
            found.set_show_mic(choices.show_mic)
            own = self._own.get(key)
            if own is not None:
                own.follow(self._window_language(key))
            shown = self.shown.get(key)
            if shown is not None:
                if shown.transcript is not found:
                    shown.reset_transcript(found)
                shown.follow(
                    window.label,
                    choices.translate_into,
                    choices.show_mic,
                    self._you(),
                )
        for key in [k for k in self.shown if k not in windows.windows]:
            self._close(key)
        self._fill_menu()
        self.side_panels.follow()

    def _fill_menu(self) -> None:
        """The tray's Transcript menu: an entry per app captioned."""
        names = [(k, w.label.name) for k, w in self.windows.windows.items()]
        if names == self._menu_names:
            return
        self._menu_names = names
        self.menu.clear()
        for key, name in names:
            self.menu.addAction(style.button_text(name), partial(self.show, key))
        self.menu.setEnabled(bool(names))

    def _choices(self, key: str) -> TranscriptChoices:
        return self.stored.by_key.get(key) or TranscriptChoices()

    def _persist_edit(self, ref: LineRef, values: tuple[str, str] | None) -> None:
        if self._persist_line_edit is not None:
            self._persist_line_edit(ref, values)
        self.line_edited.emit(ref)

    def apply_archive_edit(self, ref: LineRef, values: tuple[str, str] | None) -> None:
        self.side_panels.apply_archive_edit(ref, values)

    def _line_edit_changed(self) -> None:
        for transcript in self.transcripts.values():
            transcript.edits_changed()
        for shown in self.shown.values():
            shown.list.anchor = shown.list.head = None
            shown.refresh()
        for panel in self.side_panels.shown.values():
            panel.canvas.anchor = panel.canvas.head = None
            panel.refresh()

    # -- captions ---------------------------------------------------------------------

    def apply(self, update: CaptionUpdate) -> None:
        """Route a caption update on the UI thread to matching transcripts."""
        with spans.span("transcripts.apply"):
            if (
                update.kind is CaptionKind.FINISHED
                and self._finished_caption is not None
            ):
                # The subscriber only enqueues; history storage never runs here.
                self._finished_caption(update)
            changed = False
            for key in self.windows.windows:
                found = self.transcripts.get(key)
                if found is not None and found.apply(update):
                    changed = True
                    shown = self.shown.get(key)
                    if shown is not None and shown.isVisible():
                        shown.refresh()
            if changed:
                for panel in self.side_panels.shown.values():
                    panel.refresh_soon()

    # -- the session's ----------------------------------------------------------------

    def set_live_keys(self, keys: str) -> None:
        """Update Back to live's hotkey label on every transcript view."""
        self.live_keys = keys
        self._each(lambda w: w.set_live_keys(keys), lambda p: p.set_live_keys(keys))

    def go_live(self) -> None:
        """Jump every open transcript back to its newest line."""
        self._each(lambda w: w.go_live(), lambda p: p.go_live())

    def is_open(self, key: str) -> bool:
        """True if app `key`'s transcript window is visible and not minimised."""
        shown = self.shown.get(key)
        return shown is not None and shown.isVisible() and not shown.isMinimized()

    def _follow_look(self) -> None:
        """Sync transcript views with caption window display settings."""
        look = self.windows.look
        for shown in self.shown.values():
            shown.follow_look(look)
        for host, panel in self.side_panels.shown.items():
            if (host_look := self.side_panels.host_look(host)) != panel.lifecycle.look:
                panel.follow_look(host_look)

    def _links_wanted(self, on: bool) -> None:
        self.links_wanted.emit(bool(on))

    def dictionary_ready(self) -> None:
        """Re-scan existing lines once dictionary word-split data is loaded."""
        self._each(lambda w: w.list.dictionary_ready(), lambda p: p.dictionary_ready())
        self.learning_changed(Changed.SAVED_WORDS.value)

    def learning_changed(self, what: str) -> None:
        """Learning changed: saved words' colours drawn again."""
        self._each(
            lambda w: w.list.learning_changed(what),
            lambda p: p.learning_changed(what),
        )

    def set_theme(self, theme: style.Theme) -> None:
        self.theme = theme
        self._each(lambda w: w.set_theme(theme), lambda p: p.set_theme(theme))

    def restyle(self) -> None:
        """Windows' text size changed while they were open."""
        self._each(lambda w: w.restyle(), lambda p: p.set_theme(self.theme))

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self._show_notice()

    def set_connection(self, notice: Notice | None) -> None:
        self.notice = notice
        self._show_notice()

    def _notice(self) -> Notice | None:
        """Paused takes precedence over connection notices."""
        return Notice.PAUSED if self.paused else self.notice

    def _show_notice(self) -> None:
        for shown in self.shown.values():
            shown.set_notice(self._notice())

    # -- the windows -------------------------------------------------------------------

    def toggle(self, key: str) -> None:
        shown = self.shown.get(key)
        visible = shown is not None and shown.isVisible() and not shown.isMinimized()
        # The caption button always uses a normal, taskbar-minimizable window.
        if self.attached:
            self._set_attachment(False)
        if visible and shown is not None:
            shown.showMinimized()
        else:
            self.show(key)

    def show(self, key: str, line: CaptionId | None = None) -> None:
        """Open app `key`'s transcript window beside its caption window, or raise it."""
        found = self.transcripts.get(key)
        window = self.windows.windows.get(key)
        if found is None or window is None:
            return
        self._closed_windows.discard(key)
        with spans.span("transcripts.show"):
            shown = self.shown.get(key)
            opened_now = shown is None
            if shown is None:
                shown = self.shown[key] = self._open(key, found)
            shown.follow(
                window.label,
                window.choices.translate_into,
                window.choices.show_mic,
                self._you(),
            )
            # Must precede native-window creation so attached companions don't steal focus.
            opening_attached = self.attached and self._anchor(key) is not None
            shown.setAttribute(
                Qt.WidgetAttribute.WA_ShowWithoutActivating, opening_attached
            )
            # Create the native handle before mapping to avoid hide/remap flicker.
            shown.winId()
            self._place(key, shown)
            shown.installEventFilter(self)
            shown.showNormal() if shown.isMinimized() else shown.show()
            if line is not None:
                shown.show_caption(line)
            # Newly mapped windows are already raised; avoid redundant WM round-trips.
            if not opened_now:
                shown.raise_()
                shown.activateWindow()
        self.opened.emit()

    def _open(self, key: str, found: Transcript) -> TranscriptWindow:
        """Defer showing the window until its attachment is set."""
        from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow

        window = self.windows.windows.get(key)
        shown = TranscriptWindow(
            key,
            found,
            self._label(key),
            self._choices(key),
            self.theme,
            self.learner,
            self._you(),
            self.windows.card,
            self._panels(key) if window is not None else [],
            self.save_folder,
            self.kept,
            self.windows.look,
            defer_secondary_controls=True,
            saved_occurrences=self.windows.saved_occurrences,
            local_keys=self.windows.local_keys,
        )
        self.wire_canvas(shown.list)
        shown.collections = self.collections  # type: ignore[attr-defined]
        shown.set_live_keys(self.live_keys)
        shown.recording_key = lambda: self._recording_session(shown)
        if (read := self._read_recording) is not None:
            shown.read_recording = lambda session: read(session, found.source)
        shown.make_playback = self._make_playback
        shown.recording_position = _RecordingFollower(self, shown).follow
        shown.list.line_speaker = self.line_speaker
        shown.list.recorded_listen = partial(self._recorded_listen, shown)
        shown.list.has_recorded_line = partial(self._has_recorded_line, shown)
        # Beside its caption window, or the joined window hosting its column.
        anchor: QWidget | None = self.windows.joined_window or window
        near = (
            Rect(
                (corner := anchor.mapToGlobal(QPoint(0, 0))).x(),
                corner.y(),
                anchor.width(),
                anchor.height(),
            )
            if anchor is not None
            else None
        )
        areas = self._work_areas()
        area = _area_for(near, areas)
        left = self._choices(key).size
        size = (
            Size(*left)
            if left is not None
            else Size(style.px(DEFAULT_SIZE.width), style.px(DEFAULT_SIZE.height))
        )
        shown.keep_to(area)
        taken = [to_rect(w.geometry()) for w in self.shown.values() if w.isVisible()]
        place = clear_of(
            beside(
                near if anchor is not None and anchor.isVisible() else None, size, area
            ),
            taken,
            area,
        )
        shown.setGeometry(place.x, place.y, place.width, place.height)
        shown.changed.connect(lambda: self._changed(shown))
        shown.attach_wanted.connect(lambda: self._toggle_attachment(key))
        shown.language_wanted.connect(lambda code: self._language(key, code))
        shown.links_wanted.connect(self._links_wanted)
        shown.set_notice(self._notice())
        shown.list._state.set_tone(self.windows.look)
        shown.list.use_say_it(self.say_it)
        return shown

    def _open_recorded_row(
        self, ref: LineRef, *, ignore_errors: bool = False
    ) -> SessionLine | None:
        if self._recordings is None:
            return None
        try:
            rows = self._recordings.open_at(ref.session_id, ref.line_number, limit=1)
        except Exception:
            if not ignore_errors:
                raise
            return None
        return rows[0] if rows and rows[0].number == ref.line_number else None

    def _archive_row_for(self, ref: LineRef) -> SessionLine | None:
        return self._open_recorded_row(
            ref, ignore_errors=True
        ) or self.windows.archive_row_for(ref)

    def _recorded_row(self, shown: TranscriptWindow, line: Line) -> SessionLine | None:
        if line.live or line.source != shown.transcript.source:
            return None
        ref = self.windows.line_for(line.caption_id)
        if ref is None or ref.session_id != self._recording_session(shown):
            return None
        return self._open_recorded_row(ref)

    def _with_recorded_row(
        self,
        shown: TranscriptWindow,
        line: Line,
        fn: Callable[[SessionPlayback, SessionLine], bool],
    ) -> bool:
        player = shown.live_player
        row = self._recorded_row(shown, line) if player is not None else None
        return player is not None and row is not None and fn(player, row)

    def _has_recorded_line(self, shown: TranscriptWindow, line: Line) -> bool:
        return self._with_recorded_row(
            shown, line, lambda p, r: p.covers(r.start_ms, r.end_ms)
        )

    def _recorded_listen(self, shown: TranscriptWindow, line: Line) -> bool:
        return self._with_recorded_row(
            shown, line, lambda p, r: p.play_sentence(r, self.line_speaker)
        )

    def use_live_recordings(
        self,
        archive: SessionIndex,
        read: Callable[[str, SourceId], RecordedSession | None],
        speaker: ClipSpeaker,
        sounding: Sounding,
        *,
        bind_volume: Callable[[SessionPlayback], None] | None = None,
    ) -> None:
        def make_playback(audio: RecordedSession) -> _LivePlayer:
            from polyglotic_desktop.ui_next.transcript_window import live_playback

            return live_playback(audio, speaker, sounding, bind_volume=bind_volume)

        self._recordings, self._read_recording = archive, read
        self._make_playback = make_playback
        self.side_panels.sync_recordings()

    def _poll_sources(self, sources: tuple[SourceId, ...]) -> None:
        for shown in self.shown.values():
            if shown.transcript.source in sources:
                shown.poll_recording()
        self.side_panels.poll_recordings()

    def recording_started(self, source: SourceId, session: str | None) -> None:
        if session is None:
            self._recording_sessions.pop(source, None)
        else:
            self._recording_sessions[source] = session
        self._poll_sources((source,))

    def clear_recordings(self) -> None:
        """Drop every active recording association across transcripts and panels."""
        if not self._recording_sessions:
            return
        sources = tuple(self._recording_sessions)
        self._recording_sessions.clear()
        self._poll_sources(sources)

    def _recording_session(self, shown: TranscriptWindow) -> str | None:
        return self._recording_sessions.get(shown.transcript.source)

    def _anchor(self, key: str) -> QWidget | None:
        joined = self.windows.joined_window
        return (
            joined
            if joined is not None and joined.isVisible()
            else self.windows.windows.get(key)
        )

    def _work_areas(self) -> list[Rect]:
        """Screen work areas converted once into Qt's logical coordinates."""
        return [screen.logical_geometry() for screen in self._screens()]

    def _detach_to_free_place(
        self,
        key: str,
        shown: TranscriptWindow,
        areas: list[Rect],
        *,
        fallback_area: Rect | None = None,
    ) -> None:
        self._forget_anchor(key)
        was_attached = shown.parentWidget() is not None
        if was_attached:
            shown.setParent(None, Qt.WindowType.Window)
        if fallback_area is None:
            area = area_for(
                Rect(shown.x(), shown.y(), shown.width(), shown.height()), areas
            )
            if area is not None:
                shown.keep_to(area)
            # An independent transcript activates normally when it appears.
            shown.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        shown.show_attached(False)
        place = self._free_places.get(key)
        if place is not None:
            self._restore_free_place(shown, place)
        elif fallback_area is not None:
            shown.move(
                fallback_area.x + (fallback_area.width - shown.width()) // 2,
                fallback_area.y + (fallback_area.height - shown.height()) // 2,
            )
        elif was_attached:
            preferred = shown.choices.size or (
                style.px(DEFAULT_SIZE.width),
                style.px(DEFAULT_SIZE.height),
            )
            shown.resize(*preferred)
        if fallback_area is not None:
            self._remember_free_place(shown)

    def _place(self, key: str, shown: TranscriptWindow) -> None:
        """Attach beside the caption on its screen, or restore a free window."""
        anchor, areas = self._anchor(key), self._work_areas()
        if not self.attached or anchor is None:
            return self._detach_to_free_place(key, shown, areas)
        anchor_frame = anchor.frameGeometry()
        caption = to_rect(anchor_frame)
        area = _area_for(caption, areas)
        width = min(shown.width(), area.width)
        right, left = caption.right + DOCK_GAP_PX, caption.x - DOCK_GAP_PX - width
        on_right = right + width <= area.right
        x = right if on_right else left if left >= area.x else None
        if x is None:
            return self._detach_to_free_place(key, shown, areas, fallback_area=area)
        self._forget_anchor(key)
        if shown.parentWidget() is not anchor:
            shown.setParent(anchor, Qt.WindowType.Window)
        # Avoid stealing focus from the video or game behind a non-activating caption.
        shown.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        shown.setGeometry(x, caption.y, width, caption.height)
        transcript_frame = shown.frameGeometry()
        frame_x = x if on_right else caption.x - DOCK_GAP_PX - transcript_frame.width()
        _align_frame(shown, frame_x, anchor_frame.top())
        attached_height = max(
            1, shown.height() + anchor_frame.height() - transcript_frame.height()
        )
        shown.setMinimumHeight(attached_height)
        shown.resize(shown.width(), attached_height)
        shown.show_attached(True)
        keys = self._anchors.setdefault(anchor, set())
        keys.add(key)
        if len(keys) == 1:
            anchor.installEventFilter(self)
            if (hidden := getattr(anchor, "hidden", None)) is not None:
                hidden.connect(lambda a=anchor: self._anchor_hidden(a))

    def _forget_anchor(self, key: str) -> None:
        """Remove `key` from an old owner's event bookkeeping."""
        for anchor, keys in list(self._anchors.items()):
            if key not in keys:
                continue
            keys.discard(key)
            if not keys:
                anchor.removeEventFilter(self)
                del self._anchors[anchor]

    def _anchor_hidden(self, anchor: QObject) -> None:
        """Hide every transcript still attached to a caption that hid."""
        if not self.attached:
            return
        for key in self._anchors.get(anchor, set()):
            shown = self.shown.get(key)
            if shown is not None and shown.parentWidget() is anchor:
                shown.hide()

    def _toggle_attachment(self, key: str) -> None:
        shown = self.shown[key]
        self._set_attachment(shown.parentWidget() is None)

    def _set_attachment(self, attached: bool) -> None:
        self.attached = attached
        for shown_key, open_window in self.shown.items():
            visible = open_window.isVisible()
            self._place(shown_key, open_window)
            if visible:
                open_window.show()
        self._save.start()

    def _remember_free_place(self, shown: TranscriptWindow) -> None:
        """Remember the learner's actual independent frame rectangle."""
        if shown.parentWidget() is not None or shown.isMinimized():
            return
        g = shown.frameGeometry()
        self._free_places[shown.key] = (g.x(), g.y(), g.width(), g.height())
        self._save.start()

    @staticmethod
    def _restore_free_place(
        shown: TranscriptWindow, place: tuple[int, int, int, int]
    ) -> None:
        """Restore a stored frame rectangle despite platform decorations."""
        x, y, width, height = place
        shown.setGeometry(x, y, width, height)
        frame = shown.frameGeometry()
        shown.resize(
            shown.width() + width - frame.width(),
            shown.height() + height - frame.height(),
        )
        _align_frame(shown, x, y)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        tx = next((s for s in self.shown.values() if s is watched), None)
        if tx is not None:
            if kind == QEvent.Type.Close:
                self._closed_windows.add(tx.key)
            elif kind in (QEvent.Type.Move, QEvent.Type.Resize):
                self._remember_free_place(tx)
            return super().eventFilter(watched, event)
        if self.attached and (keys := list(self._anchors.get(watched, ()))):
            if kind in (QEvent.Type.Move, QEvent.Type.Resize):
                for key in keys:
                    if (s := self.shown.get(key)) is None or not s.isVisible():
                        continue
                    self._place(key, s)
                    s.show()
                    QTimer.singleShot(
                        0, s, partial(self._settle_attached, key, s, watched)
                    )
            elif kind in (QEvent.Type.Hide, QEvent.Type.Close):
                for key in keys:
                    if (
                        s := self.shown.get(key)
                    ) is not None and s.parentWidget() is watched:
                        s.hide()
        return super().eventFilter(watched, event)

    def _settle_attached(
        self, key: str, shown: TranscriptWindow, anchor: QObject
    ) -> None:
        if self.attached and shown.isVisible() and shown.parentWidget() is anchor:
            self._place(key, shown)
            shown.show()

    def use_say_it(self, reading: SelectionReading) -> None:
        self.say_it = reading
        for shown in self.shown.values():
            shown.list.use_say_it(reading)

    def _language(self, key: str, code: str) -> None:
        """A transcript's language is its caption window's: set there."""
        window = self.windows.windows.get(key)
        if window is not None:
            window.set_language(code)  # its window says so: `follow`

    def _panels(self, key: str) -> list[Callable[[], QWidget]]:
        """Combine the session's language settings with this window's choices."""
        views = self.panels
        if views is None:
            return []
        own = self._own.get(key)
        if own is None:
            own = self._own[key] = WindowLanguageView(
                self._window_language(key), partial(self._own_changed, key)
            )
        return [
            partial(LanguagesPanel, views.languages, own),
        ]

    def _window_language(self, key: str) -> WindowLanguage:
        window = self.windows.windows.get(key)
        if window is None:
            return self._own[key].value
        choices = window.choices
        return WindowLanguage(
            window.label.name, choices.translate_into, choices.show_mic
        )

    def _own_changed(self, key: str, value: WindowLanguage) -> None:
        """Forward 'This window' language choices to the owning caption window."""
        window = self.windows.windows.get(key)
        if window is not None:
            window.set_language(value.translate_into)
            window.set_show_mic(value.show_mic)

    def _changed(self, shown: TranscriptWindow) -> None:
        self.stored.by_key[shown.key] = shown.choices
        self._save.start()

    def _close(self, key: str) -> None:
        self._own.pop(key, None)
        self._closed_windows.discard(key)
        shown = self.shown.pop(key)
        self._forget_anchor(key)
        shown.removeEventFilter(self)
        shown.close()
        shown.deleteLater()

    def _label(self, key: str) -> SourceLabel:
        """App `key`'s label: its caption window's, or as it last was."""
        window = self.windows.windows.get(key)
        if window is not None:
            return window.label
        return self._labels.get(key) or SourceLabel(key, _YOU_COLOUR)

    def save_now(self) -> None:
        self._save.stop()
        self._settings.save(
            lambda: {
                ATTACHED_KEY: self.attached,
                FREE_PLACES_KEY: {
                    key: list(place) for key, place in self._free_places.items()
                },
                STORED_KEY: self.stored.to_stored(),
            }
        )

    def close(self) -> None:
        self.side_panels.close()
        if self._save.isActive():
            self.save_now()
        for key in list(self.shown):
            self._close(key)
