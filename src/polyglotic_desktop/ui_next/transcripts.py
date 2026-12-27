"""Manage live transcripts and their docked side panels.

Transcripts follow their caption windows; preferences share the settings file.
Never log caption text.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMenu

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
from polyglotic_desktop.ui_next.kit.above_all import ScreenWorkArea, screen_work_areas
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.side_panels import SidePanels
from polyglotic_desktop.ui_next.views.caption_window import Notice
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.views.panels import LanguagesView, LookView
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.sentences import SavedKey
from polyglotic_desktop.ui_next.views.transcript import (
    STORED_KEY,
    StoredTranscripts,
    Transcript,
    TranscriptChoices,
    TranscriptEdit,
)

if TYPE_CHECKING:
    from typing import Any

    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.core.collections import CollectionStore
    from polyglotic_desktop.ports.speaker import ClipSpeaker, Sounding
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback
    from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
    from polyglotic_desktop.ui_next.views.word_actions import WordActions

    _LivePlayer = tuple[SessionPlayback, Callable[[RecordedSession], None]]

_YOU_COLOUR = "#7c9cff"
SAVE_AFTER_MS = 400


class SessionPanels(Protocol):
    """The views the session's panels bind to (`main.Panels`)."""

    @property
    def languages(self) -> LanguagesView: ...

    @property
    def look(self) -> LookView: ...


def _tr(text: str) -> str:
    return QApplication.translate("Transcripts", text)


class Transcripts(QObject):
    opened = Signal()
    """A live transcript view was opened or brought forward."""
    links_wanted = Signal(bool)
    """Word links toggled in a side panel."""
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
        self.paused = False
        self.notice: Notice | None = None
        self.transcripts: dict[str, Transcript] = {}
        self._labels: dict[str, SourceLabel] = {}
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

    def wire_canvas(self, canvas: CaptionLineCanvas[Any]) -> None:
        """Bind shared history, vocabulary, editing, and word-action hooks to a canvas."""
        canvas.set_timestamp_mode(self.windows.timestamp_mode)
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
        for panel in self.side_panels.shown.values():
            panel.canvas.word_actions = actions

    # -- in step with the caption windows ---------------------------------------------

    def _you(self) -> SourceLabel:
        mic = self.windows.mic
        found = self.windows.labels.get(mic) if mic else None
        return found or SourceLabel(self.windows.you, _YOU_COLOUR)

    def _joined_changed(self, _joined: bool) -> None:
        """Keep open side panels synced when caption windows join or separate."""
        self.side_panels.follow()

    def set_kept(self, kept: bool) -> None:
        """Update whether this session is being kept in History."""
        self.kept = kept

    def set_timestamp_mode(self, mode: str) -> None:
        """Propagate caption timestamp mode to every open side panel."""
        for panel in self.side_panels.shown.values():
            panel.canvas.set_timestamp_mode(mode)

    def _clear_for_new_session(self) -> None:
        """Drop stale transcripts, edits, and side-panel state from an ended session."""
        self.windows.saved_occurrences.reset_session()
        self.side_panels.reset_session()
        self._line_edits = {}
        self.transcripts.clear()

    def reset_session(self) -> None:
        """Start fresh live transcripts for a new listening session."""
        self._session_ended = False
        self._clear_for_new_session()
        self.follow()

    def follow(self) -> None:
        """Keep each captioned app's live transcript model and side panel in step."""
        windows = self.windows
        self.set_timestamp_mode(windows.timestamp_mode)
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
            if changed:
                for panel in self.side_panels.shown.values():
                    panel.refresh_soon()

    # -- shared controls --------------------------------------------------------------

    def set_live_keys(self, keys: str) -> None:
        """Update Back to live's hotkey label on every side panel."""
        self.live_keys = keys
        for panel in self.side_panels.shown.values():
            panel.set_live_keys(keys)

    def go_live(self) -> None:
        """Jump every open side panel back to its newest line."""
        for panel in self.side_panels.shown.values():
            panel.go_live()

    def is_open(self, key: str) -> bool:
        """True if app `key`'s live transcript view is visible."""
        return self.side_panels.is_open(key)

    def _follow_look(self) -> None:
        """Sync side panels with caption window display settings."""
        self.set_timestamp_mode(self.windows.timestamp_mode)
        for host, panel in self.side_panels.shown.items():
            if (host_look := self.side_panels.host_look(host)) != panel.lifecycle.look:
                panel.follow_look(host_look)

    def _links_wanted(self, on: bool) -> None:
        self.links_wanted.emit(bool(on))

    def dictionary_ready(self) -> None:
        """Re-scan existing lines once dictionary word-split data is loaded."""
        for panel in self.side_panels.shown.values():
            panel.dictionary_ready()
        self.learning_changed(Changed.SAVED_WORDS.value)

    def learning_changed(self, what: str) -> None:
        """Learning changed: saved words' colours drawn again."""
        for panel in self.side_panels.shown.values():
            panel.learning_changed(what)

    def set_theme(self, theme: style.Theme) -> None:
        self.theme = theme
        for panel in self.side_panels.shown.values():
            panel.set_theme(theme)

    def restyle(self) -> None:
        """Windows' text size changed while they were open."""
        for panel in self.side_panels.shown.values():
            panel.set_theme(self.theme)

    def set_paused(self, paused: bool) -> None:
        self.paused = paused

    def set_connection(self, notice: Notice | None) -> None:
        self.notice = notice

    def _notice(self) -> Notice | None:
        """Paused takes precedence over connection notices."""
        return Notice.PAUSED if self.paused else self.notice

    # -- routing to SidePanel / SessionPage -------------------------------------------

    def toggle(self, key: str) -> None:
        """Toggle app `key`'s docked live SidePanel."""
        self.side_panels.toggle(key)

    def show(self, key: str, line: CaptionId | None = None) -> None:
        """Open app `key`'s live SidePanel (and jump to `line` if provided)."""
        if key not in self.transcripts or key not in self.windows.windows:
            return
        with spans.span("transcripts.show"):
            self.side_panels.show(key, line)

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
            from polyglotic_desktop.ui_next.session_parts.shell import live_playback

            return live_playback(audio, speaker, sounding, bind_volume=bind_volume)

        self._recordings, self._read_recording = archive, read
        self._make_playback = make_playback
        self.side_panels.sync_recordings()

    def recording_started(self, source: SourceId, session: str | None) -> None:
        if session is None:
            self._recording_sessions.pop(source, None)
        else:
            self._recording_sessions[source] = session
        self.side_panels.poll_recordings()

    def clear_recordings(self) -> None:
        """Drop every active recording association across side panels."""
        if not self._recording_sessions:
            return
        self._recording_sessions.clear()
        self.side_panels.poll_recordings()

    def use_say_it(self, reading: SelectionReading) -> None:
        self.say_it = reading

    def _label(self, key: str) -> SourceLabel:
        """App `key`'s label: its caption window's, or as it last was."""
        window = self.windows.windows.get(key)
        if window is not None:
            return window.label
        return self._labels.get(key) or SourceLabel(key, _YOU_COLOUR)

    def save_now(self) -> None:
        self._save.stop()
        self._settings.save(lambda: {STORED_KEY: self.stored.to_stored()})

    def close(self) -> None:
        self.side_panels.close()
        if self._save.isActive():
            self.save_now()
