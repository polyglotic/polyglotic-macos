"""Languages, dictionary packs, level changes and quick marks in the main window."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Protocol

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from polyglotic_desktop.core.learning.first_known import Before, QuickMarks, marks_more
from polyglotic_desktop.core.learning.languages import LearningLanguages, Tier, tier_of
from polyglotic_desktop.core.learning.levels import KnownLine
from polyglotic_desktop.core.learning.vocabulary import Changed, LineSource
from polyglotic_desktop.main.pack_delivery import PackDelivery
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import (
    AppSettings,
    learning_changes,
    reset_point_changes,
)
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.home import HomePage
from polyglotic_desktop.ui_next.languages import in_sentence, learned_name
from polyglotic_desktop.ui_next.learning_page import LearningPage, reset_question
from polyglotic_desktop.ui_next.level_picker import LevelPicker
from polyglotic_desktop.ui_next.main_window import MainWindow as NextMainWindow
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.views import known_words
from polyglotic_desktop.ui_next.views.learning import cards as learning_cards
from polyglotic_desktop.ui_next.views.words import level_line
from polyglotic_desktop.ui_next.words_page import WordsPage


def _tr_app(text: str) -> str:
    return QApplication.translate("DesktopApp", text)


def not_deleted_notice(code: str) -> str:
    """Home's notice when some learning data for language `code` remains
    on this PC after deletion."""
    return in_sentence(
        pc_or_mac(
            _tr_app(
                "Some of your {language} learning data couldn't be deleted from this "
                "PC. Restart Polyglotic, then delete it again on Account."
            ),
            _tr_app(
                "Some of your {language} learning data couldn't be deleted from this Mac. "
                "Restart Polyglotic, then delete it again on Account."
            ),
        ),
        language=learned_name(code),
    )


def _learning_settings(value: AppSettings) -> tuple[object, ...]:
    """What Learning's page shows from the settings."""
    reset = tuple(sorted((k, repr(v)) for k, v in value.known_reset.items()))
    return (value.learning_languages, reset)


class _LearningHost(Protocol):
    desktop: DesktopApp
    home: HomePage
    words: WordsPage | None
    window: NextMainWindow
    learning: LearningPage
    packs: PackDelivery | None
    level_of: Callable[[str], KnownLine | None] | None
    ask_reset: Callable[[str, str], bool]
    _on_language_opened_heard: Callable[[LearningTools], None] | None

    def show(self, picker: bool = True) -> None: ...
    def open_saved_sentences(self) -> None: ...
    def change_level(self, code: str = "") -> None: ...
    def show_learning(self) -> None: ...
    def set_level(self, code: str, known: int) -> None: ...


class LearningController:
    """Keep Home, Languages and the Library in step with the open learners."""

    def __init__(self, hub: _LearningHost) -> None:
        self._hub = hub
        self._undo_known: dict[str, tuple[Before, int]] = {}
        """Each language's Undo after a quick mark, this session only: the
        line before it, and how many words it marked."""
        self._learning_shown: tuple[object, ...] | None = None
        """The settings Learning's page shows, as it last showed them."""
        self._ask_level: set[str] = set()
        """Full languages just added on Learning that open in a moment
        (`main`'s `open_added`): asked about their level once they do."""

    def start(self) -> None:
        desktop = self._hub.desktop
        tools = desktop.tools
        for each in tools.every if tools is not None else ():
            self._follow_problems(each)
        if tools is not None:  # and its learning data set aside at the start
            self._dictionary_out()
            self._learning_data_changed()
        self._hub.show_learning()
        desktop.settings.changed.connect(self._learning_settings_changed)
        if tools is not None:  # a level picked or changed
            tools.changed.connect(self._learning_changed)

    def _follow_problems(self, each: LearningTools) -> None:
        """Keep Home's banner in sync with dictionary failures and data loss."""
        each.dictionary_out.connect(
            self._dictionary_out, Qt.ConnectionType.QueuedConnection
        )
        each.learning_damaged.connect(
            self._learning_data_changed, Qt.ConnectionType.QueuedConnection
        )
        each.learning_deleted.connect(
            self._learning_data_changed, Qt.ConnectionType.QueuedConnection
        )
        each.learning_not_deleted.connect(
            partial(self._not_deleted, each.language),
            Qt.ConnectionType.QueuedConnection,
        )

    def _not_deleted(self, code: str) -> None:
        """Identify the language whose local data could not be fully deleted."""
        self._hub.desktop.home_notice.emit(not_deleted_notice(code))

    def language_opened(self, other: LearningTools) -> None:
        """Connect a newly opened language to Words, Home and Learning.
        Ask for its level if the learner just added it."""
        if self._hub.words is not None:
            self._hub.words.add_learner(other)
            other.read_ahead_done.connect(self._hub.words.learning_changed)
        if self._hub._on_language_opened_heard is not None:
            self._hub._on_language_opened_heard(other)
        self._follow_problems(other)
        self._dictionary_out()
        self._learning_data_changed()
        self._hub.show_learning()
        if other.language in self._ask_level:
            self._ask_level.discard(other.language)
            if other.vocabulary.line is None:
                self._hub.change_level(other.language)

    def _dictionary_out(self) -> None:
        """Give the main language priority when reporting missing dictionaries."""
        tools = self._hub.desktop.tools
        if tools is not None:
            out = next((t for t in tools.every if t.dictionary_problem), tools)
            self._hub.home.state.set_dictionary_out(
                out.dictionary_problem, out.is_chinese
            )

    def _learning_data_changed(self) -> None:
        """Refresh Home's banner after learning data is set aside or deleted."""
        tools = self._hub.desktop.tools
        if tools is not None:
            found = next(
                (t for t in tools.every if t.learning_unsaved or t.learning_set_aside),
                tools,
            )
            self._hub.home.state.set_learning_set_aside(
                found.learning_set_aside, unsaved=found.learning_unsaved
            )

    def show_learning(self) -> None:
        """Learning's page: the languages being learned, each with what its
        dictionary gives and its level."""
        value = self._hub.desktop.settings.value
        tools = self._hub.desktop.tools
        running = tools.language if tools is not None else None
        open_now = {t.language: t for t in tools.every} if tools is not None else {}

        def level_of(code: str) -> KnownLine | None:
            if code in open_now:  # open: live
                return open_now[code].vocabulary.line
            return self._hub.level_of(code) if self._hub.level_of is not None else None

        languages = value.learning_languages
        self._learning_shown = _learning_settings(value)
        packs = tuple(tools.basic) if tools is not None else ()
        delivery = self._hub.packs
        self._hub.learning.pack_line = (
            delivery.line if delivery is not None else lambda _: None
        )
        self._hub.learning.show_learning(
            languages,
            learning_cards(
                languages,
                tuple(open_now),
                level_of,
                packs,
                delivery.line if delivery is not None else lambda _: None,
                self._quick_marks_of,
                delivery.recorded_line if delivery is not None else lambda _: (0, ""),
            ),
            running,
        )
        if delivery is not None:
            self._hub.learning.show_installed(delivery.installed_lines())
            delivery.wanted_list(languages.all)
        if self._hub.words is not None and running is not None:
            self._hub.words.show_in_use(tuple(open_now), value.learning)
        self._show_level_line()  # the languages learned decide it too

    def use_packs(self, packs: PackDelivery) -> None:
        """The dictionary packs (decision 0122): Learning's rows follow them,
        its buttons ask them, and Home says once when one is in or failed if
        the learner is elsewhere."""
        self._hub.packs = packs
        packs.on_learning = lambda: (
            self._hub.window.isVisible() and self._hub.window.current == "learning"
        )
        packs.changed.connect(self._hub.show_learning)
        # Refresh a stale list before claiming a dictionary is unavailable.
        self._hub.learning.shown.connect(packs.learning_opened)
        packs.line_changed.connect(
            lambda code: self._hub.learning.show_pack(code, packs.line(code))
        )
        self._hub.learning.pack_wanted.connect(packs.asked)

    def _learning_settings_changed(self) -> None:
        """A setting changed: Learning's page again only if what it shows
        from the settings did - each showing reads another language's
        level from its file, which can happen on every move of a drag."""
        if _learning_settings(self._hub.desktop.settings.value) != self._learning_shown:
            self._hub.show_learning()

    def _learning_changed(self, what: str) -> None:
        if what == Changed.LEVEL.value:
            self._hub.show_learning()

    def _show_level_line(self) -> None:
        """Offer Learning or the active language's unset level on Home."""
        tools = self._hub.desktop.tools
        value = self._hub.desktop.settings.value
        no_language = value.learning is None and not value.also_learning
        self._hub.home.show_level_line(
            tools is not None
            and tools.vocabulary.line is None
            and not value.level_line_dismissed
            and value.learning == tools.language,
            add_language=no_language and not value.level_line_dismissed,
        )

    def add_language_wanted(self) -> None:
        self._hub.window.go_to("learning")
        self._hub.learning.ensureWidgetVisible(self._hub.learning.choices)
        self._hub.learning.choices.setFocus()

    def level_wanted(self) -> None:
        """The level line's Set your level: the level picker for the
        language learned, in use now; else Learning, where a language is
        chosen first - its card then has Change your level."""
        tools = self._hub.desktop.tools
        if (
            tools is not None
            and self._hub.desktop.settings.value.learning == tools.language
        ):
            self._hub.change_level()
        else:
            self.add_language_wanted()

    def languages_wanted(self, languages: LearningLanguages) -> None:
        """Offer a level prompt once per added language, deferring until its
        data opens if necessary. Removing a language preserves its words."""
        settings = self._hub.desktop.settings
        before = settings.value.learning_languages
        settings.update(**learning_changes(languages))
        removed = next(
            (code for code in before.also if languages == before.stopped(code)), None
        )
        if removed is not None:
            if self._hub.learning.languages == languages:
                self._hub.learning.show_removed(
                    removed, lambda: self._restore_learning_language(removed, before)
                )
            return
        packs = self._hub.packs
        if packs is not None:
            for code in languages.all:
                line = packs.line(code)
                if (
                    not before.learns(code)
                    and line.size
                    and not line.installed_version
                    and line.progress is None
                ):
                    packs.asked(code, "download")
        tools = self._hub.desktop.tools
        if tools is not None:
            for code in languages.all:
                # a full language; a pack language whose pack is here, so its
                # learning data opens in a moment too (decision 0175) - one
                # whose pack is still to download isn't asked out of the blue
                asked = tier_of(code) is Tier.FULL or code in tools.basic
                if before.learns(code) or not asked:
                    continue
                ours = tools.of(code)
                if ours.language != code:  # opens in a moment (`open_added`):
                    self._ask_level.add(code)  # asked then (`language_opened`)
                elif ours.vocabulary.line is None:
                    self._hub.change_level(code)
                    break  # one question at a time
        if packs is not None and any(
            not before.learns(code) for code in languages.all if code in packs.built_in
        ):
            packs.check_built_in()  # its recorded words, now (decision 0197)

    def _restore_learning_language(self, code: str, before: LearningLanguages) -> None:
        settings = self._hub.desktop.settings
        current = settings.value.learning_languages
        restored = current.restored(code, before)
        if restored != current:
            settings.update(**learning_changes(restored))

    def _quick_marks(self, code: str) -> QuickMarks:
        """Track Undo and Reset for quick marks per language."""
        undo = self._undo_known.get(code)
        reset_to = self._hub.desktop.settings.value.reset_point(code)
        return QuickMarks(reset_to, undo[0] if undo is not None else None)

    def _quick_marks_of(self, code: str) -> tuple[QuickMarks, int]:
        undo = self._undo_known.get(code)
        return self._quick_marks(code), undo[1] if undo is not None else 0

    def _set_quick_marks(self, code: str, marks: QuickMarks, marked: int = 0) -> None:
        """Keeps `marks`: Undo for this session, Reset in the settings."""
        if marks.undo_to is not None:
            self._undo_known[code] = (marks.undo_to, marked)
        else:
            self._undo_known.pop(code, None)
        settings = self._hub.desktop.settings
        if settings.value.reset_point(code) != marks.reset_to:
            settings.update(**reset_point_changes(settings.value, code, marks.reset_to))

    def mark_first_known(self, code: str, first: int) -> None:
        """Move the known line for language `code` to the first `first`
        words and offer Undo and Reset on Learning.
        Marking a number of words the line already covers leaves it
        unchanged."""
        tools = self._hub.desktop.tools
        if tools is None:
            return
        vocabulary = tools.of(code or None).vocabulary
        known = known_words.words_known(vocabulary.estimating)
        if not marks_more(known, first):
            return
        marks = self._quick_marks(code).marked(vocabulary.line)
        self._set_quick_marks(code, marks, first - (known or 0))
        # Learning shown again, with Undo
        vocabulary.set_known_words(first, LineSource.FIRST_KNOWN)

    def undo_known(self, code: str) -> None:
        """Undo, right after a quick mark: the line as it was before it."""
        tools = self._hub.desktop.tools
        undone = self._quick_marks(code).undone()
        if tools is None or undone is None:
            return
        before, marks = undone
        self._set_quick_marks(code, marks)
        tools.of(code or None).vocabulary.restore_line(before.line)

    def reset_known(self, code: str) -> None:
        """Reset, asked first with how many words it changes: the line as it
        was before the first quick mark. Words marked by hand stay."""
        tools = self._hub.desktop.tools
        reset = self._quick_marks(code).reset()
        if tools is None or reset is None:
            return
        before, marks = reset
        vocabulary = tools.of(code or None).vocabulary
        back = before.line or KnownLine.starting(vocabulary.scheme)
        now, then = (
            known_words.words_known(vocabulary.estimating),
            known_words.words_known(back),
        )
        title, said = reset_question(
            learned_name(code),
            level_line(before.line),
            max(0, (now or 0) - (then or 0)),
        )
        if self._hub.ask_reset(title, said):
            self._set_quick_marks(code, marks)
            vocabulary.restore_line(before.line)

    def ask_reset(self, title: str, said: str) -> bool:
        """Reset's question over the main window: Reset, or Cancel (the
        default)."""
        box = QMessageBox(
            QMessageBox.Icon.Question, title, said, parent=self._hub.window
        )
        yes = box.addButton(
            QApplication.translate("Learning", "Reset"),
            QMessageBox.ButtonRole.DestructiveRole,
        )
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        answer = box.clickedButton() is yes
        box.deleteLater()
        return answer

    def open_language_level(self, code: str = "") -> None:
        tools = self._hub.desktop.tools
        if tools is None:
            return
        target = tools.of(code or None).language
        self._hub.show_learning()
        self._hub.window.go_to("learning")
        self._hub.learning.open_level_list(target)

    def change_level(self, code: str = "") -> None:
        """About how many words do you know? - Home's Set your level, and a language
        just added. Languages' cards have their level list (`set_level`)."""
        tools = self._hub.desktop.tools
        if tools is None:
            return
        tools = tools.of(code or None)
        offered = known_words.choices(tools.language)
        picker = LevelPicker(
            learned_name(tools.language),
            offered,
            known_words.not_sure(tools.language),
            known_words.opens_on(offered, tools.vocabulary.line),
            self._hub.window,
        )
        if picker.exec():
            self._hub.set_level(tools.language, picker.known())
        picker.deleteLater()

    def set_level(self, code: str, known: int) -> None:
        """The open language `code`'s level: about `known` of the most
        common words, as a line in words - from the picker, or a level
        chosen in its card's level list."""
        tools = self._hub.desktop.tools
        if tools is None:
            return
        tools = tools.of(code or None)
        self._set_quick_marks(tools.language, QuickMarks())
        tools.vocabulary.set_known_words(known)

    def open_saved_sentences(self) -> None:
        """The Saved sentences button on a caption window brings
        the main window forward on Words, its first language's section
        open and scrolled to its Saved sentences card - once the page is
        laid out: the card fills as it comes into view.
        Without a dictionary there's no Words page: the main window."""
        page = self._hub.words
        if page is None:
            self._hub.show(picker=False)
            return
        self._hub.window.go_to("words")
        page.select_tab(0)
        self._hub.show(picker=False)
        QTimer.singleShot(0, self._to_saved_sentences)

    def open_saved_sentence(self, language: str, sentence_id: str) -> None:
        """Handle the Saved toast's Open in Polyglotic action."""
        at = (
            self._hub.words.open_sentence(language, sentence_id)
            if self._hub.words
            else None
        )
        if at is None:
            self._hub.open_saved_sentences()
            return
        self._hub.window.go_to("words")
        self._hub.show(picker=False)
        QTimer.singleShot(0, lambda: self._to_saved_sentences(at, sentence_id))

    def _to_saved_sentences(self, at: int = 0, sentence_id: str | None = None) -> None:
        page = self._hub.words
        inner = page.widget() if page is not None else None
        if page is None or inner is None:
            return
        card = page.sentences
        newest = (
            card.select_sentence(sentence_id) if sentence_id else card.select_newest()
        )
        holders: list[QWidget] = []  # the boxes it is in, the outermost first
        holder = card.parentWidget()
        while holder is not None and holder is not page:
            holders.insert(0, holder)
            holder = holder.parentWidget()
        for each in holders:  # each laid out now, as it fills in
            if (layout := each.layout()) is not None:
                layout.activate()
        if newest is not None:
            # The row can gain its final wrapped height only after this event
            # returns (notably when an oldest-first list expands past SHOWN).
            # Reveal against that settled geometry, not its provisional place.
            card.reveal_after_layout(page, newest, centre=sentence_id is not None)
            if sentence_id is not None:
                card.light(newest)
        else:
            top = card.mapTo(inner, QPoint(0, 0)).y()
            page.verticalScrollBar().setValue(max(0, top - style.px(16)))
