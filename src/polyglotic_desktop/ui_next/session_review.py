"""An ended listening session's review: its caption window's Side panel."""

from __future__ import annotations

import contextlib
import logging
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QDir, Qt, Signal
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QPushButton

from polyglotic_desktop.core.learning.languages import Tier, tier_of
from polyglotic_desktop.core.learning.vocabulary import words_and_sentences
from polyglotic_desktop.ui_next.views.sentences import saved_key
from polyglotic_desktop.ui_next.words_page import export_said, write_deck

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from PySide6.QtWidgets import QWidget

    from polyglotic_desktop.app.listening.caption_feed import CaptionSessionRecord
    from polyglotic_desktop.app.sessions import FinishedHistorySession
    from polyglotic_desktop.core.learning.saved_words import SavedWord
    from polyglotic_desktop.core.learning.sentences import SavedSentence
    from polyglotic_desktop.core.learning.vocabulary import AnkiWords
    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.core.shared import EntryId
    from polyglotic_desktop.ui_next.save_folder import SaveFolder
    from polyglotic_desktop.ui_next.transcripts import Transcripts
    from polyglotic_desktop.ui_next.views.words import WordsLearner


class _ReviewLearners(Protocol):
    @property
    def every(self) -> Iterable[WordsLearner]: ...


@dataclass(frozen=True)
class _Saves:
    learner: WordsLearner
    words: list[SavedWord]
    sentences: list[SavedSentence]


@dataclass
class SessionReview:
    record: CaptionSessionRecord
    transcripts: Transcripts
    tools: _ReviewLearners | None

    def prepare(
        self, finished: FinishedHistorySession
    ) -> tuple[int, Callable[[str, SourceId], None]]:
        """Capture the saved items before the next listening session starts."""
        started, ended = finished.started_at, finished.ended_at
        saves: list[_Saves] = []
        if started is not None and self.tools is not None:
            session_ids = set(finished.session_ids)
            by_vocabulary = {each.vocabulary: each for each in self.tools.every}
            for learner in by_vocabulary.values():
                vocabulary = learner.vocabulary
                words = vocabulary.words_first_saved_between(started, ended)
                sentences = [
                    sentence
                    for sentence in vocabulary.sentences
                    if sentence.session_id in session_ids
                    or (
                        sentence.session_id is None
                        and started <= sentence.saved_at <= ended
                    )
                ]
                if words or sentences:
                    saves.append(_Saves(learner, words, sentences))

        def review(key: str, source: SourceId) -> None:
            self._open(key, source, finished, saves)

        return sum(len(items.words) + len(items.sentences) for items in saves), review

    def _open(
        self,
        key: str,
        source: SourceId,
        finished: FinishedHistorySession,
        saves: list[_Saves],
    ) -> None:
        """Kept, not kept or never kept alike: the caption window's own Side
        panel opens on Saved at the session's first saved line from `source`,
        with those saves ready for the one-press Anki export (1017 part 1
        section 4: the panel stays as the session's review)."""
        session = finished.source_sessions.get(str(source))
        occurrences = self.transcripts.windows.saved_occurrences.entries
        sources = {saved: location[0] for location, saved in occurrences.items()}
        scoped = [
            _Saves(
                items.learner,
                items.words,
                [
                    sentence
                    for sentence in items.sentences
                    if (sentence.session_id == session or sentence.session_id is None)
                    and sources.get((items.learner.vocabulary, sentence.id), source)
                    == source
                ],
            )
            for items in saves
        ]
        saved = {
            (items.learner.vocabulary, sentence.id)
            for items in scoped
            for sentence in items.sentences
        }
        transcript = self.transcripts.transcripts.get(key)
        caption = (
            next(
                (
                    item.caption_id
                    for item in transcript.lines
                    if occurrences.get(saved_key(item)) in saved
                ),
                None,
            )
            if transcript is not None
            else None
        )
        panel = self.transcripts.side_panels.review(key, caption)
        if panel is not None:
            box = panel.review_box
            self._attach_export(box, scoped)
            layout = box.layout()
            box.setVisible(layout is not None and layout.count() > 0)

    def _attach_export(self, view: QWidget, saves: list[_Saves]) -> None:
        snapshots = []
        for items in saves:
            if (
                not (items.words or items.sentences)
                or items.learner.deck_writer is None
            ):
                continue
            snapshot = items.learner.vocabulary.anki_words()
            saved = {word.entry_id: word for word in items.words}
            snapshots.append(
                (
                    replace(
                        snapshot,
                        statuses={
                            entry: snapshot.statuses[entry]
                            for entry in saved
                            if entry in snapshot.statuses
                        },
                        saved=saved,
                        deck={
                            entry: snapshot.deck[entry]
                            for entry in saved
                            if entry in snapshot.deck
                        },
                        sentences=items.sentences,
                    ),
                    items.learner,
                )
            )
        _attach_session_anki_export(view, self.transcripts.save_folder, snapshots)


log = logging.getLogger(__name__)


def _tr(text: str) -> str:
    return QApplication.translate("Words", text)


def _write_decks(
    snapshots: Sequence[tuple[AnkiWords, WordsLearner]], path: Path
) -> tuple[tuple[EntryId, ...], ...]:
    if len(snapshots) == 1:
        words, learner = snapshots[0]
        return (write_deck(words, learner, path),)
    writer = snapshots[0][1].deck_writer
    if writer is None:
        raise RuntimeError("no deck file writer")
    exports = [
        words.export(
            learner.describe,
            None if tier_of(learner.language) is Tier.FULL else learner.language,
            learner.language,
        )
        for words, learner in snapshots
    ]
    path.write_bytes(
        writer.build(
            tuple(note for export in exports for note in export.notes),
            sentences=tuple(
                sentence for export in exports for sentence in export.sentences
            ),
        )
    )
    return tuple(export.entry_ids for export in exports)


class _SessionAnkiButton(QPushButton):
    written = Signal(object, object)


def _attach_session_anki_export(
    view: QWidget,
    folder: SaveFolder,
    snapshots: Sequence[tuple[AnkiWords, WordsLearner]],
) -> None:
    """Give the reviewed transcript the Words deck export for its saved items."""
    name = "session_review.export_anki"
    if (old := view.findChild(_SessionAnkiButton, name)) is not None:
        old.hide()
        old.deleteLater()
    if not snapshots:
        return
    layout = view.layout()
    assert layout is not None
    button = _SessionAnkiButton(_tr("Export to Anki"), view)
    button.setObjectName(name)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    layout.addWidget(button)

    def done(path: Path, exported: tuple[tuple[EntryId, ...], ...] | None) -> None:
        button.setEnabled(True)
        button.setText(_tr("Export to Anki"))
        count, sentences = words_and_sentences(
            entry for group in exported or () for entry in group
        )
        if exported is not None:
            for (snapshot, learner), entries in zip(snapshots, exported, strict=True):
                learner.vocabulary.mark_exported(entries, snapshot=snapshot)
            folder.saved(path)
        message = export_said(
            count if exported is not None else None,
            QDir.toNativeSeparators(str(path)),
            False,
            sentences,
        )
        result.setText(message)
        result.show()

    result = QLabel(view)
    result.hide()
    result.setWordWrap(True)
    layout.addWidget(result)
    button.destroyed.connect(result.deleteLater)
    button.written.connect(done, Qt.ConnectionType.QueuedConnection)

    def choose() -> None:
        selected, _ = QFileDialog.getSaveFileName(
            view,
            _tr("Export an Anki deck"),
            folder.start("polyglotic-words.apkg"),
            _tr("Anki deck files (*.apkg)"),
        )
        if not selected:
            return
        path = Path(selected)
        button.setEnabled(False)
        button.setText(_tr("Saving {name}…").format(name=path.name))

        def run() -> None:
            try:
                exported = _write_decks(snapshots, path)
            except OSError as problem:
                log.warning("Anki export not written: %s", type(problem).__name__)
                exported = None
            with contextlib.suppress(RuntimeError):
                button.written.emit(path, exported)

        threading.Thread(target=run, name="anki export").start()

    button.clicked.connect(choose)
