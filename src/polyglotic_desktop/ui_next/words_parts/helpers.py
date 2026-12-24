"""Shared constants, formatting helpers, and Anki writers for WordsPage."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QT_TRANSLATE_NOOP, QLocale, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.form import fill, named
from polyglotic_desktop.ui_next.kit.languages import learned_name
from polyglotic_desktop.ui_next.views.words import WordsLearner

if TYPE_CHECKING:
    from polyglotic_desktop.core.learning.exposures import ExposureCount
    from polyglotic_desktop.core.learning.vocabulary import AnkiFormat, AnkiWords
    from polyglotic_desktop.core.shared import EntryId
    from polyglotic_desktop.ports.anki_deck import DeckSentence

log = logging.getLogger(__name__)

SAVE, KNOWN, NEW, IGNORE, REMOVE = (
    "save", "known", "new", "ignore", "remove"
)  # fmt: skip

HEARD_EVERY_MS = 1000
"""While captions come in, Words shows the counts again at most this often."""

TAB_SENTENCES, TAB_WORDS, TAB_TRANSCRIPTS = 0, 1, 2
OUTER_OVERVIEW, OUTER_DETAIL, OUTER_WORD, OUTER_SESSION = 0, 1, 2, 3


def _tr(text: str) -> str:
    return QApplication.translate("Words", text)


def _trn(text: str, n: int) -> str:
    """A count's text in the language's form for `n` (decision 0034)."""
    return QApplication.translate("Words", text, None, n)


def word_note_editor(parent: QWidget, note: str) -> tuple[QDialog, QPlainTextEdit]:
    """Build the note editor shared by Words and its UI-lab state."""
    dialog = named(QDialog(parent), "words.note_editor")
    dialog.setWindowTitle(_tr("Your note"))
    editor = named(
        QPlainTextEdit(note, dialog), "words.note_editor.text", _tr("Your note")
    )
    editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
    editor.setMinimumSize(style.px(440), style.px(96))
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
        parent=dialog,
    )
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    fill(QVBoxLayout(dialog), editor, buttons)
    for keys in ("Ctrl+Return", "Ctrl+Enter"):
        save = QShortcut(QKeySequence(keys), dialog)
        save.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        save.activated.connect(dialog.accept)
    dialog.setMinimumWidth(style.px(480))
    return dialog, editor


SCHEME_NAMES = (
    QT_TRANSLATE_NOOP("Words", "HSK 3.0 (2025 exam syllabus)"),
    QT_TRANSLATE_NOOP("Words", "HSK 3.0 (2021 standard)"),
    QT_TRANSLATE_NOOP("Words", "The most common English words"),
)


def export_said(
    count: int | None, name: str, only_new: bool, sentences: int = 0
) -> str:
    """What Export to Anki says once it's done."""
    if count is None:
        return _tr(
            "Could not save {name}. Close it if it is open, or choose a folder "
            "you can write to, then try again."
        ).format(name=name)
    if count == 0 and sentences:
        return _trn("%Ln saved sentence(s) written to {name}.", sentences).format(
            name=name
        )
    if count == 0:
        if only_new:
            return _tr(
                "Every word available to export was already exported in this format. "
                "{name} is empty."
            ).format(name=name)
        return _tr("No words to export. Save a word first. {name} is empty.").format(
            name=name
        )
    said = _trn("%Ln word(s) written to {name}.", count).format(name=name)
    if sentences:
        #: after "12 words written to polyglotic-words.apkg."
        said += " " + _trn("And %Ln saved sentence(s).", sentences)
    return said


def all_saved_id() -> str:
    """Return the virtual All Saved collection id without eager startup import."""
    from polyglotic_desktop.ui_next.views.collections import ALL_SAVED_ID

    return ALL_SAVED_ID


def heard_times(count: int) -> str:
    """How often a word was heard: "heard once", "heard 12 times"."""
    return _trn("heard %Ln time(s)", count)


def heard_line(heard: ExposureCount) -> str:
    """How often a word was heard, without deck counts."""
    parts = [heard_times(heard.heard) if heard.heard else _tr("not heard yet")]
    if heard.heard_by_you:
        parts.append(_trn("you said it %Ln time(s)", heard.heard_by_you))
    return " · ".join(parts)


def words_count(count: int) -> str:
    """Saved words: "1 word", "3 words"."""
    return _trn("%Ln word(s)", count)


def sentences_count(count: int) -> str:
    """Saved sentences in an export scope preview: "1 sentence", "3 sentences"."""
    return _trn("%Ln sentence(s)", count)


def _export_counts(
    learner: WordsLearner, only_new: bool, file: AnkiFormat
) -> tuple[int, int]:
    """Exact `(words, sentences)` that `learner` would write for `file`."""
    snapshot = learner.vocabulary.anki_words(only_new, file)
    learning = {e for e, s in snapshot.statuses.items() if s.status.name == "LEARNING"}
    words = sum(
        1
        for eid in learning | set(snapshot.saved)
        if eid not in snapshot.leave_out
        and (
            ((s := snapshot.saved.get(eid)) and s.headword)
            or (eid in learning and (d := snapshot.deck.get(eid)) and d.headword)
            or ((desc := learner.describe(eid)) and desc.headword)
        )
    )
    return words, len(snapshot.sentences)


def export_scope_text(
    scope: str,
    deck_counts: tuple[int, int],
    csv_counts: tuple[int, int],
) -> str:
    """Language scope and exact item counts previewed in the Export to Anki menu."""
    deck_text = _tr("{words}, {sentences}").format(
        words=words_count(deck_counts[0]),
        sentences=sentences_count(deck_counts[1]),
    )
    if deck_counts == csv_counts:
        return _tr("{scope} · {counts}").format(scope=scope, counts=deck_text)
    csv_text = _tr("{words}, {sentences}").format(
        words=words_count(csv_counts[0]), sentences=sentences_count(csv_counts[1])
    )
    return _tr("{scope} · {format_a}: {deck} · {format_b}: {csv}").format(
        scope=scope, format_a=".apkg", deck=deck_text, format_b=_tr("CSV"), csv=csv_text
    )


def words_level_text(words: int) -> str:
    """A level said in words, for Words and Learning."""
    if words <= 0:
        return _tr("No known words yet")
    return _tr("About {count} of the most common words").format(
        count=QLocale().toString(words)
    )


LANGUAGE_NAMES = {
    "zh": QT_TRANSLATE_NOOP("Words", "Chinese"),
    "en": QT_TRANSLATE_NOOP("Words", "English"),
}


def language_said(language: str) -> str:
    name = LANGUAGE_NAMES.get(language)
    return _tr(str(name)) if name else learned_name(language)


@dataclass(frozen=True)
class _Exported:
    path: Path
    only_new: bool
    entry_ids: tuple[EntryId, ...] | None
    file: AnkiFormat
    snapshot: AnkiWords
    learner: WordsLearner


def write_deck(
    words: AnkiWords,
    learner: WordsLearner,
    path: Path,
    *,
    attach_clips: Callable[[Sequence[DeckSentence]], tuple[DeckSentence, ...]]
    | None = None,
) -> tuple[EntryId, ...]:
    """Writes `words` (`Vocabulary.anki_words`) to `path` as an Anki deck."""
    from polyglotic_desktop.core.learning.languages import Tier, tier_of

    if learner.deck_writer is None:
        raise RuntimeError("no deck file writer")
    pack = None if tier_of(learner.language) is Tier.FULL else learner.language
    export = words.export(learner.describe, pack, learner.language)
    sentences = (
        attach_clips(export.sentences)
        if attach_clips is not None and export.sentences
        else export.sentences
    )
    path.write_bytes(learner.deck_writer.build(export.notes, sentences=sentences))
    return export.entry_ids


def write_csv(
    words: AnkiWords, learner: WordsLearner, path: Path
) -> tuple[EntryId, ...]:
    """Writes `words` to `path` as a CSV for Anki, as UTF-8."""
    export = words.export(learner.describe, language=learner.language)
    path.write_text(export.text, encoding="utf-8", newline="")
    return export.entry_ids


type Write = Callable[[AnkiWords, WordsLearner, Path], tuple[EntryId, ...]]
