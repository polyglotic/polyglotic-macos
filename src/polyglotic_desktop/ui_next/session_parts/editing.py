"""Line editing, copy, export, rename, and delete actions for SessionPage."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QListWidget

from polyglotic_desktop.ui_next.archive_presentation import EDITED_COPY_ROLE
from polyglotic_desktop.ui_next.kit.line_actions import edited_mark
from polyglotic_desktop.ui_next.saved_parts.sentence_actions import (
    export_clip,
    export_share_for_help,
)
from polyglotic_desktop.ui_next.session_parts.document_io import (
    build_more_menu,
    confirm_delete_session,
    write_session_transcript,
)
from polyglotic_desktop.ui_next.session_parts.editor import infer_edited_language
from polyglotic_desktop.ui_next.session_parts.layout import two_line
from polyglotic_desktop.ui_next.views.sentence_playback import PlaybackTarget

if TYPE_CHECKING:
    from PySide6.QtCore import QObject
    from PySide6.QtWidgets import QMenu

    from polyglotic_desktop.core.learning.sentences import SavedSentence
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.ports.history import LineRef, SessionLine
    from polyglotic_desktop.ui_next.session_page import SessionPage
    from polyglotic_desktop.ui_next.views.captions import Line


def _tr(text: str) -> str:
    return QApplication.translate("SessionPage", text)


class SessionEditing:
    """Owns inline line editing, as-heard toggle, clip export, and session actions."""

    def __init__(
        self,
        page: SessionPage,
        *,
        delete_session_cb: Callable[[], None] | None = None,
        is_valid: Callable[[object], bool] = lambda obj: obj is not None,
    ) -> None:
        self._page = page
        self._is_valid = is_valid
        self.delete_session_cb = delete_session_cb
        self.editing_line: SessionLine | None = None
        self.editing_sentence: tuple[Vocabulary, SavedSentence] | None = None
        self.editor_widgets: tuple[QObject, ...] = ()
        self.showing_heard: set[int] = set()
        self._edit_initial_original = ""
        self._edit_initial_translation = ""
        self._edit_language_touched = False

    def on_editor_original_changed(self, text: str) -> None:
        if self.editing_line is None:
            return
        page = self._page
        detected = infer_edited_language(text)
        if not self._edit_language_touched and detected:
            idx = page.editor_language.findData(detected)
            if idx >= 0:
                page.editor_language.setCurrentIndex(idx)
        self._refresh_stale_hint()

    def on_editor_translation_changed(self, _text: str) -> None:
        if self.editing_line is None:
            return
        self._refresh_stale_hint()

    def _refresh_stale_hint(self) -> None:
        page = self._page
        orig_changed = (
            page.editor_original.text().strip() != self._edit_initial_original
        )
        tr_unchanged = (
            page.editor_translation.text().strip() == self._edit_initial_translation
        )
        page.editor_stale_hint.setVisible(orig_changed and tr_unchanged)

    def more_menu(self) -> QMenu:
        """Build the header overflow menu with Delete audio (size) and Delete session."""
        pb = self._page.playback
        return build_more_menu(
            self._page,
            can_delete_audio=pb is not None and pb.can_delete_audio,
            encoded_bytes=pb.encoded_bytes if pb is not None else None,
            on_delete_audio=pb.confirm_delete_audio if pb is not None else None,
            on_delete_session=self.delete_session,
        )

    def open_more_menu(self) -> None:
        """Open the header overflow menu beneath the more button."""
        menu = self.more_menu()
        btn = self._page.more_button
        try:
            menu.exec(btn.mapToGlobal(btn.rect().bottomLeft()))
        finally:
            menu.deleteLater()

    def _session_ids(self) -> tuple[str, ...]:
        page = self._page
        return (
            tuple(page._group.members) if page._group is not None else (page.header.id,)
        )

    def _current_row(self) -> SessionLine | None:
        item = self._page.transcript.currentItem()
        return (
            self._page._nav.line(item.data(Qt.ItemDataRole.UserRole))
            if item is not None
            else None
        )

    def delete_session(self) -> None:
        """Delete this session (or grouped members) after confirmation."""
        page = self._page
        if self.delete_session_cb is not None:
            self.delete_session_cb()
            return
        if not confirm_delete_session(page):
            return
        for session_id in self._session_ids():
            page.archive.delete_session_for_undo(session_id)
        page.close()

    def rename(self, title: str) -> None:
        """Persist a new title across this session or all grouped members."""
        for session_id in self._session_ids():
            self._page.archive.update_session(session_id, title=title)

    def write_transcript(self, path: Path) -> None:
        """Export the entire archive, including lines outside the loaded page."""
        page = self._page
        read = (
            page._group.all_lines_after
            if page._group is not None
            else page.archive.lines_after
        )
        write_session_transcript(
            path,
            page.header.id,
            lambda sid, after, limit: read(sid, after, limit=limit),
            page._layout.local_datetime,
            window_lines=page.WINDOW_LINES,
        )

    def copy_line(self, number: int, part: str) -> None:
        """Copy a line's original, translation, or both to the clipboard."""
        row = self._page._nav.line(number)
        heard = number in self.showing_heard
        original = (
            row.original if heard else row.edited_original or row.edited or row.original
        )
        translation = row.translation if heard else row.corrected_translation
        text = (
            original
            if part == "said"
            else translation
            if part == "translation"
            else two_line(original, translation)
        )
        QApplication.clipboard().setText(text)

    def presentation_row(self, index: int) -> tuple[SessionLine, str, bool] | None:
        """Supply row data, timestamp text, and as-heard flag to ArchiveList."""
        prefixes = self._page._layout.line_prefixes
        if not 0 <= index < len(prefixes):
            return None
        row = self._page._nav.lines[index]
        as_heard = row.number in self.showing_heard
        clock = prefixes[index].strip()
        if as_heard and row.has_edit:
            clock = " · ".join(filter(None, (clock, edited_mark())))
        return row, clock, as_heard

    def line_marker(self, line: Line) -> str:
        """Return the inline marker text for an edited line or edited saved copy."""
        nav = self._page._nav
        index = nav.indexes_by_number.get(line.key)
        if index is None:
            return ""
        if nav.lines[index].has_edit:
            return edited_mark()
        item = self._page.transcript.item(index)
        return (
            _tr(" · edited copy").lstrip(" ·")
            if item is not None and item.data(EDITED_COPY_ROLE)
            else ""
        )

    def marker_action(self, line: Line) -> tuple[str, Callable[[], None]] | None:
        """Return an optional click action for an edited-copy marker."""
        index = self._page._nav.indexes_by_number.get(line.key)
        if index is None:
            return None
        item = self._page.transcript.item(index)
        if item is not None and item.data(EDITED_COPY_ROLE):
            return (
                _tr("Show edited copy"),
                lambda number=line.key: self.reveal_edited_copy(number),
            )
        return None

    def reveal_edited_copy(self, number: int) -> None:
        """Open the review panel and highlight the saved card for ``number``."""
        page = self._page
        if not page._layout.saved_open:
            page._layout.show_tab(True)
        cards = [
            card
            for row_idx in range(page.saved.count())
            if (card := page.saved.item(row_idx)) is not None
        ]
        target = next(
            (card for card in cards if card.data(Qt.ItemDataRole.UserRole) == number),
            None,
        )
        if target is None:
            return
        for card in cards:
            card.setData(Qt.ItemDataRole.BackgroundRole, None)
        target.setBackground(QColor("#fff1a8"))
        page.saved.setCurrentItem(target)
        page.saved.scrollToItem(target, QListWidget.ScrollHint.PositionAtCenter)
        page.saved.setFocus()

    def _row_has_clip(self, row: SessionLine, saved: SavedSentence | None) -> bool:
        speaker = self._page.transcript.line_speaker
        if speaker is None or speaker.clip_bytes is None:
            return False
        if (
            saved is not None
            and speaker.has_clip is not None
            and speaker.has_clip(saved.id)
        ):
            return True
        return self._page._playback.has_recorded_row(row)

    def _row_text_pair(self, row: SessionLine) -> tuple[str, str]:
        heard = row.number in self.showing_heard
        original = (
            row.original if heard else row.edited_original or row.edited or row.original
        )
        translation = row.translation if heard else row.corrected_translation
        return original, translation

    def _row_target(
        self, row: SessionLine, saved: SavedSentence | None
    ) -> tuple[PlaybackTarget, str, str]:
        text = row.edited_original or row.edited or row.original
        target = PlaybackTarget(
            text=text,
            language=row.spoken_language,
            sentence_id=saved.id if saved is not None else None,
            line_ref=self._page._nav.ref_for_number(row.number),
            clip_start_ms=row.start_ms,
            clip_end_ms=row.end_ms,
        )
        stem_id = saved.id if saved is not None else f"{row.session_id}_{row.number}"
        return target, text, stem_id

    def export_current_clip(self, *, copy: bool) -> None:
        """Copy or save the selected transcript line's recorded audio clip."""
        page = self._page
        if (row := self._current_row()) is None:
            return
        saved = self.sentence_for_row(row)
        target, text, stem_id = self._row_target(row, saved)
        export_clip(
            page, page.transcript.line_speaker, target, text, stem_id, copy=copy
        )

    def share_current_clip(self) -> None:
        """Save the selected line's padded audio clip and copy ±1 line context."""
        page = self._page
        if (row := self._current_row()) is None:
            return
        saved = self.sentence_for_row(row)
        target, text, stem_id = self._row_target(row, saved)
        idx = page._nav.indexes_by_number.get(row.number)
        lines = page._nav.lines
        before = (
            (self._row_text_pair(lines[idx - 1]),)
            if idx is not None and idx > 0
            else ()
        )
        after = (
            (self._row_text_pair(lines[idx + 1]),)
            if idx is not None and idx + 1 < len(lines)
            else ()
        )
        target_orig, target_trans = self._row_text_pair(row)
        export_share_for_help(
            page,
            page.transcript.line_speaker,
            target,
            target_orig or text,
            stem_id,
            target_translation=target_trans,
            before=before,
            after=after,
        )

    def selected_line(self, index: int) -> None:
        """Sync the View original / Adjust / clip actions bar to the selected row."""
        page = self._page
        valid = index >= 0 and page.transcript.item(index) is not None
        row = page._nav.lines[index] if valid else None
        has_edit = bool(row is not None and row.has_edit)
        saved = self.sentence_for_row(row) if row is not None else None
        has_saved = saved is not None
        has_clip = row is not None and self._row_has_clip(row, saved)
        if row is not None and has_edit:
            page.show_as_heard.setText(
                _tr("Show edited")
                if row.number in self.showing_heard
                else _tr("View original")
            )
        for button, shown in (
            (page.show_as_heard, has_edit),
            (page.adjust_line, has_saved),
            (page.copy_clip, has_clip),
            (page.save_clip, has_clip),
            (page.share_clip, has_clip),
        ):
            button.setEnabled(shown)
            button.setVisible(shown)
        page._line_actions_bar.setVisible(has_edit or has_saved or has_clip)

    def edit_line_by_number(self, number: int) -> None:
        """Select line ``number`` and open the inline editor."""
        row_idx = self._page._nav.indexes_by_number.get(number)
        if row_idx is not None:
            self._page.transcript.setCurrentRow(row_idx)
        self.open_editor()

    def toggle_heard(self) -> None:
        """Toggle between as-heard and edited text on the selected transcript row."""
        page = self._page
        item = page.transcript.currentItem()
        if item is None:
            return
        number = item.data(Qt.ItemDataRole.UserRole)
        self.showing_heard.symmetric_difference_update((number,))
        page._playback.paint_line(item, number)
        self.selected_line(page.transcript.currentRow())

    def _saved_for_edit(
        self, row: SessionLine
    ) -> tuple[Vocabulary, SavedSentence] | None:
        """Return the existing saved sentence backing an inline edit, if any."""
        learner = self._page._learner
        if learner is None:
            return None
        nav = self._page._nav
        ref = nav.ref_for_number(row.number)
        owner = learner.of(row.spoken_language or None)
        stores = dict.fromkeys((owner.vocabulary, learner.vocabulary))
        found = next(
            (
                (store, saved)
                for store in stores
                for saved in store.sentences_saved_in(ref.session_id)
                if saved.line_number == ref.line_number
                and saved.heard_original.strip() == row.original.strip()
            ),
            None,
        )
        if found is None:
            return None
        sentence = found[1]
        if sentence.id not in nav.saved_cards:
            nav.sentences[sentence.id] = sentence
            nav.refresh_saved_marks()
        return found

    def open_editor(self) -> None:
        """Open the inline editor for the currently selected transcript line."""
        page = self._page
        if (row := self._current_row()) is None:
            return
        if not page._layout.split_review() and page._layout.saved_open:
            page._layout.show_tab(False)
        self.close_save_strip()
        self.editing_line = row
        saved = self.editing_sentence = self._saved_for_edit(row)
        sentence = saved[1] if saved is not None else None
        page.editor_original.blockSignals(True)
        page.editor_translation.blockSignals(True)
        if sentence is not None and sentence.edited:
            page.editor_original.setText(sentence.original)
            page.editor_translation.setText(sentence.translation)
        else:
            page.editor_original.setText(
                row.edited_original or row.edited or row.original
            )
            page.editor_translation.setText(row.corrected_translation)
        page.editor_original.blockSignals(False)
        page.editor_translation.blockSignals(False)
        self._edit_initial_original = page.editor_original.text().strip()
        self._edit_initial_translation = page.editor_translation.text().strip()
        self._edit_language_touched = False
        lang_pick = row.spoken_language or ""
        idx = page.editor_language.findData(lang_pick)
        page.editor_language.setCurrentIndex(max(0, idx))
        page.editor_stale_hint.hide()
        page.as_heard.setText(_tr("As heard: {line}").format(line=row.original))
        page.fix_transcript.setChecked(True)
        page.fix_transcript.setEnabled(saved is not None)
        page.restore_edit.setVisible(
            row.has_edit or (sentence is not None and sentence.edited)
        )
        page.editor.show()
        page.editor_original.setFocus()

    def close_save_strip(self) -> None:
        """Close any mounted Save Strip and restore hover behavior."""
        page = self._page
        if (strip := page.save_strip) is not None and self._is_valid(strip):
            strip.close_strip()
        page.save_strip = None
        if self._is_valid(page._save_strip_host):
            page._save_strip_host.hide()
        if self._is_valid(page.transcript):
            page.transcript._state.set_hover_suppressed(False)

    def sentence_for_row(self, row: SessionLine) -> SavedSentence | None:
        """Return the saved sentence associated with ``row``, if any."""
        nav = self._page._nav
        ref = nav.ref_for_number(row.number)
        if self._page._learner is not None and (saved := nav.bookmarked_rows.get(ref)):
            return saved
        return next(
            (
                s
                for s in nav.sentences.values()
                if s.session_id == ref.session_id and s.line_number == ref.line_number
            ),
            None,
        )

    def adjust_current_line(self) -> None:
        """Open the Save Strip in Adjust mode for the selected saved line."""
        if (row := self._current_row()) is not None and (
            sentence := self.sentence_for_row(row)
        ) is not None:
            self._page.adjust_sentence(sentence.id)

    def cancel_edit(self) -> None:
        """Dismiss the inline editor and return focus to the transcript."""
        self.editing_line = None
        self.editing_sentence = None
        self._page.editor.hide()
        self._page.transcript.setFocus()

    def reload_line(self, ref: LineRef) -> bool:
        """Refresh a single archive line after an external edit."""
        page = self._page
        nav = page._nav
        number = (
            page._group.number(ref.session_id, ref.line_number)
            if page._group is not None
            else ref.line_number
            if ref.session_id == page.header.id
            else None
        )
        if number is None or number not in nav.indexes_by_number:
            return False
        found = page.archive.lines_for_refs([ref])
        if not found:
            return False
        index = nav.indexes_by_number[number]
        self.showing_heard.discard(number)
        nav.lines[index] = replace(found[0], number=number)
        if (item := page.transcript.item(index)) is not None:
            page._playback.paint_line(item, number)
        nav.refresh_saved_marks()
        self.selected_line(page.transcript.currentRow())
        return True

    def restore_edit(self) -> None:
        """Restore an edited line and/or saved sentence back to as-heard text."""
        page = self._page
        nav = page._nav
        row = self.editing_line
        if row is None:
            return
        saved = self.editing_sentence
        if saved is not None:
            vocabulary, sentence = saved
            if vocabulary.sentence(sentence.id) is not None:
                vocabulary.restore_as_heard(sentence.id)
        ref = nav.ref_for_number(row.number)
        if row.has_edit:
            page.archive.restore_line(ref.session_id, ref.line_number)
            if page._group is not None:
                page._group.edited()
            page.line_edited.emit(ref, None)
        index = nav.indexes_by_number.get(row.number, -1)
        item = page.transcript.item(index)
        if item is not None:
            nav.lines[index] = replace(
                row,
                edited=None,
                edited_original=None,
                edited_translation=None,
                edited_at=None,
            )
            self.showing_heard.discard(row.number)
            item.setData(False, EDITED_COPY_ROLE)
            item.setToolTip("")
            page._playback.paint_line(item, row.number)
            self.selected_line(page.transcript.currentRow())
        if saved is not None and saved[1].id in nav.saved_cards:
            nav.saved_cards[saved[1].id].setText(
                two_line(row.original, row.translation)
            )
        else:
            self.mark_saved_cards(row.number, row.original, row.translation, suffix="")
        page._saved_rail.sync_saved_visibility()
        self.cancel_edit()

    def save_edit(self) -> None:
        """Persist inline edits to the saved sentence and optionally the archive line."""
        page = self._page
        nav = page._nav
        row = self.editing_line
        if row is None:
            return
        original, translation = (
            page.editor_original.text(),
            page.editor_translation.text(),
        )
        saved = self.editing_sentence
        if saved is not None:
            original, translation = original.strip(), translation.strip()
            if not original and not translation:
                return
            vocabulary, sentence = saved
            if vocabulary.sentence(sentence.id) is None:
                return
            vocabulary.edit_sentence(sentence.id, original, translation)
        fix = page.fix_transcript.isChecked()
        index = nav.indexes_by_number.get(row.number, -1)
        item = page.transcript.item(index)
        if fix:
            edited_at = datetime.now(UTC).isoformat()
            ref = nav.ref_for_number(row.number)
            chosen_lang = str(page.editor_language.currentData() or "").strip()
            detected_lang = infer_edited_language(original) or ""
            new_lang = chosen_lang or detected_lang or row.spoken_language
            page.archive.edit_line(
                ref.session_id,
                ref.line_number,
                original,
                translation,
                edited_at,
                spoken_language=new_lang or None,
            )
            if page._group is not None:
                page._group.edited()
            page.line_edited.emit(ref, (original, translation))
            if item is not None:
                self.showing_heard.discard(row.number)
                nav.lines[index] = replace(
                    row,
                    edited_original=original,
                    edited_translation=translation,
                    edited_at=edited_at,
                    spoken_language=new_lang,
                )
            if saved is None:
                self.mark_saved_cards(row.number, original, translation)
        if item is not None:
            item.setData(not fix and saved is not None, EDITED_COPY_ROLE)
            page._playback.paint_line(item, row.number)
            if not fix and saved is not None:
                item.setToolTip(
                    _tr("The saved copy was edited; the transcript stays as heard.")
                )
            self.selected_line(page.transcript.currentRow())
        if saved is not None:
            suffix = f" · {edited_mark()}" if fix else _tr(" · edited copy")
            nav.saved_cards[saved[1].id].setText(
                two_line(original, translation) + suffix
            )
        page._saved_rail.sync_saved_visibility()
        self.editing_line = None
        self.editing_sentence = None
        page.editor.hide()

    def mark_saved_cards(
        self, number: int, original: str, translation: str, *, suffix: str | None = None
    ) -> None:
        """Update mark-derived saved cards when an archive line changes."""
        nav = self._page._nav
        if not nav.saved_from_marks:
            return
        tag = f" · {edited_mark()}" if suffix is None else suffix
        for index, mark in enumerate(nav.marks):
            if mark.line != number:
                continue
            card = self._page.saved.item(index)
            if card is None:
                continue
            if mark.kind == "sentence":
                card.setText(two_line(original, translation) + tag)
            elif tag and not card.text().endswith(tag):
                card.setText(card.text() + tag)
