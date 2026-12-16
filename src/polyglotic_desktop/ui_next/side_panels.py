"""One live side panel per standalone or joined caption window."""

from __future__ import annotations

import contextlib
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QKeyEvent
from PySide6.QtWidgets import QApplication, QDialog, QMainWindow, QWidget
from shiboken6 import isValid

from polyglotic_desktop.app.settings import SettingsSection
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.ui_next.above_all import CaptionTopLevel
from polyglotic_desktop.ui_next.views.panel_placement import (
    PANEL_MAX_WIDTH_PX,
    PANEL_MIN_WIDTH_PX,
)

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.main_window import MainWindow
    from polyglotic_desktop.ui_next.side_panel import SidePanel
    from polyglotic_desktop.ui_next.study_page import StudyPage
    from polyglotic_desktop.ui_next.transcripts import Transcripts
    from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
    from polyglotic_desktop.ui_next.views.side_panel import PanelSources


_SIDE_PANEL_TABS = ("saved", "words", "transcript")
PANEL_WIDTH_KEY = "side_panel_width"


def _stored_panel_width(raw: object) -> int | None:
    if (
        isinstance(raw, int)
        and not isinstance(raw, bool)
        and PANEL_MIN_WIDTH_PX <= raw <= PANEL_MAX_WIDTH_PX
    ):
        return raw
    return None


class SidePanels(QObject):
    study_wanted = Signal(str)

    def __init__(self, manager: Transcripts, settings: SettingsSection) -> None:
        super().__init__(manager)
        self.manager = manager
        self.windows = manager.windows
        self._settings = settings
        raw_tab = settings.values.get("side_panel_tab")
        self._default_tab = (
            raw_tab
            if isinstance(raw_tab, str) and raw_tab in _SIDE_PANEL_TABS
            else "saved"
        )
        self._panel_width = _stored_panel_width(settings.values.get(PANEL_WIDTH_KEY))
        self._looked_up: set[EntryId] = set()
        self._tab_picked: set[CaptionTopLevel] = set()
        self._study: StudyPage | None = None
        self._hub: MainWindow | None = None
        self._closing = False
        self.shown: dict[CaptionTopLevel, SidePanel] = {}
        self._watched_open: set[CaptionWindow] = set()
        self.last_used: CaptionTopLevel | None = None
        self._prepare = QTimer(self, singleShot=True)
        self._prepare.timeout.connect(self._prepare_panels)
        self._filtering = False
        self.windows.transcript_toggle_wanted.connect(self.toggle)
        self.windows.transcript_line_wanted.connect(self.reveal)
        self.windows.edit_line_wanted.connect(self.edit_line)
        if self.windows.card is not None:
            self.windows.card.word_looked_up.connect(self._note_looked_up)
        self._watch_open()
        self._sync_event_filter()

    def _note_looked_up(self, entry_id: object) -> None:
        if isinstance(entry_id, str) and entry_id:
            key = EntryId(entry_id)
            if key not in self._looked_up:
                self._looked_up.add(key)
                for panel in self.shown.values():
                    panel.word_looked_up()

    def _remember_panel_width(self, width: int) -> None:
        clamped = max(PANEL_MIN_WIDTH_PX, min(PANEL_MAX_WIDTH_PX, width))
        if clamped == self._panel_width:
            return
        self._panel_width = clamped
        self._settings.save(lambda: {PANEL_WIDTH_KEY: clamped})

    def _popout_host(self, host: CaptionTopLevel) -> None:
        columns = self._columns().get(host)
        if columns:
            self.study_wanted.emit(columns[0].key)

    def _watch_open(self) -> None:
        current = set(self.windows.windows.values())
        self._watched_open.intersection_update(current)
        for window in current:
            if window not in self._watched_open:
                self._watched_open.add(window)
                window.saved_sentences_wanted.connect(self._on_window_study_wanted)

    def _live_study(self) -> StudyPage | None:
        study = self._study
        return study if study is not None and isValid(study) else None

    def _live_hub(self) -> MainWindow | None:
        hub = self._hub
        return hub if hub is not None and isValid(hub) else None

    def _on_window_study_wanted(self) -> None:
        sender = self.sender()
        study = self._live_study()
        hub = self._live_hub()
        for window in self._watched_open:
            if window is sender:
                host = self._host(window)
                if (
                    study is not None
                    and study.host is host
                    and host.in_study
                    and hub is not None
                    and hub.current == "study"
                    and hub.isVisible()
                ):
                    study.detach()
                else:
                    self.study_wanted.emit(window.key)
                return

    def _sync_event_filter(self) -> None:
        """Install the app-wide filter only while a caption host exists."""
        app = QApplication.instance()
        if app is None:
            return
        want = bool(self._columns())
        if want and not self._filtering:
            app.installEventFilter(self)
            self._filtering = True
        elif not want and self._filtering:
            app.removeEventFilter(self)
            self._filtering = False

    def _columns(self) -> dict[CaptionTopLevel, tuple[CaptionWindow, ...]]:
        if (joined := self.windows.joined_window) is not None:
            return {joined: tuple(joined.columns)}
        return {window: (window,) for window in self.windows.windows.values()}

    @staticmethod
    def _host(window: CaptionWindow) -> CaptionTopLevel:
        return window.host or window

    def _sources(self, columns: tuple[CaptionWindow, ...]) -> PanelSources:
        views = self.manager.transcripts
        sources: PanelSources = {}
        mic = self.windows.mic
        for column in columns:
            if (view := views.get(column.key)) is not None:
                sources[column.source] = column.label, view
        if mic is not None:
            for column in columns:
                if (
                    column.choices.show_mic
                    and (view := views.get(column.key)) is not None
                ):
                    sources.setdefault(mic, (self.manager._you(), view))
        return sources

    def follow(self) -> None:
        self._watch_open()
        columns = self._columns()
        for host in list(self.shown):
            if host in columns:
                self.shown[host].follow(self._sources(columns[host]))
            else:
                self._discard(host)
        study = self._live_study()
        if (
            study is not None
            and (study_host := study.host) is not None
            and study_host in columns
        ):
            study.set_source_names(
                tuple(column.label.name for column in columns[study_host])
            )
        if self.last_used not in columns:
            self.last_used = None
        if columns.keys() - self.shown.keys() and not self._prepare.isActive():
            self._prepare.start()
        self._sync_event_filter()

    def _prepare_panels(self) -> None:
        for host, columns in self._columns().items():
            if host not in self.shown:
                self._panel(host).follow(self._sources(columns))

    def set_default_tab(self, tab: str) -> None:
        if tab in _SIDE_PANEL_TABS and tab != self._default_tab:
            self._default_tab = tab
            self._tab_picked.clear()

    def reset_session(self) -> None:
        """Clear prior-session lookups and panel lines before a new session starts."""
        self._looked_up.clear()
        # An Ended Study panel has already left shown when its host closed.
        if (study := self._live_study()) is not None and study.host is None:
            self.release_study()
        for panel in self.shown.values():
            if isValid(panel):
                panel.reset_session()

    def _discard(self, host: CaptionTopLevel) -> None:
        self._tab_picked.discard(host)
        panel = self.shown.pop(host)
        if isValid(host):
            host.close_side_panel()
        study = self._live_study()
        hub = self._live_hub()
        if study is not None and study.host is host:
            if (
                hub is not None
                and hub.current == "study"
                and isValid(panel)
                and not self._closing
            ):
                study.mark_ended(panel)
                return
            study.unmount(restore=False)
            if hub is not None and hub.current == "study":
                hub.go_to("home")
        if isValid(panel):
            panel.shutdown()
            panel.deleteLater()

    def release_study(self) -> None:
        """Restore a docked overlay when the main window itself closes/hides."""
        if (study := self._live_study()) is not None:
            study.unmount(restore=True)
        if (hub := self._live_hub()) is not None and hub.current == "study":
            hub.go_to("home")

    def close(self) -> None:
        self._closing = True
        self._prepare.stop()
        if self.windows.card is not None and isValid(self.windows.card):
            with contextlib.suppress(RuntimeError, TypeError):
                self.windows.card.word_looked_up.disconnect(self._note_looked_up)
        if self._filtering:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._filtering = False
        self._watched_open.clear()
        for host in list(self.shown):
            self._discard(host)
        if (study := self._live_study()) is not None:
            study.unmount(restore=False)
        self._tab_picked.clear()
        self._looked_up.clear()
        self.last_used = None
        self._closing = False

    def toggle(self, key: str) -> None:
        if (window := self.windows.windows.get(key)) is not None:
            self._toggle_host(self._host(window))

    def open_study(self, hub: MainWindow, key: str, *, dock: bool = False) -> bool:
        window = self.windows.windows.get(key)
        if window is None:
            return False
        if self._study is None:
            from polyglotic_desktop.ui_next.study_page import StudyPage

            self._study = StudyPage(
                self._settings, lambda: not self.windows.out_of_sight
            )
            self._study.stop_wanted.connect(self._stop_study)
            self._hub = hub
            hub.add_page("study", "", self._study, place=None)
            hub.stack.currentChanged.connect(self._study.page_changed)
            hub.hidden_to_tray.connect(self.release_study)
        self._sync_event_filter()
        host = self._host(window)
        if self._show(host, use_default=True, in_study=True, dock=dock) is None:
            return False
        columns = self._columns().get(host, ())
        self._study.set_source_names(tuple(column.label.name for column in columns))
        hub.set_active_live_source(key)
        hub.go_to("study")
        return True

    def _stop_study(self) -> None:
        hub = self._live_hub()
        if hub is None:
            return
        study = self._live_study()
        columns = self._columns()
        host = study.host if study is not None else None
        key = ""
        if (
            host is not None
            and self.windows.joined_window is None
            and len(cols := columns.get(host, ())) == 1
        ):
            key = cols[0].key
        hub.stop_live_wanted.emit(key)

    def attach(self, target: CaptionTopLevel | str) -> bool:
        """Close the wide Study view and re-attach the docked panel, keeping width, tab, and scroll."""
        host: CaptionTopLevel | None
        if isinstance(target, str):
            window = self.windows.windows.get(target)
            host = self._host(window) if window is not None else None
        else:
            host = target
        if host is None or host not in self._columns():
            return False
        panel = self.shown.get(host)
        state = panel.view_state() if panel is not None else None
        study = self._live_study()
        hub = self._live_hub()
        if study is not None and study.host is host:
            study.unmount(restore=False)
            if hub is not None and hub.current == "study":
                hub.go_to("home")
        if not self.windows.out_of_sight and host.isWindow():
            host.show()
        use_default = host not in self._tab_picked
        shown = self._show(host, use_default=use_default)
        if shown is None:
            return False
        if state is not None:
            if use_default:
                state = {**state, "tab": self._default_tab}
            shown.restore_view_state(state)
        return True

    def _toggle_host(self, host: CaptionTopLevel) -> None:
        panel = self.shown.get(host)
        self.last_used = host
        if self._study is not None and self._study.host is host:
            if host.in_study and (self._hub is None or self._hub.current == "study"):
                self._study.toggle_captions()
                return
            # Leaving Study releases that same panel (including its current tab & scroll)
            # to the floating host.
            self.attach(host)
        elif panel is not None and not panel.isHidden():
            host.close_side_panel()
        else:
            self._show(host, use_default=True)

    def host_look(self, host: CaptionTopLevel) -> CaptionLook:
        columns = self._columns().get(host)
        return columns[0].look if columns else self.windows.look

    def _panel(self, host: CaptionTopLevel) -> SidePanel:
        panel = self.shown.get(host)
        if panel is None:
            from polyglotic_desktop.ui_next.side_panel import SidePanel

            panel = self.shown[host] = SidePanel(
                host,
                self.host_look(host),
                self.manager.learner,
                self.manager._you(),
                self.windows.saved_occurrences,
                local_keys=self.windows.local_keys,
                looked_up=self._looked_up,
            )
            if self._panel_width is not None and host._panel_width is None:
                host.set_panel_width(self._panel_width)
            panel.close_requested.connect(host.close_side_panel)
            panel.links_wanted.connect(self.manager._links_wanted)
            panel.popout_requested.connect(self._on_panel_popout)
            panel.width_changed.connect(self._remember_panel_width)
            panel.saved_word_count_changed.connect(self._on_panel_word_count)
            for button in panel.tabs.values():
                button.clicked.connect(self._on_panel_tab_picked)
            panel.canvas.card = self.windows.card
            panel.canvas.line_for = lambda caption_id: self.windows.line_for(caption_id)
            panel.canvas.archive_row_for = self.manager._archive_row_for
            panel.canvas.sentence_vocabulary = lambda language, save: (
                self.windows.sentence_vocabulary(language, save)
            )
            if panel.canvas.editing is not None:
                panel.canvas.editing.persist = self.manager._persist_edit
                panel.canvas.editing.changed = self.manager._line_edit_changed
            panel.hide()
            panel.set_theme(self.manager.theme)
            panel.ensurePolished()
        return panel

    def _host_for_panel(self, widget: QObject | None) -> CaptionTopLevel | None:
        for host, panel in self.shown.items():
            if widget is panel or (
                isinstance(widget, QWidget) and panel.isAncestorOf(widget)
            ):
                return host
        return None

    def _on_panel_popout(self) -> None:
        if (host := self._host_for_panel(self.sender())) is not None:
            self._popout_host(host)

    def _on_panel_word_count(self, count: int) -> None:
        if (host := self._host_for_panel(self.sender())) is not None:
            self._word_count(host, count)

    def _on_panel_tab_picked(self) -> None:
        if (host := self._host_for_panel(self.sender())) is not None:
            self._tab_picked.add(host)

    def _word_count(self, host: CaptionTopLevel, count: int) -> None:
        for column in self._columns().get(host, ()):
            column.set_panel_word_count(count)

    def sync_recordings(self) -> None:
        manager = self.manager
        if manager._recording_speaker is None or manager._recording_sounding is None:
            return
        from polyglotic_desktop.ui_next.transcript_window import live_playback

        make = partial(
            live_playback,
            speaker=manager._recording_speaker,
            sounding=manager._recording_sounding,
        )
        for panel in self.shown.values():
            panel.recordings = manager._recordings
            panel.recording_sessions = manager._recording_sessions
            panel.read_recording = manager._read_recording
            panel.make_playback = make
            if panel.isVisible():
                panel._poll_recording()

    def apply_archive_edit(self, ref: object, values: tuple[str, str] | None) -> None:
        from polyglotic_desktop.ui_next.views.sentences import saved_key
        from polyglotic_desktop.ui_next.views.transcript import TranscriptEdit

        matched = False
        for transcript in self.manager.transcripts.values():
            for line in transcript.all_lines:
                if self.windows.line_for(line.caption_id) != ref:
                    continue
                key = saved_key(line)
                if values is None:
                    self.manager._line_edits.pop(key, None)
                else:
                    self.manager._line_edits[key] = TranscriptEdit(
                        *values, applied=True
                    )
                transcript.showing_heard.discard(key)
                matched = True
        if matched:
            self.manager._line_edit_changed()

    def poll_recordings(self) -> None:
        for panel in self.shown.values():
            if panel.isVisible():
                panel._poll_recording()

    def _show(
        self,
        host: CaptionTopLevel,
        *,
        use_default: bool = False,
        in_study: bool = False,
        dock: bool = False,
    ) -> SidePanel | None:
        columns = self._columns().get(host)
        if not columns:
            return None
        panel = self._panel(host)
        was_visible = panel.isVisible()
        saved_state = panel.view_state() if was_visible else None
        manager = self.manager
        panel.use_line_speaker(manager.line_speaker, manager.say_it)
        if (
            manager._recording_speaker is not None
            and manager._recording_sounding is not None
        ):
            from polyglotic_desktop.ui_next.transcript_window import live_playback

            panel.recordings = manager._recordings
            panel.recording_sessions = manager._recording_sessions
            panel.read_recording = manager._read_recording
            panel.make_playback = partial(
                live_playback,
                speaker=manager._recording_speaker,
                sounding=manager._recording_sounding,
            )
        panel.set_live_keys(self.manager.live_keys)
        panel.set_theme(self.manager.theme)
        panel.follow(self._sources(columns))
        if (
            use_default
            and host not in self._tab_picked
            and not was_visible
            and not panel.tabs[self._default_tab].isChecked()
        ):
            panel.select_tab(self._default_tab)
        study = self._live_study()
        if study is not None and in_study:
            study.mount(host, panel, dock=dock)
        elif study is not None and study.host is host:
            study.show_panel()
        else:
            host.show_side_panel(panel)
        if saved_state is not None:
            panel.restore_view_state(saved_state)
        self.windows.side_panel_opened()
        self.last_used = host
        self.manager.opened.emit()
        return panel

    def review(self, key: str, caption_id: CaptionId | None) -> SidePanel | None:
        """The end card's Review: caption window `key`'s panel opened (never
        toggled shut) as the ended session's review, at `caption_id`."""
        window = self.windows.windows.get(key)
        if window is None or (panel := self._show(self._host(window))) is None:
            return None
        panel.review(caption_id)
        return panel

    def reveal(self, key: str, caption_id: CaptionId) -> None:
        window = self.windows.windows.get(key)
        if window is not None and (panel := self._show(self._host(window))) is not None:
            panel.reveal(caption_id)

    def edit_line(self, key: str, caption_id: CaptionId) -> None:
        window = self.windows.windows.get(key)
        if window is not None and (panel := self._show(self._host(window))) is not None:
            panel.edit_line(caption_id)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind not in (QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress):
            return False
        if not isinstance(watched, QWidget):
            return False
        study = self._live_study()
        top = watched.window()
        host: CaptionTopLevel | None = (
            study.host
            if study is not None and study.isAncestorOf(watched)
            else top
            if isinstance(top, CaptionTopLevel)
            else None
        )
        anchors = self._columns()
        if not anchors or self.windows.locked:
            return False
        if kind == QEvent.Type.MouseButtonPress:
            if host is not None and host in anchors:
                self.last_used = host
            return False
        if not isinstance(event, QKeyEvent):
            return False
        if host is not None:
            if host not in anchors:
                return False
        else:
            if (
                top is None
                or isinstance(top, QDialog)
                or top.windowType() == Qt.WindowType.Popup
            ):
                return False
            if not (
                isinstance(top, QMainWindow)
                or (self._hub is not None and top is self._hub)
                or top in self.manager.shown.values()
                or top.__class__.__name__ in ("MainWindow", "TranscriptWindow")
            ):
                return False
        action = self.windows.local_keys.window_action(watched, event)
        if action not in (WindowAction.SIDE_PANEL, WindowAction.OPEN):
            return False
        pointer = QCursor.pos()
        eligible = tuple(
            anchor
            for anchor in anchors
            if anchor.isVisible() and not anchor.isMinimized()
        )
        target = next(
            (
                anchor
                for anchor in eligible
                if anchor.rect().contains(anchor.mapFromGlobal(pointer))
            ),
            None,
        )
        if target is None:
            last = self.last_used
            if last is not None and last in eligible:
                target = last
            elif host is not None and host in anchors:
                target = host
            elif eligible:
                target = eligible[0]
            else:
                return False
        columns = anchors[target]
        if not columns:
            return False
        column = next(
            (
                column
                for column in columns
                if column.rect().contains(column.mapFromGlobal(pointer))
            ),
            columns[0],
        )
        if action is WindowAction.SIDE_PANEL:
            self.windows.transcript_toggle_wanted.emit(column.key)
        else:
            column.saved_sentences_wanted.emit()
        event.accept()
        return True
