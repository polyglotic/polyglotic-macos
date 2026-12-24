"""A rendered, selectable row in the Saved sentences list."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QSize, Qt
from PySide6.QtGui import QAction, QKeyEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QWidget,
)

from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.lexicon.readings import Reading
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.display import LinkedWords, RowKind, WordLinks
from polyglotic_desktop.core.listening.read_aloud import Stretch
from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.ui_next.heard_lines import SourceLink
from polyglotic_desktop.ui_next.kit import glyphs, style
from polyglotic_desktop.ui_next.kit.controls import Flow, label
from polyglotic_desktop.ui_next.kit.form import column, fill, named, note
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.line_actions import (
    LineAction,
    LineActionKey,
    add_to_menu,
    by_key,
    edited_mark,
    listen_action,
    more_actions_text,
    order_line_actions,
    tool_button,
)
from polyglotic_desktop.ui_next.kit.line_actions import actions as declared_line_actions
from polyglotic_desktop.ui_next.kit.list_chrome import action_button, clear_layout
from polyglotic_desktop.ui_next.kit.list_keys import (
    attach_row_clicks,
    copy_sentences_to_clipboard,
    set_widget_selected,
)
from polyglotic_desktop.ui_next.language_tags import LanguageTag
from polyglotic_desktop.ui_next.saved_sentence_readings import (
    DEFAULT_READING_APPEARANCE,
    ReadingAppearance,
    ReadingSentenceLabel,
)
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.sentences import SideAloud
from polyglotic_desktop.ui_next.word_speech import WordSpeech

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.render.word_links_control import PairedLinkOverlay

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
    """When it was saved in local time, in the fixed form."""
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


def _sentence_link_paint(
    sentence: SavedSentence, look: CaptionLook | None
) -> tuple[bool, bool, tuple[LinkedWords, ...], tuple[LinkedWords, ...]]:
    """Keep word-link render modules deferred until a saved sentence is rendered."""
    if look is None:
        return False, False, (), ()
    from polyglotic_desktop.ui_next.views.panels import link_text_colours
    from polyglotic_desktop.ui_next.views.sentence_links import (
        sentence_link_spans,
        word_links_active,
    )

    colour_orig, colour_trans = link_text_colours(look)
    orig, trans = sentence_link_spans(sentence) if word_links_active(look) else ((), ())
    return colour_orig, colour_trans, orig, trans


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
        collections: Sequence[str] = (),
        on_collection: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("words.sentence")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setProperty("selected", False)
        self._selected = False
        self.on_click: Callable[[SentenceRow, bool, bool], None] | None = None
        self.sentence, self.sentence_id, self.has_clip = sentence, sentence.id, has_clip
        self.source: SentenceRowSource | None = None
        self.speech, self.language = speech, spoken_code or language
        self.side = SideAloud(
            RowKind.ORIGINAL,
            self.language,
            (Stretch(sentence.original, 0),),
            ((0, Words(RowKind.ORIGINAL, 0, 0, len(sentence.original))),),
        )
        show_enabled = self._build_actions(
            can_show_in_transcript, collections, on_collection
        )
        outer = QHBoxLayout(self)
        # Keep the selection wash flush with the search/sort edges.
        inset = style.px(CARD_INSET_PX.value)
        outer.setContentsMargins(0, inset, 0, inset)
        outer.setSpacing(8)
        self._body = column(spacing=style.px(TEXT_GAP_PX.value))
        self.translation: QLabel | None = None
        self._link_overlay: PairedLinkOverlay | None = None
        self._build_sentence_text(readings, reading_appearance, look)
        self._build_footer(when, show_enabled, spoken_code, spoken_label)
        outer.addLayout(self._body, 1)
        self.tts_label.setVisible(not has_clip)
        self._click_filter = attach_row_clicks(
            self,
            (
                self.original,
                self.edited,
                self.translation,
                self.heard,
                None if show_enabled else self.about,
                self.tts_label,
                self.language_tag,
            ),
            lambda shift, ctrl: (
                self.on_click(self, shift, ctrl)
                if self.on_click is not None and not self.is_editing
                else None
            ),
        )

    def _build_actions(
        self,
        can_show_in_transcript: bool,
        collections: Sequence[str],
        on_collection: Callable[[], None] | None,
    ) -> bool:
        sentence = self.sentence
        has_line = sentence.session_id is not None and sentence.line_number is not None
        declared = declared_line_actions(
            saved=True,
            has_line=has_line and can_show_in_transcript,
            session_was_kept=can_show_in_transcript or not has_line,
            from_current_session=False,
            recording=self.has_clip,
        )
        prefix = self.objectName()
        show = by_key(declared, LineActionKey.SHOW_IN_TRANSCRIPT)

        def _tool(action: LineAction):
            return tool_button(action, self, object_prefix=prefix)

        self.remove = _tool(
            LineAction(
                LineActionKey.DELETE, Glyph.DELETE, _tr("Delete"), QKeySequence()
            )
        )
        self.play = _tool(by_key(declared, LineActionKey.LISTEN))
        self.adjust = action_button(_tr("Adjust"), f"{prefix}.adjust", kind="quiet")
        self.adjust.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.edit = _tool(by_key(declared, LineActionKey.EDIT))
        self.more = _tool(
            LineAction(
                LineActionKey.MORE, Glyph.MORE, more_actions_text(), QKeySequence()
            )
        )
        self.menu = named(QMenu(self.more), "words.sentence_actions")
        menu_items = {
            key: add_to_menu(self.menu, by_key(declared, key), handler)
            for key, handler in order_line_actions(
                (
                    (LineActionKey.COPY, self._copy_sentence),
                    (LineActionKey.SHOW_IN_TRANSCRIPT, self._show_in_transcript),
                ),
                extras=(LineActionKey.SHOW_IN_TRANSCRIPT,),
            )
        }
        self.copy = menu_items[LineActionKey.COPY]
        self.show_in_transcript = menu_items[LineActionKey.SHOW_IN_TRANSCRIPT]
        if not show.enabled:
            self.show_in_transcript.setText(f"{show.name} — {show.reason}")

        def _menu_act(text: str, name: str, fn: Callable[[], object]) -> QAction:
            act = QAction(text, self.menu)
            act.setObjectName(name)
            act.triggered.connect(lambda: fn())
            return act

        self.on_copy_audio: Callable[[], object] | None = None
        self.on_save_audio: Callable[[], object] | None = None
        self.on_share_audio: Callable[[], object] | None = None
        self.copy_audio = _menu_act(
            _tr("Copy audio clip"),
            "words.sentence_copy_audio",
            lambda: self.on_copy_audio() if self.on_copy_audio else None,
        )
        self.save_audio = _menu_act(
            _tr("Save audio clip…"),
            "words.sentence_save_audio",
            lambda: self.on_save_audio() if self.on_save_audio else None,
        )
        self.share_audio = _menu_act(
            _tr("Share for help…"),
            "words.sentence_share_audio",
            lambda: self.on_share_audio() if self.on_share_audio else None,
        )
        self._sync_audio_actions(self.has_clip)
        self._on_collection = on_collection
        self._collection_names = tuple(n.strip() for n in collections if n.strip())
        self.add_to_collection = _menu_act(
            _tr("Add to collection…"),
            "words.sentence_add_to_collection",
            self._invoke_collection,
        )
        if on_collection is not None:
            self.menu.addAction(self.add_to_collection)
        self.open_transcript: Callable[[], None] | None = None
        self.more.clicked.connect(self._open_menu)
        return show.enabled

    def _build_sentence_text(
        self,
        readings: Sequence[Reading],
        appearance: ReadingAppearance,
        look: CaptionLook | None,
    ) -> None:
        from polyglotic_desktop.ui_next.render.word_links_control import (
            DEFAULT_LINK_GAP_PX,
            DEFAULT_LINK_LINE_PX,
            PairedLinkOverlay,
            link_paint_spans,
        )

        sentence = self.sentence
        top = QHBoxLayout()
        top.setSpacing(8)
        speaker_colour = (
            "#7c9cff"
            if any(name.strip().casefold() == "you" for name in sentence.speakers)
            else None
        )
        colour_orig, colour_trans, self._orig_links, self._trans_links = (
            _sentence_link_paint(sentence, look)
        )
        orig_painted, trans_painted, link_colours = (
            link_paint_spans(
                self._orig_links,
                self._trans_links,
                style.current(),
                seed=abs(hash(sentence.id)),
            )
            if self._orig_links
            else ((), (), {})
        )
        mode = look.word_links if look is not None else None
        underline = bool(mode is WordLinks.COLOURS and orig_painted)
        arrows = bool(mode is WordLinks.ARROWS and orig_painted)
        make_label = partial(
            ReadingSentenceLabel,
            parent=self,
            speaker_colour=speaker_colour,
            underline_links=underline,
            link_px=DEFAULT_LINK_LINE_PX,
            underline_gap=DEFAULT_LINK_GAP_PX,
        )
        self.original = make_label(
            sentence.original,
            readings,
            appearance,
            links=orig_painted,
            colour_words=colour_orig,
        )
        font = self.font()
        font.setPixelSize(style.px(ORIGINAL_PX.value))
        self.original.setFont(font)
        top.addWidget(self.original, 1, Qt.AlignmentFlag.AlignTop)
        self._add_row_controls(top)
        self._body.addLayout(top)
        if not sentence.translation:
            return
        if arrows:
            self._body.addSpacing(style.px(10))
        painted = trans_painted if look is not None else ()
        self.translation = (
            named(
                make_label(
                    sentence.translation,
                    links=painted,
                    colour_words=colour_trans,
                    text_role="TEXT_DIM",
                ),
                role="Dim",
            )
            if painted
            else label(sentence.translation, "Dim", wrap=True)
        )
        named(self.translation, "words.sentence_translation").setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._body.addWidget(self.translation)
        if arrows:
            self._link_overlay = PairedLinkOverlay(
                self,
                self.original,
                self.translation,
                self._orig_links,
                self._trans_links,
                link_colours,
            )

    def _add_row_controls(self, top: QHBoxLayout) -> None:
        self.edited = note(edited_mark(), "words.sentence_edited", wrap=False)
        self.edited.setVisible(self.sentence.edited)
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

    def _build_footer(
        self, when: str, show_enabled: bool, spoken_code: str, spoken_label: str
    ) -> None:
        sentence = self.sentence
        self.heard = note(
            _tr("As heard: {sentence}").format(sentence=sentence.heard_original),
            "words.sentence_heard",
        )
        self.heard.setVisible(sentence.edited)
        self._body.addWidget(self.heard)
        self.collections_bar = named(QWidget(self), "words.sentence_collections")
        self._collections_flow = Flow(self.collections_bar, spacing=6, line_spacing=4)
        self.collection_button: QPushButton | None = None
        self._body.addWidget(self.collections_bar)
        self.editor: QWidget | None = None
        self._edit_original: QLineEdit | None = None
        self._edit_keys: _InlineEditKeys | None = None
        self._on_edit_cancel: Callable[[], None] | None = None
        self._editor_insert_index = self._body.count()
        self._rebuild_collections_bar()
        about = " · ".join(p for p in (*sentence.speakers, when) if p)
        self.about: QLabel = named(
            SourceLink(about, self._show_in_transcript, self)
            if show_enabled
            else label(about, "Faint", wrap=True),
            "words.sentence_about",
        )
        self.tts_label = named(
            label(_tr("Text-to-speech"), "Faint", copyable=False), "words.sentence_tts"
        )
        self.tts_label.setParent(self)
        self.language_tag: LanguageTag | None = (
            named(
                LanguageTag(spoken_code, spoken_label, self), "words.sentence_language"
            )
            if spoken_code and spoken_label
            else None
        )
        about_line = fill(QHBoxLayout(), self.about, self.tts_label, self.language_tag)
        about_line.setSpacing(8)
        about_line.setStretch(0, 1)
        about_line.setAlignment(self.tts_label, Qt.AlignmentFlag.AlignVCenter)
        if self.language_tag is not None:
            about_line.setAlignment(self.language_tag, Qt.AlignmentFlag.AlignVCenter)
        self._body.addLayout(about_line)

    @property
    def selected(self) -> bool:
        return self._selected

    @property
    def is_editing(self) -> bool:
        return self.editor is not None

    def set_selected(self, on: bool) -> None:
        self._selected = on
        set_widget_selected(self, on)

    def _sync_audio_actions(self, has_clip: bool) -> None:
        for act in (self.copy_audio, self.save_audio, self.share_audio):
            act.setVisible(has_clip)
            act.setEnabled(has_clip)
            (self.menu.addAction if has_clip else self.menu.removeAction)(act)

    def set_has_clip(self, has_clip: bool) -> None:
        """Show the Text-to-speech label only when no recorded clip was kept."""
        self.has_clip = has_clip
        self.tts_label.setVisible(not has_clip)
        self._sync_audio_actions(has_clip)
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

    def _invoke_collection(self) -> None:
        if self._on_collection is not None:
            self._on_collection()

    def set_collections(self, names: Sequence[str]) -> None:
        """Update the subtle collection name chips displayed beneath this sentence."""
        cleaned = tuple(name.strip() for name in names if name.strip())
        if cleaned != self._collection_names:
            self._collection_names = cleaned
            self._rebuild_collections_bar()

    def set_on_collection(self, handler: Callable[[], None] | None) -> None:
        """Show or hide collection actions based on whether ``handler`` is wired."""
        self._on_collection = handler
        (self.menu.addAction if handler is not None else self.menu.removeAction)(
            self.add_to_collection
        )
        self._rebuild_collections_bar()

    def _has_collection_bar(self) -> bool:
        return bool(self._collection_names or self._on_collection is not None)

    def _rebuild_collections_bar(self) -> None:
        self.collection_button = None
        clear_layout(self._collections_flow)
        theme = style.current()
        chip_bg = theme["SURFACE_2"] if theme.dark else theme["SURFACE"]
        chip_style = (
            f"background: {chip_bg}; color: {theme['TEXT_DIM']}; "
            "border-radius: 10px; padding: 1px 8px; font-size: 12px;"
        )
        for name in self._collection_names:
            chip = named(
                QLabel(name, self.collections_bar), "words.sentence_collection_chip"
            )
            chip.setTextFormat(Qt.TextFormat.PlainText)
            chip.setStyleSheet(chip_style)
            self._collections_flow.addWidget(chip)
        if self._on_collection is not None:
            button = action_button(
                _tr("Collection"),
                "words.sentence.collection",
                kind="quiet",
                clicked=self._invoke_collection,
            )
            button.setAccessibleName(_tr("Add to collection"))
            button.setToolTip(_tr("Add to collection"))
            side = style.px(11)
            button.setIcon(
                glyphs.icon(
                    Glyph.PLUS, theme["TEXT_DIM"], side, disabled=theme["TEXT_FAINT"]
                )
            )
            button.setIconSize(QSize(side, side))
            self._collections_flow.addWidget(button)
            self.collection_button = button
        self.collections_bar.setVisible(
            self._has_collection_bar() and not self.is_editing
        )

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
        """Underline the characters Say it reports as being spoken now."""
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

    # -- inline in-place editing --------------------------------------

    def _set_display_visible(self, shown: bool) -> None:
        self.original.setVisible(shown)
        self.edited.setVisible(shown and self.sentence.edited)
        if self.translation is not None:
            self.translation.setVisible(shown)
        if self._link_overlay is not None:
            self._link_overlay.setVisible(shown)
            if shown:
                self._link_overlay.raise_()
        self.heard.setVisible(shown and self.sentence.edited)
        self.collections_bar.setVisible(shown and self._has_collection_bar())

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
        self._set_display_visible(False)
        editor = named(QWidget(self), "words.sentence_editor")
        layout = column(editor, margins=(0, 2, 0, 2), spacing=4)
        original, translation = (
            named(QLineEdit(text, editor), name, caption)
            for text, name, caption in (
                (
                    self.sentence.original,
                    "words.sentence_editor.original",
                    _tr("Sentence"),
                ),
                (
                    self.sentence.translation,
                    "words.sentence_editor.translation",
                    _tr("Translation"),
                ),
            )
        )
        for field in (original, translation):
            field.setPlaceholderText(field.accessibleName())
            layout.addWidget(field)
        layout.addWidget(
            note(
                _tr("As heard: {sentence}").format(
                    sentence=self.sentence.heard_original
                ),
                "words.sentence_editor.heard",
            )
        )
        fix: QCheckBox | None = None
        if can_fix_transcript:
            fix = named(
                QCheckBox(_tr("Also fix it in the transcript"), editor),
                "words.sentence_editor.fix_transcript",
            )
            fix.setChecked(True)
            layout.addWidget(fix, 0, Qt.AlignmentFlag.AlignLeft)
        buttons = fill(
            QHBoxLayout(),
            save_btn := action_button(_tr("Save"), "words.sentence_editor.save"),
            cancel_btn := action_button(
                _tr("Cancel"),
                "words.sentence_editor.cancel",
                kind="quiet",
                clicked=self.cancel_edit,
            ),
            action_button(
                _tr("Back to as heard"),
                "words.sentence_editor.back",
                kind="quiet",
                clicked=lambda: self._restore_edit(on_restore),
            )
            if self.sentence.edited
            else None,
            1,
        )
        buttons.setSpacing(6)
        layout.addLayout(buttons)

        def commit() -> None:
            orig_text, trans_text = original.text(), translation.text()
            if orig_text.strip() or trans_text.strip():
                fix_checked = bool(fix is not None and fix.isChecked())
                self._teardown_editor()
                on_save(orig_text, trans_text, fix_checked)

        save_btn.clicked.connect(lambda _=False: commit())
        keys = _InlineEditKeys(editor, commit, self.cancel_edit)
        for target in (editor, original, translation, fix, save_btn, cancel_btn):
            if target is not None:
                target.installEventFilter(keys)
        self.editor, self._edit_original, self._edit_keys = editor, original, keys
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
        self._set_display_visible(True)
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
    """In-place placeholder shown after deleting a saved sentence."""

    def __init__(
        self, height: int, on_undo: Callable[[], None], parent: QWidget
    ) -> None:
        super().__init__(parent)
        self.setObjectName("words.sentence_undo")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(max(height, style.px(40)))
        inset = style.px(CARD_INSET_PX.value)
        row = QHBoxLayout(self)
        row.setContentsMargins(inset, inset, inset, inset)
        row.setSpacing(12)
        self.message = note(_tr("Sentence deleted"), "words.sentence_undo_text", "Dim")
        self.undo_button = action_button(
            _tr("Undo"), "words.sentence_undo_button", kind="quiet", clicked=on_undo
        )
        row.addWidget(self.message, 1, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.undo_button, 0, Qt.AlignmentFlag.AlignVCenter)
