"""Tab navigation, selection, search, footer controls, and stepping owner for SidePanel."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.ui_next.kit.copying import say_copied
from polyglotic_desktop.ui_next.kit.form import say
from polyglotic_desktop.ui_next.kit.line_actions import key_tooltip
from polyglotic_desktop.ui_next.panel_glass import fit_panel_live_pill, line_copy_text
from polyglotic_desktop.ui_next.surfaces.transcript_controls import (
    focus_search,
    live_pill_labels,
    step_saved_key,
    sync_scrollbar_marks,
)
from polyglotic_desktop.ui_next.surfaces.transcript_surface import (
    jump_first_search_match,
    jump_to_search_match,
)
from polyglotic_desktop.ui_next.transcript_editing import match_label
from polyglotic_desktop.ui_next.views.sentences import saved_key
from polyglotic_desktop.ui_next.views.transcript import SAVED_LINE_ANCHOR

if TYPE_CHECKING:
    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.core.listening.timing import CaptionId
    from polyglotic_desktop.core.shared import EntryId
    from polyglotic_desktop.ui_next.session_words import WordOccurrences
    from polyglotic_desktop.ui_next.side_panel import SidePanel
    from polyglotic_desktop.ui_next.views.captions import Line


def _tr(text: str) -> str:
    return QApplication.translate("SidePanel", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("SidePanel", text, None, n)


class SidePanelControls:
    """Owns active tab, selection, word-walk cursor, back stack, and live pill copy."""

    def __init__(self, panel: SidePanel) -> None:
        self._panel = panel
        self.tab = "saved"
        self.selected: int | None = None
        self.selected_word_entry: EntryId | None = None
        self.return_to: tuple[str, int | None, int] | None = None
        self.word_walk: WordOccurrences | None = None
        self.word_index = 0
        self.live_text = self.live_short = _tr("Back to live")

    def stop_listen(self) -> None:
        canvas = self._panel.canvas
        if speaker := canvas.line_speaker:
            speaker.stop_for(canvas)

    def filter_lines(self, source: SourceId | None) -> None:
        p = self._panel
        p.close_save_strip()
        self.stop_listen()
        p.model.select(source)

    def display_tab(self, tab: str) -> None:
        p = self._panel
        if tab != self.tab:
            p.close_save_strip()
        self.tab = tab
        if tab != "saved":
            p.saved.karaoke.stop()
        if p.canvas.editing is not None and tab != "transcript":
            p.canvas.editing.close_editor()
        p.tabs[tab].setChecked(True)
        p.search.setVisible(tab == "transcript")
        p.model.search(p.search.text() if tab == "transcript" else "")
        p.canvas.show_saved(tab == "saved")
        if tab != "transcript":
            p.canvas.inspecting_saved_line = False
        self.selected = p.canvas.focused_line = None
        self.selected_word_entry = None
        if tab == "transcript":
            p.body.setCurrentWidget(p.canvas)
        p.refresh()
        p.recording.poll()

    def search(self, text: str) -> None:
        p = self._panel
        p.model.search(text)
        self.selected = None
        p.refresh()
        if p.canvas.focused_line is not None:
            p.canvas.show_line(p.canvas.focused_line)

    def on_canvas_scrolled(self) -> None:
        p = self._panel
        if p.recording.player is not None:
            p.recording.follow_audio = False
            p.recording.audio_line = None
        if p.model.scroll.following:
            p.model.sync_seen()
        self.sync_controls()

    def jump_to_match(self, key: int) -> bool:
        """Clear search and reveal `key` in the full unfiltered transcript."""
        p = self._panel
        return jump_to_search_match(
            p.search,
            p.canvas,
            key,
            allowed=self.tab == "transcript",
            reveal=p.canvas.show_line,
            after=self.sync_controls,
        )

    def jump_first_match(self) -> None:
        """Jump to the first matching line when pressing Enter in Find."""
        p = self._panel
        jump_first_search_match(
            p.search,
            p.model.lines,
            allowed=self.tab == "transcript",
            jump=self.jump_to_match,
        )

    def select_line(self, key: int) -> None:
        p = self._panel
        if self.tab == "saved":
            self.selected = key
            self.selected_word_entry = None
            p.canvas.focused_line = key
            p.saved_view.highlight(self.selected, self.selected_word_entry)
            p.canvas.update()
            self.sync_controls()
            return
        if (
            self.tab == "transcript"
            and p.search.text().strip()
            and not p.canvas._input.last_click_was_word
        ):
            self.jump_to_match(key)

    def saved_lines(self) -> list[Line]:
        p = self._panel
        if not (occurrences := p.canvas._saved_occurrences):
            return []
        lines: list[Line] = []
        seen: set[tuple[int, str]] = set()
        for line in p.model.all_lines:
            if not p.canvas.is_bookmarked(line):
                continue
            occ = occurrences.get(saved_key(line))
            if occ is not None and occ[0] is not None and occ[1] is not None:
                key = (id(occ[0]), occ[1])
                if key in seen:
                    continue
                seen.add(key)
            lines.append(line)
        return lines

    def sync_tab_counts(self) -> None:
        p = self._panel
        saved_count = len(self.saved_lines()) + len(p.saved.saved_word_items)
        words_count = len(p.saved.word_rows)
        for tab, count, base, with_n in (
            ("saved", saved_count, _tr("Saved"), _tr("Saved ({count})")),
            ("words", words_count, _tr("Words"), _tr("Words ({count})")),
        ):
            p.tabs[tab].setText(with_n.format(count=count) if count else base)

    def sync_scrollbar_marks(self) -> None:
        p = self._panel
        if self.tab != "transcript":
            sync_scrollbar_marks(p.canvas.bar, (), (), 0, "")
            return
        all_lines = p.model.all_lines
        key_to_idx = {line.key: i for i, line in enumerate(all_lines)}
        positions = (
            tuple(
                key_to_idx[ln.key]
                for ln in self.word_walk.lines
                if ln.key in key_to_idx
            )
            if self.word_walk is not None
            else tuple(
                i for i, ln in enumerate(all_lines) if p.canvas.is_bookmarked(ln)
            )
        )
        hits = (
            tuple(key_to_idx[ln.key] for ln in p.model.lines if ln.key in key_to_idx)
            if p.model.search_pattern is not None
            else ()
        )
        sync_scrollbar_marks(
            p.canvas.bar,
            positions,
            hits,
            len(all_lines),
            _tr("Saved line marks: {count}").format(count=len(positions)),
        )

    def saved_step_label(self) -> str:
        if self.tab != "transcript":
            return ""
        if self.word_walk is not None and self.word_walk.lines:
            return _tr("{position} of {total}").format(
                position=self.word_index + 1, total=len(self.word_walk.lines)
            )
        saved_keys = [line.key for line in self.saved_lines()]
        focused = self._panel.canvas.focused_line
        if focused is not None and focused in saved_keys:
            return _tr("{position} of {total} saved").format(
                position=saved_keys.index(focused) + 1, total=len(saved_keys)
            )
        return ""

    def fit_live_pill(self) -> None:
        p = self._panel
        fit_panel_live_pill(
            p,
            p.live,
            player=p.recording.player,
            player_box=p.player_box,
            player_slot=p.player_slot,
            footer_siblings=p.footer_controls,
            text=self.live_text,
            short=self.live_short,
        )

    def sync_controls(self) -> None:
        p = self._panel
        transcript = self.tab == "transcript"
        word = self.tab == "words" or self.word_walk is not None
        player = p.recording.player if transcript and not word else None
        side_key, open_key, back_key, prev_key, next_key = p.control_keys()
        card_keys = p.saved_card_keys()
        for btn, key in ((p.close_button, side_key), (p.popout_button, open_key)):
            btn.setToolTip(key_tooltip(btn.accessibleName(), key))
        show_step = (transcript and player is None) or word
        p.previous.setVisible(show_step)
        p.next.setVisible(show_step)
        prev_name, next_name = (
            (
                player.previous_caption.accessibleName(),
                player.next_caption.accessibleName(),
            )
            if player
            else (_tr("Previous occurrence"), _tr("Next occurrence"))
            if word
            else (_tr("Previous saved line"), _tr("Next saved line"))
        )
        for step_btn, name, lkey, fallback in (
            (p.previous, prev_name, prev_key, "["),
            (p.next, next_name, next_key, "]"),
        ):
            step_btn.setAccessibleName(name)
            step_btn.setToolTip(key_tooltip(name, lkey or fallback))
        p.reveal_button.setToolTip(
            key_tooltip(_tr("Show in transcript"), card_keys.show)
        )
        p.back.setToolTip(key_tooltip(_tr("Back"), back_key))
        can_step = (
            p.words.currentRow() >= 0
            if word
            else transcript and player is None and bool(self.saved_lines())
        )
        p.previous.setEnabled(
            player.previous_caption.isEnabled() if player else can_step
        )
        p.next.setEnabled(player.next_caption.isEnabled() if player else can_step)
        say(p.step_count, "" if player else self.saved_step_label())
        p.reveal_button.setVisible(not transcript)
        p.reveal_button.setEnabled(
            p.words.currentRow() >= 0 if word else self.saved_selection() is not None
        )
        p.back.setVisible(transcript and self.return_to is not None)
        p.local_view.button.setVisible(transcript)
        searching = transcript and p.model.search_pattern is not None
        if searching:
            label = _trn("%Ln match(es)", len(p.model.lines))
            if qualifier := match_label(
                heard=p.model.heard_match, edited=p.model.edited_match
            ):
                label += " · " + qualifier
            p.search_status.setText(label)
        p.search_status.setVisible(searching)
        show_live = transcript and not p.model.scroll.following
        if show_live:
            self.live_text, self.live_short = live_pill_labels(
                p.model.new_count(),
                _tr("Back to live"),
                _tr("Back to live · {n} new"),
            )
        p.live.setVisible(show_live)
        if show_live:
            self.fit_live_pill()

    def saved_selection(self) -> Line | None:
        items = self._panel.saved.saved_word_items
        if self.selected_word_entry is not None:
            for word, line in items:
                if word.entry_id == self.selected_word_entry:
                    return line
        lines = self.saved_lines()
        if (
            selected := next((ln for ln in lines if ln.key == self.selected), None)
        ) is not None:
            return selected
        return lines[-1] if lines else (items[0][1] if items else None)

    def reveal_word(self, step_by: int) -> None:
        p = self._panel
        if self.word_walk is None:
            row = p.words.currentRow()
            if row < 0 or row >= len(p.saved.word_rows):
                return
            self.word_walk = p.saved.word_rows[row]
            self.word_index = -1 if step_by < 0 else 0
            self.return_to = ("words", None, row)
        else:
            self.word_index += step_by
        lines = self.word_walk.lines
        if not lines:
            return
        self.word_index %= len(lines)
        self.show_line(lines[self.word_index])

    def saved_play_state(self, line: Line) -> tuple[bool, bool]:
        canvas = self._panel.canvas
        return canvas._listening(line), canvas._actions.has_recording(line)

    def sync_saved_play_states(self) -> None:
        p = self._panel
        p.saved_view.sync_play_states(self.saved_play_state, p.saved_card_keys().play)

    def play_saved_line(self, line: Line) -> bool:
        played = self._panel.canvas.listen_line(line)
        self.sync_saved_play_states()
        return played

    def listen_by_key(self) -> bool:
        p = self._panel
        if self.tab == "saved" and (selected := self.saved_selection()) is not None:
            return self.play_saved_line(selected)
        if self.tab != "transcript":
            return False
        key = (
            p.canvas.hovered_line
            if p.canvas.hovered_line is not None
            else p.canvas.focused_line
        )
        target = next((ln for ln in p.model.all_lines if ln.key == key), None)
        return target is not None and p.canvas.listen_line(target)

    def step(self, delta: int) -> None:
        p = self._panel
        if self.tab == "words" or self.word_walk is not None:
            self.reveal_word(delta)
            return
        if (player := p.recording.player) is not None:
            if delta < 0:
                player.jump_previous_caption()
            else:
                player.jump_next_caption()
            return
        lines = self.saved_lines()
        if not lines:
            return
        keys = [line.key for line in lines]
        anchor = p.model.scroll.anchor
        current = p.canvas.focused_line
        if current is None and anchor is not None:
            current = anchor.key
        if (key := step_saved_key(keys, current, delta)) is not None:
            self.show_line(lines[keys.index(key)])

    def reveal_selection(self) -> None:
        if self.tab == "words":
            self.reveal_word(0)
        elif (line := self.saved_selection()) is not None:
            self.return_to = ("saved", line.key, -1)
            self.show_line(line)

    def reveal(self, caption_id: CaptionId) -> bool:
        p = self._panel
        p.model.refresh()
        line = p.model.line_for(caption_id)
        if line is None:
            if self.tab != "transcript":
                p.select_tab("transcript")
            return False
        self.return_to = None
        self.word_walk = None
        return self.show_line(line)

    def edit_line(self, caption_id: CaptionId) -> bool:
        """Reveal `caption_id` in Transcript and open its inline editor."""
        p = self._panel
        if p.canvas.editing is None or not self.reveal(caption_id):
            return False
        line = p.model.line_for(caption_id)
        if line is None:
            return False
        p.canvas.editing.begin(line)
        return p.canvas.editing.editor is not None

    def show_line(self, line: Line) -> bool:
        p = self._panel
        if p.model.source is not None and line.source != p.model.source:
            p.select_source(line.source)
        p.search.clear()
        if self.tab != "transcript":
            self.display_tab("transcript")
        p.canvas.inspecting_saved_line = True
        shown = p.canvas.show_line(line.key, anchor=SAVED_LINE_ANCHOR.value)
        self.sync_scrollbar_marks()
        self.sync_controls()
        return shown

    def return_to_previous(self) -> None:
        if self.return_to is None:
            return
        p = self._panel
        tab, key, word_row = self.return_to
        self.return_to = None
        p.select_tab(tab)
        if key is not None:
            self.selected = key
            p.canvas.show_line(key)
            p.saved_view.highlight(self.selected, self.selected_word_entry)
        if word_row >= 0 and tab == "words":
            p.words.setCurrentRow(word_row)

    def go_live(self) -> None:
        p = self._panel
        if p.recording.player is not None:
            p.recording.player.stop()
        p.recording.follow_audio = True
        if p.search.text():
            p.search.clear()
        p.canvas._state.release_hover_hold()
        p.canvas._state.start_live_return()
        p.model.go_live()
        p.canvas.focused_line = None
        p.canvas.inspecting_saved_line = False
        p.canvas.update()
        self.sync_scrollbar_marks()
        self.sync_controls()

    def focus_search(self) -> None:
        p = self._panel
        if self.tab != "transcript":
            p.select_tab("transcript")
        focus_search(p.search)

    def back_by_key(self) -> bool:
        if self.tab != "transcript" or self.return_to is None:
            return False
        self.return_to_previous()
        return True

    def copy_line(self, key: int, part: str) -> None:
        p = self._panel
        line = next((ln for ln in p.model.all_lines if ln.key == key), None)
        if line is not None and (text := line_copy_text(p.model, line, part)):
            QGuiApplication.clipboard().setText(text)
            say_copied(QCursor.pos(), p)
