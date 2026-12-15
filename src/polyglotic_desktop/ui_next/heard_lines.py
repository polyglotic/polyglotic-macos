"""Words' word detail (2874, 1017 §3): its Back button, and the kept
session lines a saved word was heard in (DECISIONS #348), under the saved
sentences that hold it.

Each line has Listen and Show in transcript, the line actions every surface
declares (`line_actions`). History writes the links on its own worker
(`app.sessions`); this only reads the newest few when a word opens.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Collection, Sequence
from datetime import datetime
from logging import getLogger

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared import EntryId, WordStatus
from polyglotic_desktop.core.shared.genders import gender_tag
from polyglotic_desktop.ports.dictionary import Example
from polyglotic_desktop.ports.history import HeardLine, SessionIndex, SessionLine
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import Card, Flow, GlyphButton, label
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.language_tags import LanguageTag, spoken_tag_text
from polyglotic_desktop.ui_next.line_actions import (
    LineSpeaker,
    LocalKeys,
    bind_window_keys,
    edited_mark,
    key_tooltip,
    more_actions_text,
)
from polyglotic_desktop.ui_next.line_karaoke import heard_listen_button
from polyglotic_desktop.ui_next.saved_sentence_readings import (
    DEFAULT_READING_APPEARANCE,
    ReadingSentenceLabel,
)
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.history_tiles import archive_source_name
from polyglotic_desktop.ui_next.views.words import WordText
from polyglotic_desktop.ui_next.word_speech import WordSpeech

log = getLogger(__name__)


def _tr(text: str) -> str:
    return QApplication.translate("Words", text)


class SourceLink(QLabel):
    """A quiet source line that opens the transcript at its line when clicked."""

    def __init__(
        self,
        text: str,
        on_activate: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self._on_activate = on_activate
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setProperty("role", "Faint")
        self.setProperty("sourceLink", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        show = QApplication.translate("LineActions", "Show in transcript")
        self.setToolTip(show)
        self.setAccessibleName(f"{text} — {show}" if text else show)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self._on_activate()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._on_activate()
            event.accept()
            return
        super().keyPressEvent(event)


def _format_when(iso: str) -> str:
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ""


def heard_source_text(heard: HeardLine) -> str:
    """Format a kept line's source label and local timestamp."""
    source = heard.session_title.strip() or (
        archive_source_name(heard.source_id) if heard.source_id else ""
    )
    when = _format_when(heard.heard_at or heard.line.at)
    text = " · ".join(p for p in (source, when) if p)
    if text:
        return text
    if heard.line.session_id:
        return QApplication.translate("LineActions", "Show in transcript")
    return _tr("Saved")


def back_button(back: Callable[[], None]) -> tuple[QPushButton, QHBoxLayout]:
    """The word detail's Back, hidden until a word opens, on its own line."""
    text = QApplication.translate("TranscriptWindow", "Back")  # one "Back"
    button = QPushButton(text)
    button.setObjectName("words.word_back")
    button.setProperty("kind", "ghost")
    button.setAccessibleName(text)
    button.clicked.connect(lambda _=False: back())
    button.hide()
    line = QHBoxLayout()
    line.addWidget(button)
    line.addStretch(1)
    return button, line


class HeardLines(QWidget):
    """The kept lines for one opened word, saved-from first, then newest; each once."""

    links_wanted = Signal(bool)

    def __init__(
        self, parent: QWidget | None = None, *, show_toggle: bool = False
    ) -> None:
        super().__init__(parent)
        self.setObjectName("words.heard_in")
        self.rows = QVBoxLayout(self)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(6)
        self.shown: list[HeardLine] = []
        self._show_toggle = show_toggle
        from polyglotic_desktop.ui_next.word_links_control import WordLinksToggle

        self._links = WordLinksToggle(CaptionLook())
        self.links_button: GlyphButton | None = None
        self._last_render: tuple[
            WordSpeech | None,
            str,
            Callable[[str, int], bool] | None,
            LineSpeaker | None,
        ] = (None, "", None, None)
        self.hide()

    def follow_look(self, look: CaptionLook) -> None:
        changed = self._links.sync(look)
        if self.links_button is not None:
            with QSignalBlocker(self.links_button):
                self.links_button.setChecked(self._links.is_on)
        if changed and self.shown:
            self._rebuild_rows()

    def _toggle_links(self, on: bool) -> None:
        self._links.toggle(bool(on))
        if self.shown:
            self._rebuild_rows()
        self.links_wanted.emit(bool(on))

    def open(
        self,
        history: SessionIndex | None,
        word: EntryId,
        skip: Collection[tuple[str | None, int | None]],
        speech: WordSpeech | None,
        language: str,
        opener: Callable[[str, int], bool] | None,
        *,
        saved_from: SavedWord | None = None,
        saved_sentences: Sequence[SavedSentence] = (),
        skip_texts: Collection[str] = (),
        line_speaker: LineSpeaker | None = None,
    ) -> None:
        """Read the word's newest kept lines (at most 10, a short indexed
        read) and show them; History off or unreadable shows none."""
        try:
            lines = [] if history is None else history.heard_in(word)
        except (OSError, sqlite3.Error):
            log.warning("Words could not read where a word was heard")
            lines = []
        if saved_sentences:
            from polyglotic_desktop.ui_next.views.sentence_links import (
                sentence_links_json,
            )

            extra = [
                HeardLine(
                    word,
                    SessionLine(
                        s.session_id or "",
                        s.line_number or 0,
                        s.saved_at.isoformat(),
                        s.original,
                        s.translation,
                        None,
                        spoken_language=s.spoken_language,
                        links_json=sentence_links_json(s),
                    ),
                    s.saved_at.isoformat(),
                    session_title=" · ".join(s.speakers),
                )
                for s in saved_sentences
            ]
        else:
            extra = []
        self.show_lines(
            [*extra, *lines],
            skip=skip,
            speech=speech,
            language=language,
            opener=opener,
            saved_from=saved_from,
            skip_texts=skip_texts,
            line_speaker=line_speaker,
        )

    def show_lines(
        self,
        lines: Sequence[HeardLine],
        *,
        skip: Collection[tuple[str | None, int | None]] = (),
        speech: WordSpeech | None = None,
        language: str = "",
        opener: Callable[[str, int], bool] | None = None,
        saved_from: SavedWord | None = None,
        skip_texts: Collection[str] = (),
        line_speaker: LineSpeaker | None = None,
    ) -> None:
        """Show the saved-from line first, then kept lines not already shown,
        each once (`skip`: session and line numbers; `skip_texts`: originals)."""
        self.clear()
        seen_refs: set[tuple[str | None, int | None]] = set(skip)
        seen_texts: set[str] = {t.strip() for t in skip_texts if t.strip()}
        ordered: list[HeardLine] = []
        source_sentence = (
            saved_from.source_sentence.strip()
            if saved_from is not None
            and saved_from.source_sentence.strip() != saved_from.headword.strip()
            else ""
        )
        if (
            source_sentence
            and source_sentence not in seen_texts
            and saved_from is not None
        ):
            matched = next(
                (
                    each
                    for each in lines
                    if (each.line.edited_original or each.line.original).strip()
                    == source_sentence
                    and (each.line.session_id, each.line.number) not in seen_refs
                ),
                None,
            )
            if matched is not None:
                ordered.append(matched)
                seen_refs.add((matched.line.session_id, matched.line.number))
            else:
                at = saved_from.saved_at.isoformat()
                ordered.append(
                    HeardLine(
                        saved_from.entry_id,
                        SessionLine(
                            "",
                            0,
                            at,
                            source_sentence,
                            saved_from.source_translation,
                            None,
                        ),
                        at,
                    )
                )
            seen_texts.add(source_sentence)
        for each in lines:
            ref = (each.line.session_id, each.line.number)
            text = (each.line.edited_original or each.line.original).strip()
            if ref in seen_refs or (text and text in seen_texts):
                continue
            seen_refs.add(ref)
            if text:
                seen_texts.add(text)
            ordered.append(each)
        self.shown = ordered
        self._last_render = (speech, language, opener, line_speaker)
        if not self.shown:
            return
        self._rebuild_rows()
        self.show()

    def _rebuild_rows(self) -> None:
        self.links_button = None
        while (item := self.rows.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        if not self.shown:
            return
        speech, language, opener, line_speaker = self._last_render
        has_paired = any(
            (
                h.line.edited_translation
                if h.line.edited_translation is not None
                else h.line.translation
            )
            for h in self.shown
        )
        if self._show_toggle and has_paired:
            from polyglotic_desktop.ui_next.word_links_control import word_links_button

            header = QWidget(self)
            row_layout = QHBoxLayout(header)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(8)
            row_layout.addWidget(label(_tr("Heard in"), "CardTitle"), 1)
            button = word_links_button(header, "words.heard_in.links")
            button.setChecked(self._links.is_on)
            button.clicked.connect(self._toggle_links)
            self.links_button = button
            row_layout.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
            self.rows.addWidget(header)
        else:
            self.rows.addWidget(label(_tr("Heard in"), "CardTitle"))
        for heard in self.shown:
            self.rows.addWidget(
                self._row(heard, speech, language, opener, line_speaker)
            )

    def clear(self) -> None:
        self.shown = []
        self.links_button = None
        while (item := self.rows.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self.hide()

    def _row(
        self,
        heard: HeardLine,
        speech: WordSpeech | None,
        language: str,
        opener: Callable[[str, int], bool] | None,
        line_speaker: LineSpeaker | None = None,
    ) -> QWidget:
        line = heard.line
        row = QWidget(self)
        row.setObjectName("words.heard_line")
        column = QVBoxLayout(row)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(3)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        said = line.edited_original or line.original
        translation = (
            line.edited_translation
            if line.edited_translation is not None
            else line.translation
        )
        from polyglotic_desktop.ui_next.views.panels import link_text_colours
        from polyglotic_desktop.ui_next.views.sentence_links import json_link_spans
        from polyglotic_desktop.ui_next.word_links_control import (
            DEFAULT_LINK_GAP_PX,
            DEFAULT_LINK_LINE_PX,
            PairedLinkOverlay,
            link_paint_spans,
        )

        look = self._links.look
        colour_original, colour_translation = link_text_colours(look)
        orig_links, trans_links = (
            json_link_spans(said, translation, line.links_json)
            if self._links.active and not line.has_edit and translation
            else ((), ())
        )
        orig_painted, trans_painted, link_colours = (
            link_paint_spans(
                orig_links,
                trans_links,
                style.current(),
                seed=abs(hash((line.session_id, line.number, said))),
            )
            if orig_links
            else ((), (), {})
        )
        underline = bool(look.word_links is WordLinks.COLOURS and orig_painted)
        arrows = bool(look.word_links is WordLinks.ARROWS and orig_painted)
        link_px = DEFAULT_LINK_LINE_PX
        underline_gap = DEFAULT_LINK_GAP_PX
        if orig_painted:
            text: QLabel = ReadingSentenceLabel(
                said,
                (),
                DEFAULT_READING_APPEARANCE,
                row,
                links=orig_painted,
                colour_words=colour_original,
                underline_links=underline,
                link_px=link_px,
                underline_gap=underline_gap,
            )
            text.setObjectName("words.heard_line.original")
        else:
            text = QLabel(said, row)
            text.setTextFormat(Qt.TextFormat.PlainText)
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        top.addWidget(text, 1)
        listen = heard_listen_button(
            row,
            said,
            line.spoken_language or language,
            line.session_id,
            line.number,
            line_speaker,
            speech,
        )
        top.addWidget(listen, 0, Qt.AlignmentFlag.AlignTop)
        column.addLayout(top)
        if translation:
            if arrows:
                column.addSpacing(style.px(10))
            if trans_painted:
                trans: QLabel = ReadingSentenceLabel(
                    translation,
                    (),
                    DEFAULT_READING_APPEARANCE,
                    row,
                    links=trans_painted,
                    colour_words=colour_translation,
                    underline_links=underline,
                    link_px=link_px,
                    underline_gap=underline_gap,
                    text_role="TEXT_DIM",
                )
                trans.setProperty("role", "Dim")
            else:
                trans = label(translation, "Dim", wrap=True)
            trans.setObjectName("words.heard_line.translation")
            column.addWidget(trans)
            if arrows:
                PairedLinkOverlay(
                    row, text, trans, orig_links, trans_links, link_colours
                )
        source_label = heard_source_text(heard)
        if opener is not None and line.session_id:
            show_line = opener
            sid, num = line.session_id, line.number

            def _open_heard() -> None:
                show_line(sid, num)

            source: QLabel = SourceLink(source_label, _open_heard, row)
        else:
            source = label(source_label, "Faint", wrap=True)
        source.setObjectName("words.heard_line.source")
        column.addWidget(source)
        return row


def _tatoeba_credit(author: str, number: int, licence: str) -> str:
    if not (author or number or licence):
        return ""
    return QApplication.translate(
        "SavedSentences",
        "{author} · Tatoeba #{number} · {licence}",
    ).format(author=author, number=number, licence=licence)


def example_credit_text(example: Example) -> str:
    """Single Tatoeba attribution line for an example pair (row 36)."""
    parts: list[str] = []
    if example.text:
        first = _tatoeba_credit(example.author, example.sentence_id, example.licence)
        if first:
            parts.append(first)
    if example.translation:
        second = _tatoeba_credit(
            example.translation_author,
            example.translation_sentence_id,
            example.translation_licence,
        )
        if second and second not in parts:
            parts.append(second)
    return " / ".join(parts)


def populate_examples(
    container: QWidget, layout: QVBoxLayout, examples: Sequence[Example]
) -> bool:
    """Render credited dictionary examples with one credit line per pair."""
    while (item := layout.takeAt(0)) is not None:
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
    if not examples:
        return False
    layout.addWidget(label(_tr("Examples"), "CardTitle"))
    for example in examples:
        card = QWidget(container)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(3)
        if example.text:
            sentence = QLabel(example.text, card)
            sentence.setObjectName("words.example.text")
            sentence.setTextFormat(Qt.TextFormat.PlainText)
            sentence.setWordWrap(True)
            sentence.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            card_layout.addWidget(sentence)
        if example.translation:
            translation = QLabel(example.translation, card)
            translation.setObjectName("words.example.translation")
            translation.setTextFormat(Qt.TextFormat.PlainText)
            translation.setWordWrap(True)
            translation.setProperty("role", "Dim")
            translation.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            card_layout.addWidget(translation)
        credit_text = example_credit_text(example)
        if credit_text:
            credit = QLabel(credit_text, card)
            credit.setObjectName("words.example.credit")
            credit.setTextFormat(Qt.TextFormat.PlainText)
            credit.setWordWrap(True)
            credit.setProperty("role", "Faint")
            card_layout.addWidget(credit)
        layout.addWidget(card)
    return True


class WordDetailView(QWidget):
    """Opened word view under Words (2909): headword, reading, meaning,
    Save and Known toggles, learner's note with pencil, one Heard in list,
    and dictionary examples. Back (or Alt+Left) returns to the list."""

    def __init__(
        self,
        on_back: Callable[[], None],
        on_toggle_save: Callable[[], None],
        on_toggle_known: Callable[[], None],
        on_toggle_ignore: Callable[[], None],
        on_edit_note: Callable[[], None],
        on_listen: Callable[[], None],
        on_find_in_history: Callable[[], None],
        parent: QWidget | None = None,
        *,
        local_keys: LocalKeys | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("words.word_detail")
        self._local_keys = local_keys or LocalKeys()
        self._on_back = on_back
        self._on_toggle_ignore = on_toggle_ignore
        self._on_find_in_history = on_find_in_history
        self._has_history_finder = False
        self._ignored = False
        self._menu: QMenu | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        self.back, back_line = back_button(on_back)
        layout.addLayout(back_line)
        self.back.show()
        self._sync_back_tooltip()
        self._local_keys.watch(self, self._sync_back_tooltip)
        bind_window_keys(self, self._local_keys, {WindowAction.BACK: on_back})

        self.card = Card()
        head = Flow(spacing=8, line_spacing=4)
        self.headword = label("", "StateTitle")
        self.headword.setObjectName("words.detail.headword")
        self.reading = label("", "Dim")
        self.reading.setObjectName("words.detail.reading")
        self.heard_badge = label("", "Faint")
        self.heard_badge.setObjectName("words.detail.heard")
        self.language_box = QHBoxLayout()
        self.language_box.setContentsMargins(0, 0, 0, 0)
        self._language_tag: LanguageTag | None = None
        head.addWidget(self.headword)
        head.addWidget(self.reading)
        head.addWidget(self.heard_badge)
        head.add_layout(self.language_box)
        self.card.add(head)

        # Your note above the unchanged dictionary meaning (row 105; visible when saved)
        self.note_row = QWidget(self)
        self.note_row.setObjectName("words.detail.note_row")
        note_layout = QHBoxLayout(self.note_row)
        note_layout.setContentsMargins(0, 2, 0, 2)
        note_layout.setSpacing(8)
        self.note_label = label("", wrap=True)
        self.note_label.setObjectName("words.detail.note")
        self.note_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.edit_note_button = GlyphButton(Glyph.EDIT, self.note_row)
        self.edit_note_button.setObjectName("words.detail.edit_note")
        self.edit_note_button.setProperty("kind", "icon")
        self.edit_note_button.setAccessibleName(_tr("Edit note"))
        self.edit_note_button.setToolTip(_tr("Edit note"))
        self.edit_note_button.clicked.connect(on_edit_note)
        note_layout.addWidget(self.note_label, 1)
        note_layout.addWidget(self.edit_note_button, 0, Qt.AlignmentFlag.AlignTop)
        self.card.add(self.note_row)

        self.meaning = label("", wrap=True)
        self.meaning.setObjectName("words.detail.meaning")
        self.card.add(self.meaning)

        actions = Flow(spacing=8)
        self.save_button = QPushButton(_tr("Save"))
        self.save_button.setObjectName("words.detail.save")
        self.save_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_button.clicked.connect(on_toggle_save)
        self.known_button = QPushButton(
            QApplication.translate("Words", "Known", "a button: mark the word known")
        )
        self.known_button.setObjectName("words.detail.known")
        self.known_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.known_button.clicked.connect(on_toggle_known)
        self.listen_button = GlyphButton(Glyph.PLAY, self)
        self.listen_button.setObjectName("words.detail.listen")
        self.listen_button.setProperty("kind", "icon")
        self.listen_button.setAccessibleName(
            QApplication.translate("LineActions", "Listen")
        )
        self.listen_button.setToolTip(QApplication.translate("LineActions", "Listen"))
        self.listen_button.clicked.connect(on_listen)
        self.more_button = GlyphButton(Glyph.MORE, self)
        self.more_button.setObjectName("words.detail.more")
        self.more_button.setProperty("kind", "icon")
        self.more_button.setAccessibleName(more_actions_text())
        self.more_button.setToolTip(more_actions_text())
        self.more_button.clicked.connect(self._open_menu)
        for btn in (
            self.save_button,
            self.known_button,
            self.listen_button,
            self.more_button,
        ):
            actions.addWidget(btn)
        self.card.add(actions)

        self.heard = HeardLines(self, show_toggle=True)
        self.card.add(self.heard)

        self.examples = QWidget(self)
        self.examples.setObjectName("words.detail.examples")
        self.example_rows = QVBoxLayout(self.examples)
        self.example_rows.setContentsMargins(0, 6, 0, 0)
        self.example_rows.setSpacing(6)
        self.examples.hide()
        self.card.add(self.examples)

        layout.addWidget(self.card)

    def _sync_back_tooltip(self) -> None:
        self.back.setToolTip(
            key_tooltip(
                self.back.accessibleName() or self.back.text(),
                self._local_keys.window_key_label(WindowAction.BACK),
            )
        )

    def _open_menu(self) -> None:
        if self._menu is not None:
            self._menu.close()
        menu = QMenu(self.more_button)
        self._menu = menu
        menu.setObjectName("words.detail_actions")
        find_action = menu.addAction(_tr("Find in History"), self._on_find_in_history)
        find_action.setObjectName("words.detail.find_in_history")
        find_action.setEnabled(self._has_history_finder)
        ignore_text = _tr("Mark unknown") if self._ignored else _tr("Ignore")
        ignore_action = menu.addAction(ignore_text, self._on_toggle_ignore)
        ignore_action.setObjectName("words.detail.ignore")
        menu.popup(self.more_button.mapToGlobal(self.more_button.rect().bottomLeft()))

    def populate(
        self,
        *,
        entry_id: EntryId,
        text: WordText | None,
        language: str,
        show_language_tag: bool,
        saved: SavedWord | None,
        status: WordStatus,
        heard_text: str,
        history: SessionIndex | None,
        saved_sentences: Sequence[SavedSentence],
        examples: Sequence[Example],
        speech: WordSpeech | None,
        opener: Callable[[str, int], bool] | None,
        has_history_finder: bool,
        line_speaker: LineSpeaker | None = None,
    ) -> None:
        self._has_history_finder = has_history_finder
        self._ignored = status is WordStatus.IGNORED
        self.headword.setText(text.headword if text else str(entry_id))
        gender = gender_tag(language, text.genders) if text and text.genders else ""
        reading = " · ".join(p for p in (gender, text.reading if text else "") if p)
        self.reading.setText(reading)
        self.reading.setVisible(bool(reading))
        self.meaning.setText(text.meaning if text else "")
        self.meaning.setVisible(bool(text and text.meaning))
        self.heard_badge.setText(heard_text)
        self.heard_badge.setVisible(bool(heard_text))

        if self._language_tag is not None:
            self.language_box.removeWidget(self._language_tag)
            self._language_tag.deleteLater()
            self._language_tag = None
        if show_language_tag and language:
            tag = LanguageTag(language, spoken_tag_text(language), self)
            tag.setObjectName("words.detail.language")
            self.language_box.addWidget(tag)
            self._language_tag = tag

        is_saved = saved is not None
        self.save_button.setText(f"✓ {_tr('Saved')}" if is_saved else _tr("Save"))
        self.save_button.setProperty("kind", "quiet" if is_saved else "primary")
        self.save_button.style().unpolish(self.save_button)
        self.save_button.style().polish(self.save_button)

        is_known = status is WordStatus.KNOWN
        known_text = QApplication.translate(
            "Words", "Known", "a button: mark the word known"
        )
        self.known_button.setText(f"✓ {known_text}" if is_known else known_text)
        self.known_button.setProperty("kind", "primary" if is_known else "quiet")
        self.known_button.style().unpolish(self.known_button)
        self.known_button.style().polish(self.known_button)

        self.listen_button.setEnabled(speech is not None and text is not None)

        self.note_row.setVisible(is_saved)
        if saved is not None:
            if saved.note:
                self.note_label.setText(f"{saved.note}  {edited_mark()}")
                self.note_label.setProperty("role", "")
            else:
                self.note_label.setText(_tr("Add your note"))
                self.note_label.setProperty("role", "Faint")
            self.note_label.style().unpolish(self.note_label)
            self.note_label.style().polish(self.note_label)

        self.heard.open(
            history,
            entry_id,
            (),
            speech,
            language,
            opener,
            saved_from=saved,
            saved_sentences=saved_sentences,
            line_speaker=line_speaker,
        )
        self._show_examples(examples)

    def _show_examples(self, examples: Sequence[Example]) -> None:
        self.examples.setVisible(
            populate_examples(self.examples, self.example_rows, examples)
        )
