"""A rendered, selectable row in the Saved sentences list."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.lexicon.readings import Reading
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.display import (
    RowKind,
    WordLinks,
)
from polyglotic_desktop.core.listening.read_aloud import Stretch
from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import label
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.heard_lines import SourceLink
from polyglotic_desktop.ui_next.language_tags import LanguageTag
from polyglotic_desktop.ui_next.line_actions import (
    LineAction,
    LineActionKey,
    add_to_menu,
    edited_mark,
    listen_action,
    more_actions_text,
    order_line_actions,
    tool_button,
)
from polyglotic_desktop.ui_next.line_actions import actions as declared_line_actions
from polyglotic_desktop.ui_next.list_keys import (
    attach_row_clicks,
    copy_sentences_to_clipboard,
    set_widget_selected,
)
from polyglotic_desktop.ui_next.saved_sentence_readings import (
    DEFAULT_READING_APPEARANCE,
    ReadingAppearance,
    ReadingSentenceLabel,
)
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.sentences import SideAloud
from polyglotic_desktop.ui_next.word_speech import WordSpeech

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.word_links_control import PairedLinkOverlay

CARD_INSET_PX = tunable(
    "saved_sentence_card_inset_px",
    8,
    "px",
    (4, 20),
    source="2884 saved sentence cards: space between the border and controls",
)
TEXT_GAP_PX = tunable(
    "saved_sentence_text_gap_px",
    5,
    "px",
    (2, 12),
    source="2884 saved sentence cards: visually separate the original and translation",
)
ORIGINAL_PX = tunable(
    "saved_sentence_original_px",
    16,
    "px",
    (12, 24),
    source="2884 saved sentence cards: distinguish the original from supporting text",
)


def _tr(text: str) -> str:
    return QApplication.translate("SavedSentences", text)


def saved_when(at: datetime) -> str:
    """When it was saved in local time, in the tester-requested fixed form."""
    return at.astimezone().strftime("%Y-%m-%d %H:%M")


type SentenceRowSource = tuple[
    SavedSentence,
    bool,
    str,
    str,
    tuple[Reading, ...],
    ReadingAppearance,
    CaptionLook | None,
]


def open_transcript(
    row: SentenceRow, opener: Callable[[str, int], bool] | None
) -> None:
    """Ask main to show the current saved occurrence in Transcript, if linked."""
    session, number = row.sentence.session_id, row.sentence.line_number
    if opener is not None and session is not None and number is not None:
        opener(session, number)


class _InlineEditKeys(QObject):
    """Handle Enter / Ctrl+Enter to save and Escape to cancel inside inline fields."""

    def __init__(
        self,
        parent: QObject,
        on_save: Callable[[], None],
        on_cancel: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self._on_save = on_save
        self._on_cancel = on_cancel

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.KeyPress or not isinstance(event, QKeyEvent):
            return False
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self._on_cancel()
            event.accept()
            return True
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and isinstance(
            watched, QLineEdit
        ):
            mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            if mods in (
                Qt.KeyboardModifier.NoModifier,
                Qt.KeyboardModifier.ControlModifier,
            ):
                self._on_save()
                event.accept()
                return True
        return False


class SentenceRow(QWidget):
    """A saved sentence with optional readings, an inline editor, and its
    spoken-language pill. Show in transcript and Copy sit in the actions menu."""

    def __init__(
        self,
        sentence: SavedSentence,
        when: str,
        parent: QWidget,
        speech: WordSpeech | None = None,
        language: str = "",
        can_show_in_transcript: bool = False,
        spoken_code: str = "",
        spoken_label: str = "",
        readings: Sequence[Reading] = (),
        reading_appearance: ReadingAppearance = DEFAULT_READING_APPEARANCE,
        has_clip: bool = False,
        look: CaptionLook | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("words.sentence")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._selected = False
        self.setProperty("selected", False)
        self.on_click: Callable[[SentenceRow, bool, bool], None] | None = None
        self.sentence = sentence
        self.sentence_id = sentence.id
        self.has_clip = has_clip
        self.source: SentenceRowSource | None = None
        self.speech = speech
        self.language = spoken_code or language
        self.side = SideAloud(
            RowKind.ORIGINAL,
            self.language,
            (Stretch(sentence.original, 0),),
            ((0, Words(RowKind.ORIGINAL, 0, 0, len(sentence.original))),),
        )

        has_line = sentence.session_id is not None and sentence.line_number is not None
        declared = declared_line_actions(
            saved=True,
            has_line=has_line and can_show_in_transcript,
            session_was_kept=can_show_in_transcript or not has_line,
            from_current_session=False,
            recording=has_clip,
        )
        prefix = self.objectName()

        _, play, copy, edit, show = declared
        self.remove = tool_button(
            LineAction(
                LineActionKey.DELETE, Glyph.DELETE, _tr("Delete"), QKeySequence()
            ),
            self,
            object_prefix=prefix,
        )
        self.play = tool_button(play, self, object_prefix=prefix)
        self.adjust = QPushButton(_tr("Adjust"), self)
        self.adjust.setObjectName(f"{prefix}.adjust")
        self.adjust.setProperty("kind", "quiet")
        self.adjust.setCursor(Qt.CursorShape.PointingHandCursor)
        self.adjust.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.edit = tool_button(edit, self, object_prefix=prefix)
        self.more = tool_button(
            LineAction(
                LineActionKey.MORE, Glyph.MORE, more_actions_text(), QKeySequence()
            ),
            self,
            object_prefix=prefix,
        )
        self.menu = QMenu(self.more)
        self.menu.setObjectName("words.sentence_actions")
        menu_items = {
            key: add_to_menu(self.menu, action, handler)
            for key, (action, handler) in order_line_actions(
                (
                    (LineActionKey.COPY, (copy, self._copy_sentence)),
                    (
                        LineActionKey.SHOW_IN_TRANSCRIPT,
                        (show, self._show_in_transcript),
                    ),
                ),
                extras=(LineActionKey.SHOW_IN_TRANSCRIPT,),
            )
        }
        self.copy = menu_items[LineActionKey.COPY]
        self.show_in_transcript = menu_items[LineActionKey.SHOW_IN_TRANSCRIPT]
        if not show.enabled:
            self.show_in_transcript.setText(f"{show.name} — {show.reason}")
        self.open_transcript: Callable[[], None] | None = None
        self.more.clicked.connect(self._open_menu)

        outer = QHBoxLayout(self)
        # Keep the selection wash flush with the search/sort edges (1515).
        inset = style.px(CARD_INSET_PX.value)
        outer.setContentsMargins(0, inset, 0, inset)
        outer.setSpacing(8)

        self._body = QVBoxLayout()
        self._body.setContentsMargins(0, 0, 0, 0)
        self._body.setSpacing(style.px(TEXT_GAP_PX.value))

        top = QHBoxLayout()
        top.setSpacing(8)
        speaker_colour = (
            "#7c9cff"
            if any(name.strip().casefold() == "you" for name in sentence.speakers)
            else None
        )
        from polyglotic_desktop.ui_next.views.panels import link_text_colours
        from polyglotic_desktop.ui_next.views.sentence_links import (
            sentence_link_spans,
            word_links_active,
        )
        from polyglotic_desktop.ui_next.word_links_control import (
            DEFAULT_LINK_GAP_PX,
            DEFAULT_LINK_LINE_PX,
            PairedLinkOverlay,
            link_paint_spans,
        )

        active_links = look is not None and word_links_active(look)
        colour_original, colour_translation = (
            link_text_colours(look) if look is not None else (False, False)
        )
        orig_links, trans_links = (
            sentence_link_spans(sentence)
            if active_links and look is not None
            else ((), ())
        )
        self._orig_links = orig_links
        self._trans_links = trans_links
        self._link_overlay: PairedLinkOverlay | None = None
        orig_painted, trans_painted, link_colours = (
            link_paint_spans(
                orig_links,
                trans_links,
                style.current(),
                seed=abs(hash(sentence.id)),
            )
            if orig_links
            else ((), (), {})
        )
        underline = bool(
            look is not None and look.word_links is WordLinks.COLOURS and orig_painted
        )
        arrows = bool(
            look is not None and look.word_links is WordLinks.ARROWS and orig_painted
        )
        link_px = DEFAULT_LINK_LINE_PX
        underline_gap = DEFAULT_LINK_GAP_PX
        self.original = ReadingSentenceLabel(
            sentence.original,
            readings,
            reading_appearance,
            self,
            speaker_colour=speaker_colour,
            links=orig_painted,
            colour_words=colour_original,
            underline_links=underline,
            link_px=link_px,
            underline_gap=underline_gap,
        )
        original_font = self.font()
        original_font.setPixelSize(style.px(ORIGINAL_PX.value))
        self.original.setFont(original_font)
        top.addWidget(self.original, 1, Qt.AlignmentFlag.AlignTop)
        self.edited = label(edited_mark(), "Faint")
        self.edited.setObjectName("words.sentence_edited")
        self.edited.setVisible(sentence.edited)
        top.addWidget(self.edited, 0, Qt.AlignmentFlag.AlignTop)
        for _key, control in order_line_actions(
            (
                (LineActionKey.LISTEN, self.play),
                (LineActionKey.EDIT, self.edit),
                (LineActionKey.ADJUST, self.adjust),
                (LineActionKey.DELETE, self.remove),
                (LineActionKey.MORE, self.more),
            ),
            extras=(LineActionKey.ADJUST, LineActionKey.DELETE, LineActionKey.MORE),
        ):
            top.addWidget(control, 0, Qt.AlignmentFlag.AlignTop)
        self._body.addLayout(top)

        self.translation: QLabel | None = None
        if sentence.translation:
            if arrows:
                self._body.addSpacing(style.px(10))
            if trans_painted and look is not None:
                self.translation = ReadingSentenceLabel(
                    sentence.translation,
                    (),
                    DEFAULT_READING_APPEARANCE,
                    self,
                    speaker_colour=speaker_colour,
                    links=trans_painted,
                    colour_words=colour_translation,
                    underline_links=underline,
                    link_px=link_px,
                    underline_gap=underline_gap,
                    text_role="TEXT_DIM",
                )
                self.translation.setProperty("role", "Dim")
            else:
                self.translation = label(sentence.translation, "Dim", wrap=True)
            self.translation.setObjectName("words.sentence_translation")
            self._body.addWidget(self.translation)
            if arrows:
                self._link_overlay = PairedLinkOverlay(
                    self,
                    self.original,
                    self.translation,
                    orig_links,
                    trans_links,
                    link_colours,
                )
        self.heard = label(
            _tr("As heard: {sentence}").format(sentence=sentence.heard_original),
            "Faint",
            wrap=True,
        )
        self.heard.setObjectName("words.sentence_heard")
        self.heard.setVisible(sentence.edited)
        self._body.addWidget(self.heard)

        self.editor: QWidget | None = None
        self._edit_original: QLineEdit | None = None
        self._edit_keys: _InlineEditKeys | None = None
        self._on_edit_cancel: Callable[[], None] | None = None
        self._editor_insert_index = self._body.count()

        about_line = QHBoxLayout()
        about_line.setSpacing(8)
        about = " · ".join(p for p in (*sentence.speakers, when) if p)
        self.about: QLabel = (
            SourceLink(about, self._show_in_transcript, self)
            if show.enabled
            else label(about, "Faint", wrap=True)
        )
        self.about.setObjectName("words.sentence_about")
        about_line.addWidget(self.about, 1)
        self.tts_label = label(_tr("Text-to-speech"), "Faint", copyable=False)
        self.tts_label.setParent(self)
        self.tts_label.setObjectName("words.sentence_tts")
        about_line.addWidget(self.tts_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.language_tag: LanguageTag | None = None
        if spoken_code and spoken_label:
            self.language_tag = LanguageTag(spoken_code, spoken_label, self)
            self.language_tag.setObjectName("words.sentence_language")
            about_line.addWidget(self.language_tag, 0, Qt.AlignmentFlag.AlignVCenter)
        self._body.addLayout(about_line)

        outer.addLayout(self._body, 1)
        self.tts_label.setVisible(not has_clip)
        self._click_filter = attach_row_clicks(
            self,
            (
                self.original,
                self.edited,
                self.translation,
                self.heard,
                None if show.enabled else self.about,
                self.tts_label,
                self.language_tag,
            ),
            lambda shift, ctrl: (
                self.on_click(self, shift, ctrl)
                if self.on_click is not None and not self.is_editing
                else None
            ),
        )

    @property
    def selected(self) -> bool:
        return self._selected

    @property
    def is_editing(self) -> bool:
        return self.editor is not None

    def set_selected(self, on: bool) -> None:
        self._selected = on
        set_widget_selected(self, on)

    def set_has_clip(self, has_clip: bool) -> None:
        """Show the Text-to-speech label only when no recorded clip was kept."""
        self.has_clip = has_clip
        self.tts_label.setVisible(not has_clip)
        if self.play.glyph is not Glyph.STOP:
            action = listen_action(False, recording=has_clip)
            self.play.setToolTip(action.tooltip)
            self.play.setAccessibleName(action.name)

    def _open_menu(self) -> None:
        self.menu.popup(self.more.mapToGlobal(self.more.rect().bottomLeft()))

    def _show_in_transcript(self) -> None:
        if self.open_transcript is not None:
            self.open_transcript()

    def _copy_sentence(self) -> None:
        copy_sentences_to_clipboard(self, (self.sentence,))

    def set_karaoke_span(self, span: tuple[int, int] | None) -> None:
        """Highlight the spoken original span and any linked translation span."""
        self.original.set_spoken_span(span)
        if isinstance(self.translation, ReadingSentenceLabel):
            from polyglotic_desktop.ui_next.views.sentence_links import (
                linked_translation_spans,
            )

            self.translation.set_spoken_spans(
                linked_translation_spans(self._orig_links, self._trans_links, span)
            )

    def light(self, words: dict[int, list[Words]]) -> None:
        """Underline the characters Say it reports as being spoken now (1017 §5)."""
        spans = sorted(
            (word.start, word.end)
            for places in words.values()
            for word in places
            if word.side is RowKind.ORIGINAL
        )
        if not spans:
            self.set_karaoke_span(None)
            return
        self.set_karaoke_span((min(a for a, _ in spans), max(b for _, b in spans)))

    # -- inline in-place editing (1017 §5) --------------------------------------

    def begin_edit(
        self,
        *,
        can_fix_transcript: bool,
        on_save: Callable[[str, str, bool], None],
        on_restore: Callable[[], None],
        on_cancel: Callable[[], None],
    ) -> QWidget:
        """Replace displayed sentence text with inline fields inside this card."""
        if self.editor is not None:
            if self._edit_original is not None:
                self._edit_original.setFocus()
            return self.editor
        self._on_edit_cancel = on_cancel
        self.original.hide()
        self.edited.hide()
        if self.translation is not None:
            self.translation.hide()
        if self._link_overlay is not None:
            self._link_overlay.hide()
        self.heard.hide()

        editor = QWidget(self)
        editor.setObjectName("words.sentence_editor")
        layout = QVBoxLayout(editor)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(4)

        original = QLineEdit(self.sentence.original, editor)
        original.setObjectName("words.sentence_editor.original")
        original.setAccessibleName(_tr("Sentence"))
        original.setPlaceholderText(_tr("Sentence"))
        translation = QLineEdit(self.sentence.translation, editor)
        translation.setObjectName("words.sentence_editor.translation")
        translation.setAccessibleName(_tr("Translation"))
        translation.setPlaceholderText(_tr("Translation"))
        layout.addWidget(original)
        layout.addWidget(translation)

        heard = label(
            _tr("As heard: {sentence}").format(sentence=self.sentence.heard_original),
            "Faint",
            wrap=True,
        )
        heard.setObjectName("words.sentence_editor.heard")
        layout.addWidget(heard)

        fix: QCheckBox | None = None
        if can_fix_transcript:
            fix = QCheckBox(_tr("Also fix it in the transcript"), editor)
            fix.setObjectName("words.sentence_editor.fix_transcript")
            fix.setChecked(True)
            layout.addWidget(fix, 0, Qt.AlignmentFlag.AlignLeft)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        save_btn = QPushButton(_tr("Save"), editor)
        save_btn.setObjectName("words.sentence_editor.save")
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn = QPushButton(_tr("Cancel"), editor)
        cancel_btn.setObjectName("words.sentence_editor.cancel")
        cancel_btn.setProperty("kind", "quiet")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        buttons.addWidget(save_btn)
        buttons.addWidget(cancel_btn)
        if self.sentence.edited:
            back_btn = QPushButton(_tr("Back to as heard"), editor)
            back_btn.setObjectName("words.sentence_editor.back")
            back_btn.setProperty("kind", "quiet")
            back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            back_btn.clicked.connect(lambda _=False: self._restore_edit(on_restore))
            buttons.addWidget(back_btn)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        def commit() -> None:
            orig_text = original.text()
            trans_text = translation.text()
            if not orig_text.strip() and not trans_text.strip():
                return
            fix_checked = bool(fix is not None and fix.isChecked())
            self._teardown_editor()
            on_save(orig_text, trans_text, fix_checked)

        save_btn.clicked.connect(lambda _=False: commit())
        cancel_btn.clicked.connect(lambda _=False: self.cancel_edit())

        keys = _InlineEditKeys(editor, commit, self.cancel_edit)
        for target in (editor, original, translation, fix, save_btn, cancel_btn):
            if target is not None:
                target.installEventFilter(keys)

        self.editor = editor
        self._edit_original = original
        self._edit_keys = keys
        self._body.insertWidget(self._editor_insert_index, editor)
        editor.show()
        original.setFocus(Qt.FocusReason.OtherFocusReason)
        return editor

    def _restore_edit(self, on_restore: Callable[[], None]) -> None:
        self._teardown_editor()
        on_restore()

    def cancel_edit(self) -> None:
        """Close the inline editor without saving and restore displayed labels."""
        if self.editor is None:
            return
        on_cancel = self._on_edit_cancel
        self._teardown_editor()
        self.original.show()
        self.edited.setVisible(self.sentence.edited)
        if self.translation is not None:
            self.translation.show()
        if self._link_overlay is not None:
            self._link_overlay.show()
            self._link_overlay.raise_()
        self.heard.setVisible(self.sentence.edited)
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        if on_cancel is not None:
            on_cancel()

    def _teardown_editor(self) -> None:
        editor = self.editor
        self.editor = None
        self._edit_original = None
        self._edit_keys = None
        self._on_edit_cancel = None
        if editor is not None:
            self._body.removeWidget(editor)
            editor.hide()
            editor.deleteLater()


class SentenceUndoTile(QWidget):
    """In-place placeholder shown after deleting a saved sentence (2934)."""

    def __init__(
        self,
        height: int,
        on_undo: Callable[[], None],
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("words.sentence_undo")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(max(height, style.px(40)))
        row = QHBoxLayout(self)
        inset = style.px(CARD_INSET_PX.value)
        row.setContentsMargins(inset, inset, inset, inset)
        row.setSpacing(12)
        self.message = label(_tr("Sentence deleted"), "Dim")
        self.message.setObjectName("words.sentence_undo_text")
        row.addWidget(self.message, 1, Qt.AlignmentFlag.AlignVCenter)
        self.undo_button = QPushButton(_tr("Undo"), self)
        self.undo_button.setObjectName("words.sentence_undo_button")
        self.undo_button.setProperty("kind", "quiet")
        self.undo_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.undo_button.clicked.connect(lambda _=False: on_undo())
        row.addWidget(self.undo_button, 0, Qt.AlignmentFlag.AlignVCenter)
