"""Thin surface controllers mounting the Save Strip across app views (3055)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QCoreApplication, QPoint, QRect
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid

from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.ports.history import LineRef, SessionIndex, SessionLine
from polyglotic_desktop.ui_next.copying import saved_feedback
from polyglotic_desktop.ui_next.line_actions import LineSpeaker
from polyglotic_desktop.ui_next.save_strip import (
    ExactTranslator,
    SaveStripWidget,
    commit_strip_save,
)
from polyglotic_desktop.ui_next.sentence_card import retry_sentence_save
from polyglotic_desktop.ui_next.toast import show_toast
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.save_strip import (
    SaveStripState,
    StripLine,
    StripSavePayload,
    build_strip_lines_from_caption_lines,
    build_strip_lines_from_sentence,
    build_strip_lines_from_session,
    sentence_bounds,
)
from polyglotic_desktop.ui_next.views.scroll import Anchor
from polyglotic_desktop.ui_next.views.sentences import saved_key
from polyglotic_desktop.ui_next.views.transcript import TranscriptEdit

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.session_page import SessionPage
    from polyglotic_desktop.ui_next.side_panel import SidePanel
    from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow


def _parse_line_number(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def session_context_lines(
    sentence: SavedSentence,
    history: SessionIndex | None,
    *,
    context_before: int = 2,
    context_after: int = 2,
) -> list[StripLine]:
    """Load surrounding archived lines for Adjust, falling back to sentence parts."""
    if (
        history is not None
        and sentence.session_id is not None
        and sentence.line_number is not None
    ):
        start_num = _parse_line_number(sentence.start_line_id) or sentence.line_number
        end_num = _parse_line_number(sentence.end_line_id) or start_num
        span = max(1, end_num - start_num + 1)
        try:
            before = history.lines_before(
                sentence.session_id, start_num, limit=context_before
            )
            at_and_after = history.open_at(
                sentence.session_id, start_num, limit=span + context_after
            )
        except Exception:  # noqa: BLE001 - archive unavailable
            before, at_and_after = [], []
        by_num: dict[int, SessionLine] = {}
        for row in (*before, *at_and_after):
            by_num[row.number] = row
        ordered = [by_num[n] for n in sorted(by_num)]
        if ordered:
            return build_strip_lines_from_session(
                ordered, translation_language=sentence.translation_language
            )
    return build_strip_lines_from_sentence(sentence)


def place_strip_in_caption_window(
    window: CaptionWindow, strip: SaveStripWidget, anchor_key: int | None
) -> None:
    """Position `strip` non-modally under `anchor_key` inside `window`."""
    rect = window.caption_rect()
    margin = 8
    width = max(240, rect.width() - 2 * margin)
    strip.setFixedWidth(width)
    strip.adjustSize()
    height = min(max(strip.sizeHint().height(), 140), max(140, rect.height() - 16))
    y = rect.bottom() - height - margin
    if anchor_key is not None:
        for line, _, line_rect in window.placed():
            if line.key == anchor_key:
                below = round(line_rect.bottom()) + window.canvas.y() + 6
                if below + height <= rect.bottom() - margin:
                    y = below
                break
    y = max(rect.top() + margin, min(y, rect.bottom() - height - margin))
    strip.setGeometry(QRect(rect.left() + margin, y, width, height))
    strip.raise_()
    if window.pill.isVisible():
        window.pill.raise_()


def _pause_scroll(
    scroll: Any, lines: Sequence[Line], anchor_key: int | None = None
) -> tuple[bool, bool]:
    """Pause live following while the Save Strip is open."""
    was_following = bool(scroll.following)
    old_sticky = bool(scroll.sticky)
    if was_following and lines:
        scroll.sticky = True
        key = anchor_key if anchor_key is not None else lines[-1].key
        scroll.anchor = Anchor(key, 0.0)
    return was_following, old_sticky


def open_caption_window_strip(
    window: CaptionWindow,
    *,
    line_key: int | None = None,
    char_selection: tuple[int, int, int, int] | None = None,
    sentence: SavedSentence | None = None,
    at: QPoint | None = None,
) -> SaveStripWidget | None:
    """Open the Save Strip inside `CaptionWindow`."""
    if window.learner is None:
        return None
    window.close_save_strip()
    finished = window._finished_lines()
    if not finished:
        return None
    if line_key is not None:
        raw_target = next((ln for ln in finished if ln.key == line_key), None)
        if raw_target is not None and saved_key(raw_target) in window._saving_lines:
            return None
    strip_lines = build_strip_lines_from_caption_lines(
        finished,
        speaker=window._speaker,
        line_for=window.line_for,
        archive_row_for=window.archive_row_for,
        caption_of=window.view.caption,
    )
    if not strip_lines:
        return None
    state: SaveStripState | None = None
    if char_selection is not None:
        state = SaveStripState.from_char_selection(strip_lines, *char_selection)
    elif sentence is not None:
        state = SaveStripState.from_saved_sentence(strip_lines, sentence)
    else:
        anchor_idx = next(
            (i for i, ln in enumerate(strip_lines) if ln.line_key == line_key),
            len(strip_lines) - 1,
        )
        start, end = sentence_bounds(strip_lines, anchor_idx)
        state = SaveStripState.from_bounds(strip_lines, start, end)
    if state is None:
        return None

    anchor = state.end_word.line_key
    was_following, old_sticky = _pause_scroll(window.view.scroll, finished, anchor)
    window._refresh()

    strip = SaveStripWidget(
        state,
        window,
        line_speaker=window.line_speaker,
        exact_translator=getattr(window, "exact_translator", None),
    )
    window.save_strip = strip
    line_by_key = {ln.key: ln for ln in finished}

    def on_saved(payload: StripSavePayload) -> None:
        learner = window.learner
        if learner is None:
            return
        lang = payload.language or None
        touched_raws = [
            raw
            for touched in state.touched_lines()
            if (raw := line_by_key.get(touched.line_key)) is not None
        ]
        occurrence_keys = [saved_key(raw) for raw in touched_raws]

        def start() -> None:
            if any(k in window._saving_lines for k in occurrence_keys):
                return
            for k in occurrence_keys:
                window._saving_lines.add(k)
            if window.sentence_vocabulary is None:
                keep(learner.of(lang).vocabulary)
            else:
                window.sentence_vocabulary(lang, keep)

        def keep(vocabulary: Vocabulary | None) -> None:
            for k in occurrence_keys:
                window._saving_lines.discard(k)
            if vocabulary is None:
                retry_sentence_save(window, at, start)
                return
            saved = commit_strip_save(vocabulary, payload)
            for k in occurrence_keys:
                window._saved_occurrences[k] = (vocabulary, saved.id)
            window._bookmarks.changed.emit()
            if isValid(window):
                window.line_saved.emit()
                show_toast(
                    "{saved} — {open}".format(
                        saved=saved_feedback(),
                        open=QCoreApplication.translate(
                            "SidePanel", "Open in Polyglotic"
                        ),
                    ),
                    window,
                    at,
                    action=lambda: window.saved_sentence_wanted.emit(
                        payload.language, saved.id
                    ),
                )

        start()

    def on_closed() -> None:
        if window.save_strip is strip:
            window.save_strip = None
        window.view.scroll.sticky = old_sticky
        if was_following:
            window._follow_live()
        else:
            window._refresh()
        strip.deleteLater()

    strip.saved.connect(on_saved)
    strip.closed.connect(on_closed)
    place_strip_in_caption_window(window, strip, anchor)
    strip.show()
    if char_selection is None:
        strip.setFocus()
    return strip


def open_transcript_window_strip(
    window: TranscriptWindow,
    *,
    line_key: int | None = None,
    char_selection: tuple[int, int, int, int] | None = None,
    sentence: SavedSentence | None = None,
) -> SaveStripWidget | None:
    """Open the Save Strip inside `TranscriptWindow`'s inline editor slot."""
    if window.list.learner is None:
        return None
    window.close_save_strip()
    all_lines = [ln for ln in window.transcript.all_lines if not ln.live]
    if not all_lines:
        return None
    if line_key is not None:
        raw_target = next((ln for ln in all_lines if ln.key == line_key), None)
        if (
            raw_target is not None
            and saved_key(raw_target) in window.list._saving_lines
        ):
            return None
    editing = window.list.editing
    edit_for = editing._host.edit_for if editing is not None else None
    strip_lines = build_strip_lines_from_caption_lines(
        all_lines,
        speaker=window.list._speaker,
        edit_for=edit_for,
        line_for=window.list.line_for,
        archive_row_for=window.list.archive_row_for,
        caption_of=window.transcript.captions.caption,
    )
    if not strip_lines:
        return None
    state: SaveStripState | None = None
    if char_selection is not None:
        state = SaveStripState.from_char_selection(strip_lines, *char_selection)
    elif sentence is not None:
        state = SaveStripState.from_saved_sentence(strip_lines, sentence)
    else:
        anchor_idx = next(
            (i for i, ln in enumerate(strip_lines) if ln.line_key == line_key),
            len(strip_lines) - 1,
        )
        start, end = sentence_bounds(strip_lines, anchor_idx)
        state = SaveStripState.from_bounds(strip_lines, start, end)
    if state is None:
        return None

    was_following, old_sticky = _pause_scroll(
        window.transcript.scroll, all_lines, state.start_word.line_key
    )
    window.refresh()

    strip = SaveStripWidget(
        state,
        window,
        line_speaker=window.list.line_speaker,
        exact_translator=getattr(window, "exact_translator", None),
    )
    window.save_strip = strip
    raw_by_key = {ln.key: ln for ln in all_lines}

    def on_lines_edited(changed: list[StripLine]) -> None:
        if editing is None:
            return
        for item in changed:
            raw = raw_by_key.get(item.line_key)
            if raw is None:
                continue
            if item.edited:
                editing._host.set_edit(
                    raw, TranscriptEdit(item.original, item.translation, True)
                )
            else:
                editing._host.set_edit(raw, None)
            ref = window.list.line_for(raw.caption_id)
            if ref is not None and editing.persist is not None:
                editing.persist(
                    ref, (item.original, item.translation) if item.edited else None
                )
        editing.changed()

    def on_saved(payload: StripSavePayload) -> None:
        learner = window.list.learner
        if learner is None:
            return
        lang = payload.language or None
        touched_raws = [
            raw
            for touched in state.touched_lines()
            if (raw := raw_by_key.get(touched.line_key)) is not None
        ]
        occurrence_keys = [saved_key(raw) for raw in touched_raws]

        def start() -> None:
            if any(k in window.list._saving_lines for k in occurrence_keys):
                return
            for k in occurrence_keys:
                window.list._saving_lines.add(k)
            if window.list.sentence_vocabulary is None:
                keep(learner.of(lang).vocabulary)
            else:
                window.list.sentence_vocabulary(lang, keep)

        def keep(vocabulary: Vocabulary | None) -> None:
            for k in occurrence_keys:
                window.list._saving_lines.discard(k)
            if vocabulary is None:
                retry_sentence_save(window.list, QCursor.pos(), start)
                return
            saved = commit_strip_save(vocabulary, payload)
            for k in occurrence_keys:
                window.list._saved_occurrences[k] = (vocabulary, saved.id)
                window.list._undo_keys.discard(k)
                if window.list._undo_key == k:
                    window.list._undo_key = None
            window.list._bookmarks.changed.emit()

        start()

    def on_closed() -> None:
        if window.save_strip is strip:
            window.save_strip = None
        strip.hide()
        strip.setParent(None)
        strip.deleteLater()
        window.transcript.scroll.sticky = old_sticky
        if was_following:
            window.transcript.scroll.follow()
        window.refresh()
        window.list.repaint()
        window.list._place_line_actions()

    strip.lines_edited.connect(on_lines_edited)
    strip.saved.connect(on_saved)
    strip.closed.connect(on_closed)
    window.mount_editor(strip)
    strip.show()
    strip.setFocus()
    return strip


def open_adjust_strip(
    parent: QWidget,
    sentence: SavedSentence,
    vocabulary: Vocabulary,
    *,
    strip_lines: Sequence[StripLine],
    mount: Callable[[SaveStripWidget], None],
    on_saved: Callable[[SavedSentence], None] | None = None,
    on_closed: Callable[[], None] | None = None,
    on_lines_edited: Callable[[list[StripLine]], None] | None = None,
    line_speaker: LineSpeaker | None = None,
    exact_translator: ExactTranslator | None = None,
) -> SaveStripWidget | None:
    """Open the Save Strip in Adjust mode (`Save changes` updates in place)."""
    if not strip_lines:
        return None
    state = SaveStripState.from_saved_sentence(strip_lines, sentence)
    strip = SaveStripWidget(
        state,
        parent,
        line_speaker=line_speaker,
        exact_translator=exact_translator,
    )

    def _commit(payload: StripSavePayload) -> None:
        updated = commit_strip_save(vocabulary, payload)
        if on_saved is not None:
            on_saved(updated)

    def _done() -> None:
        if on_closed is not None:
            on_closed()
        strip.setParent(None)
        strip.deleteLater()

    def _cancelled() -> None:
        while strip.state.can_undo_edit:
            strip.undo_edit()

    strip.saved.connect(_commit)
    strip.cancelled.connect(_cancelled)
    strip.closed.connect(_done)
    if on_lines_edited is not None:
        strip.lines_edited.connect(on_lines_edited)
    mount(strip)
    strip.show()
    strip.setFocus()
    return strip


def adjust_side_panel_line(panel: SidePanel, line: Line) -> SaveStripWidget | None:
    """Open the Save Strip in Adjust mode for a SidePanel SavedCard (3055/3218)."""
    occ = panel.canvas._saved_occurrences.get(saved_key(line))
    if occ is None:
        return None
    vocab, sentence_id = occ
    sentence = vocab.sentence(sentence_id)
    if sentence is None:
        return None
    panel.close_save_strip()
    all_lines = [
        panel.model.raw_line(ln.key) or ln
        for ln in panel.model.all_lines
        if not ln.live
    ]

    def archive_row_for(ref: LineRef) -> SessionLine | None:
        if panel.recordings is not None:
            try:
                rows = panel.recordings.open_at(
                    ref.session_id, ref.line_number, limit=1
                )
            except Exception:  # noqa: BLE001 - archive unavailable
                rows = []
            if rows and rows[0].number == ref.line_number:
                return rows[0]
        return panel.canvas.archive_row_for(ref)

    strip_lines = build_strip_lines_from_caption_lines(
        all_lines,
        speaker=panel.canvas._speaker,
        edit_for=panel.model.edit_for,
        line_for=panel.canvas.line_for,
        archive_row_for=archive_row_for,
        caption_of=panel.model.captions.caption,
    )
    raw_by_key = {ln.key: ln for ln in all_lines}

    def on_lines_edited(changed: list[StripLine]) -> None:
        editing = panel.canvas.editing
        for item in changed:
            raw = raw_by_key.get(item.line_key)
            if raw is None:
                continue
            edit_val = (
                TranscriptEdit(item.original, item.translation, True)
                if item.edited
                else None
            )
            if editing is not None:
                editing._host.set_edit(raw, edit_val)
            else:
                panel.model.set_edit(raw, edit_val)
            ref = panel.canvas.line_for(raw.caption_id)
            if ref is not None:
                if editing is not None and editing.persist is not None:
                    editing.persist(
                        ref,
                        (item.original, item.translation) if item.edited else None,
                    )
                elif panel.recordings is not None:
                    if item.edited:
                        panel.recordings.edit_line(
                            ref.session_id,
                            ref.line_number,
                            item.original,
                            item.translation,
                            datetime.now(UTC).isoformat(),
                        )
                    else:
                        panel.recordings.restore_line(ref.session_id, ref.line_number)
        if editing is not None:
            editing.changed()
        panel.refresh()

    def on_saved(updated: SavedSentence) -> None:
        strip = panel.save_strip
        if strip is not None:
            occurrences = panel.canvas._saved_occurrences
            for other_key, (other_vocab, other_id) in list(occurrences.items()):
                if other_id == updated.id and other_vocab is vocab:
                    occurrences.pop(other_key, None)
            for touched in strip.state.touched_lines():
                raw = raw_by_key.get(touched.line_key)
                if raw is None:
                    continue
                key = saved_key(raw)
                occurrences[key] = (vocab, updated.id)
                panel.canvas._undo_keys.discard(key)
                if panel.canvas._undo_key == key:
                    panel.canvas._undo_key = None
            panel.canvas._bookmarks.changed.emit()
        panel.refresh()

    panel.save_strip = open_adjust_strip(
        panel,
        sentence,
        vocab,
        strip_lines=strip_lines,
        mount=panel.mount_editor,
        on_saved=on_saved,
        on_closed=lambda: setattr(panel, "save_strip", None),
        on_lines_edited=on_lines_edited,
        line_speaker=panel.canvas.line_speaker,
    )
    return panel.save_strip


def adjust_session_page_sentence(
    page: SessionPage, sentence_id: str
) -> SaveStripWidget | None:
    """Reopen the Save Strip in Adjust mode for a saved sentence in `SessionPage`."""
    sentence = page._sentences.get(sentence_id)
    learner = page._learner
    if sentence is None or learner is None:
        return None
    vocab = learner.of(sentence.spoken_language or None).vocabulary
    if vocab.sentence(sentence.id) is None:
        vocab = learner.vocabulary
    if vocab.sentence(sentence.id) is None:
        return None
    page.close_save_strip()
    strip_lines = session_context_lines(sentence, page.archive)

    def on_lines_edited(changed: list[StripLine]) -> None:
        for item in changed:
            if item.session_id is None or item.line_number is None:
                continue
            display_number = (
                page._group.number(item.session_id, item.line_number)
                if page._group is not None
                else item.line_number
            )
            if item.edited:
                edited_at = datetime.now(UTC).isoformat()
                page.archive.edit_line(
                    item.session_id,
                    item.line_number,
                    item.original,
                    item.translation,
                    edited_at,
                )
            else:
                edited_at = None
                page.archive.restore_line(item.session_id, item.line_number)
            if page._group is not None:
                page._group.edited()
            if display_number is None:
                continue
            index = page._indexes_by_number.get(display_number, -1)
            if index < 0:
                continue
            row = page._lines[index]
            page._showing_heard.discard(display_number)
            if item.edited:
                page._lines[index] = replace(
                    row,
                    edited_original=item.original,
                    edited_translation=item.translation,
                    edited_at=edited_at,
                )
            else:
                page._lines[index] = replace(
                    row,
                    edited=None,
                    edited_original=None,
                    edited_translation=None,
                    edited_at=None,
                )
            widget = page.transcript.item(index)
            if widget is not None:
                page._paint_line(widget, display_number)
        page._selected(page.transcript.currentRow())

    def on_saved(updated: SavedSentence) -> None:
        page._sentences[updated.id] = updated
        page._saved_sentence_lines = tuple(
            number
            for s in page._sentences.values()
            if (number := page._sentence_number(s)) is not None
        )
        if (card := page._saved_cards.get(updated.id)) is not None:
            card.setText(page._two_line(updated.original, updated.translation))
        page.refresh_saved_marks()

    def mount_strip(strip: SaveStripWidget) -> None:
        page._save_strip_slot.addWidget(strip)
        page._save_strip_host.show()

    def on_closed() -> None:
        page.save_strip = None
        page._save_strip_host.hide()

    page.save_strip = open_adjust_strip(
        page._save_strip_host,
        sentence,
        vocab,
        strip_lines=strip_lines,
        mount=mount_strip,
        on_saved=on_saved,
        on_closed=on_closed,
        on_lines_edited=on_lines_edited,
        line_speaker=page.transcript.line_speaker,
    )
    return page.save_strip
