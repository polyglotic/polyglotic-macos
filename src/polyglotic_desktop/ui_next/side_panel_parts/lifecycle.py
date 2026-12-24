"""Surface theming, view state, source/look updates, refresh, and shutdown owner for SidePanel."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QSignalBlocker

from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.list_chrome import clear_layout
from polyglotic_desktop.ui_next.panel_glass import (
    apply_player_surface,
    glass_canvas_colors,
    glass_widget_surface,
    panel_stylesheet,
)
from polyglotic_desktop.ui_next.surfaces.transcript_surface import (
    current_display,
    surface_only_look_change,
)
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.scroll import Anchor
from polyglotic_desktop.ui_next.views.side_panel import PanelSources

if TYPE_CHECKING:
    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.core.listening.timing import CaptionId
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback
    from polyglotic_desktop.ui_next.side_panel import SidePanel


class SidePanelLifecycle:
    """Owns look/theme surface cache, deferred appearance flags, review, and epoch."""

    def __init__(self, panel: SidePanel, look: CaptionLook) -> None:
        self._panel = panel
        self.look = look
        self.theme: style.Theme | None = None
        self.look_dirty = False
        self.surface_dirty = False
        self.saved_surface_dirty = False
        self.words_surface_dirty = False
        self.surface_stylesheet: str | None = None
        self.surface_state: tuple[object, ...] | None = None
        self.surface_tab_args: (
            tuple[
                tuple[str, str, str] | None,
                tuple[bool, str, str] | None,
                tuple[str, str, str, str, bool] | None,
            ]
            | None
        ) = None
        self.surface_player: SessionPlayback | None = None
        self.reviewing: int | None = None
        self.session_epoch = 0

    def apply_surface(self) -> None:
        p = self._panel
        theme = self.theme or style.current()
        sheet = panel_stylesheet(theme, look=self.look, docked=p.docked_glass)
        sheet_changed = sheet != self.surface_stylesheet
        if sheet_changed:
            self.surface_stylesheet = sheet
            p.setStyleSheet(sheet)
        glass_look, colors, opacity, ink = glass_canvas_colors(
            self.look, theme, docked=p.docked_glass
        )
        tag_surface, reading_surface = glass_widget_surface(
            self.look, docked=p.docked_glass
        )
        surface = (glass_look, colors, opacity, ink, tag_surface, reading_surface)
        if surface != self.surface_state:
            self.surface_state = surface
            self.surface_tab_args = (ink, tag_surface, reading_surface)
            self.saved_surface_dirty = self.words_surface_dirty = True
            p.canvas.set_glass_surface(
                p.local_view.look if glass_look is not None else None,
                colors,
                opacity,
                display=current_display(p.local_view),
            )
            for btn in (p.popout_button, p.popout_session_button, p.close_button):
                btn.ink = ink
                btn.update()
            p.local_view.restyle()
            p.mark_feedback.restyle(p.local_view.look.background)
            self.sync_tab_surface()
            self.apply_player()
            p.controls.fit_live_pill()
            p.update()
        elif sheet_changed or p.recording.player is not self.surface_player:
            self.apply_player()
            p.controls.fit_live_pill()

    def sync_tab_surface(self) -> None:
        """Apply a deferred surface update when switching onto Saved or Words."""
        if self.surface_tab_args is None:
            return
        p = self._panel
        ink, tag_surface, reading_surface = self.surface_tab_args
        if p.controls.tab == "saved" and self.saved_surface_dirty:
            self.saved_surface_dirty = False
            p.saved_view.set_surface(
                icon_ink=ink, tag_surface=tag_surface, reading_surface=reading_surface
            )
        elif p.controls.tab == "words" and self.words_surface_dirty:
            self.words_surface_dirty = False
            p.words.set_surface(icon_ink=ink, tag_surface=tag_surface)

    def apply_player(self) -> None:
        player = self._panel.recording.player
        apply_player_surface(player, self.look, docked=self._panel.docked_glass)
        self.surface_player = player

    def restore_view_state(self, state: dict[str, object]) -> None:
        p = self._panel
        if (
            isinstance(tab := state.get("tab"), str)
            and tab in p.tabs
            and tab != p.controls.tab
        ):
            p.select_tab(tab)
        if isinstance(anchor := state.get("anchor"), Anchor):
            p.model.scroll.anchor = anchor
        if isinstance(v := state.get("saved_scroll"), int):
            p.saved_view.scroll_area.verticalScrollBar().setValue(v)
        if isinstance(r := state.get("words_row"), int) and 0 <= r < p.words.count():
            p.words.setCurrentRow(r)
        if isinstance(v := state.get("words_scroll"), int):
            p.words.verticalScrollBar().setValue(v)
        p.canvas.update()
        p.controls.sync_controls()

    def flush_pending_appearance(self) -> None:
        if not self.surface_dirty and not self.look_dirty:
            return
        p = self._panel
        surface_dirty, look_dirty = self.surface_dirty, self.look_dirty
        self.surface_dirty = self.look_dirty = False
        if look_dirty:
            p.local_view.follow(self.look)
            self.apply_surface()
            p.apply_view()
            p.refresh()
        elif surface_dirty:
            p.local_view.follow(self.look)
            self.apply_surface()
            p.canvas.update()

    def follow(self, sources: PanelSources) -> None:
        p = self._panel
        old_sources = list(p.model.sources)
        new_sources = list(sources)
        if old_sources != new_sources or any(
            p.model.sources[key][0] != sources[key][0]
            for key in new_sources
            if key in p.model.sources
        ):
            selected = p.model.source
            if selected is not None and selected not in sources:
                p.controls.filter_lines(None)
                selected = None
            p.source_bar.rebuild(sources, selected)
        p.model.sources = sources
        p.refresh()

    def select_source(self, source: SourceId | None) -> None:
        p = self._panel
        if source not in p.source_chips:
            source = None
        p.source_bar.set_checked(source)
        if p.model.source == source:
            return
        if p.canvas.editing is not None:
            p.canvas.editing.close_editor()
        p.controls.filter_lines(source)
        p.controls.selected = p.canvas.focused_line = None
        p.controls.selected_word_entry = None
        p.controls.return_to = None
        p.controls.word_walk = None
        p.saved.words_revision = -1
        p.refresh()

    def follow_look(self, look: CaptionLook) -> None:
        if look == self.look:
            return
        p = self._panel
        surface_only = surface_only_look_change(self.look, look)
        self.look = look
        if not p.isVisible():
            self.surface_dirty = True
            if not surface_only:
                self.look_dirty = True
            return
        p.dock_reveal.settle()
        p.local_view.follow(look)
        if surface_only:
            self.apply_surface()
            p.canvas.update()
            return
        if p.docked_glass:
            self.apply_surface()
        p.apply_view()
        p.refresh()

    def refresh_pending(self) -> None:
        p = self._panel
        before = p.model.session_lines
        clean = (
            p.saved.words_revision == p.model.revision and not p.saved.saved_words_dirty
        )
        if (
            clean
            and p.model.refresh()
            and tuple(ln for ln in before if not ln.live)
            == tuple(ln for ln in p.model.session_lines if not ln.live)
        ):
            p.saved.words_revision = p.model.revision
            p.canvas.update()
            return
        p.refresh()

    def _newest(self) -> int:
        return next(
            (ln.key for ln in reversed(self._panel.model.session_lines) if not ln.live),
            -1,
        )

    def refresh(self) -> None:
        p = self._panel
        p.model.refresh()
        if p.recording.key() != p.recording.sources:
            p.recording.poll()
        if self.reviewing is not None and self._newest() != self.reviewing:
            self.end_review()
        p.saved.sync_words_data()
        if p.controls.tab == "words":
            p.saved.render_words()
        if p.controls.tab == "saved" or p.saved.saved_words_dirty:
            p.saved.refresh_saved_words()
        if p.controls.tab == "saved":
            p.saved.render_saved_cards()
        p.controls.sync_tab_counts()
        p.controls.sync_scrollbar_marks()
        p.recording.sync_saved_markers()
        if p.canvas.hovered_line is not None:
            p.canvas._actions.place_line_actions()
        p.canvas.update()
        p.controls.sync_controls()

    def review(self, caption_id: CaptionId | None) -> bool:
        p = self._panel
        self.end_review()
        p.model.refresh()
        self.reviewing = self._newest()
        p.select_tab("saved")
        line = p.model.line_for(caption_id) if caption_id is not None else None
        if line is None:
            return False
        if p.model.source not in (None, line.source):
            p.select_source(line.source)
        p.controls.selected = line.key
        p.controls.selected_word_entry = None
        p.saved_view.highlight(p.controls.selected, p.controls.selected_word_entry)
        return p.canvas.show_line(line.key)

    def end_review(self) -> None:
        self.reviewing = None
        layout = self._panel.review_box.layout()
        assert layout is not None
        clear_layout(layout)
        self._panel.review_box.hide()

    def reset_session(self) -> None:
        p = self._panel
        self.session_epoch += 1
        p.controls.stop_listen()
        self.end_review()
        if p.canvas.editing is not None:
            p.canvas.editing.close_editor()
        with QSignalBlocker(p.search):
            p.search.clear()
        p.search_status.clear()
        p.search_status.hide()
        p.model.reset()
        p.controls.selected = p.controls.selected_word_entry = None
        p.controls.return_to = p.controls.word_walk = None
        p.controls.word_index = 0
        p.saved.word_rows.clear()
        p.saved.saved_word_items.clear()
        p.saved.saved_words_dirty = True
        p.saved.words_revision = -1
        p.words.clear_rows()
        p.canvas._state.reset_view()
        p.refresh()

    def shutdown(self) -> None:
        p = self._panel
        self.session_epoch += 1
        p.recording.poll_timer.stop()
        p.recording.sources = ()
        p.recording.clear()
        p.refresh_timer.stop()
        p.saved.karaoke.stop()
        p.use_line_speaker(None)
        if p.canvas.editing is not None:
            p.canvas.editing.close_editor()
            p.canvas.editing.persist = None
        p.canvas.line_for = lambda _key: None
        p.canvas.sentence_vocabulary = None
        p.saved_view.clear_cards()
        p.words.shutdown()
