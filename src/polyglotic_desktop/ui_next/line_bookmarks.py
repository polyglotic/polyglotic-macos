"""Save a caption occurrence or a strip selection on behalf of one surface."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QCoreApplication, QObject, QPoint, Signal, Slot
from PySide6.QtGui import QCursor
from shiboken6 import isValid

from polyglotic_desktop.core.learning.sentences import SentenceId
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.ui_next.kit.copying import saved_feedback
from polyglotic_desktop.ui_next.kit.line_actions import (
    UNDO_TOAST_SEC,
    SavedOccurrences,
    UndoUnsave,
)
from polyglotic_desktop.ui_next.kit.toast import Toast, show_toast
from polyglotic_desktop.ui_next.sentence_card import retry_sentence_save
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.sentences import (
    SavedKey,
    Selected,
    forget_unsaved,
    save_occurrence,
    saved_key,
)

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
    from polyglotic_desktop.ui_next.views.save_strip_lines import StripSavePayload


class LineBookmarkController(QObject):
    saved = Signal()
    open_requested = Signal(str, str)

    def __init__(
        self,
        parent: CaptionWindow | CaptionLineCanvas[Any],
        bookmarks: SavedOccurrences,
        changed: Callable[[], None],
        *,
        caption: bool = False,
    ) -> None:
        super().__init__(parent)
        self._surface = parent
        self._bookmarks = bookmarks
        self._changed = changed
        self._caption = caption
        self._undo = UndoUnsave()
        self._undo_keys: set[SavedKey] = set()
        self.on_unsave_finalized: Callable[[str, SentenceId], None] | None = None
        self._toast: Toast | None = None
        bookmarks.changed.connect(self._refresh)
        parent.destroyed.connect(self._undo.clear)

    @Slot()
    def _refresh(self) -> None:
        if isValid(self._surface):
            self._changed()

    def learning_changed(self) -> None:
        if forget_unsaved(self._bookmarks.entries):
            self._bookmarks.changed.emit()

    def dismiss_undo(self) -> None:
        if self._toast is not None and isValid(self._toast):
            self._toast.dismiss()

    def undo(self) -> bool:
        return self._undo.undo()

    def toggle(
        self, line: Line, found: Selected | None, at: QPoint | None = None
    ) -> bool:
        key = saved_key(line)
        if (
            not isValid(self._surface)
            or self._surface.learner is None
            or key in self._bookmarks.pending
        ):
            return False
        if key in self._bookmarks.entries:
            self._unsave(key, at)
            return True
        if not self._caption and key in self._undo_keys and self.undo():
            self.dismiss_undo()
            return True
        return self.keep(line, found, at=at)

    def _unsave(self, key: SavedKey, at: QPoint | None) -> None:
        # Remove all aliases before unsave publishes the vocabulary change.
        entries = self._bookmarks.entries
        entry = entries[key]
        vocabulary, sentence_id = entry
        keys = {k for k, value in entries.items() if value == entry}
        for alias in keys:
            del entries[alias]
        sentence = vocabulary.sentence(sentence_id)
        vocabulary.unsave_sentence(sentence_id, keep_clip=sentence is not None)
        if sentence is not None:
            language = sentence.spoken_language

            def restore() -> None:
                vocabulary.restore_sentence(sentence)
                for alias in keys:
                    entries.setdefault(alias, entry)
                self._bookmarks.changed.emit()

            def finalize() -> None:
                vocabulary.delete_sentence_clip(sentence_id)
                if self.on_unsave_finalized is not None:
                    self.on_unsave_finalized(language, sentence_id)

            self.dismiss_undo()
            self._undo_keys = keys
            self._undo.offer(restore, finalize)
            if isValid(self._surface):
                self._offer_undo(at)
            else:
                self._undo.clear()
        self._bookmarks.changed.emit()

    def _offer_undo(self, at: QPoint | None) -> None:
        text = QCoreApplication.translate("CaptionWindow", "Caption unsaved — Undo")
        if self._caption:
            show_toast(
                text,
                self._surface,
                at,
                duration=UNDO_TOAST_SEC.value,
                action=self.undo,
                expired=self._undo.clear,
            )
        else:
            # Transcript undo survives other notifications in the same window.
            if self._toast is None or not isValid(self._toast):
                self._toast = Toast(self._surface.window())
                self._toast.setObjectName("transcript_window.undo")
            self._toast.show_message(
                text,
                self._surface,
                duration=UNDO_TOAST_SEC.value,
                action=self.undo,
                expired=self._undo.clear,
            )

    def keep(
        self,
        line: Line,
        found: Selected | None,
        *,
        at: QPoint | None = None,
        on_saved: Callable[[Vocabulary, SentenceId], None] | None = None,
    ) -> bool:
        if found is None or not isValid(self._surface):
            return False
        key = saved_key(line)
        line_for = self._surface.line_for
        reference = line_for(line.caption_id)

        def commit(vocabulary: Vocabulary) -> SentenceId:
            return save_occurrence(
                vocabulary,
                found,
                line,
                lambda cid: reference or line_for(cid),
                clip=True,
            )

        self._request(
            self._bookmarks.session,
            [key],
            found.language,
            commit,
            at,
            on_saved=on_saved,
            whole_line=True,
        )
        return key in self._bookmarks.pending or key in self._bookmarks.entries

    def save_strip(
        self,
        session: object,
        keys: Sequence[SavedKey],
        payload: StripSavePayload,
        *,
        at: QPoint | None = None,
        after_saved: Callable[[Vocabulary, SentenceId], None] | None = None,
        same_session: Callable[[], bool] | None = None,
        owner: tuple[Vocabulary, SentenceId] | None = None,
        toast_on_save: bool = False,
    ) -> None:
        from polyglotic_desktop.ui_next.save_strip import commit_strip_save

        self._request(
            session,
            keys,
            payload.language or None,
            lambda vocabulary: commit_strip_save(vocabulary, payload).id,
            at,
            after_saved=after_saved,
            same_session=same_session,
            owner=owner,
            toast_on_save=toast_on_save,
        )

    def _request(
        self,
        session: object,
        keys: Sequence[SavedKey],
        language: str | None,
        commit: Callable[[Vocabulary], SentenceId],
        at: QPoint | None,
        *,
        whole_line: bool = False,
        on_saved: Callable[[Vocabulary, SentenceId], None] | None = None,
        after_saved: Callable[[Vocabulary, SentenceId], None] | None = None,
        same_session: Callable[[], bool] | None = None,
        owner: tuple[Vocabulary, SentenceId] | None = None,
        toast_on_save: bool = False,
    ) -> None:
        surface = self._surface
        bookmarks = self._bookmarks
        entries = bookmarks.entries

        def current() -> bool:
            return (
                isValid(surface)
                and isValid(self)
                and session is bookmarks.session
                and (same_session is None or same_session())
            )

        def start() -> None:
            if not current() or surface.learner is None:
                return
            if whole_line and keys[0] in entries:
                return
            if owner is not None:
                keep(owner[0])
            else:
                bookmarks.request_vocabulary(
                    session,
                    keys,
                    surface.learner,
                    language,
                    surface.sentence_vocabulary,
                    keep,
                )

        def keep(vocabulary: Vocabulary | None) -> None:
            if not current():
                return
            try:
                sentence_id = commit(vocabulary) if vocabulary is not None else None
            except ValueError:
                sentence_id = None
            if not current():
                return
            if sentence_id is None or vocabulary is None:
                retry_sentence_save(
                    surface, at if self._caption else QCursor.pos(), start
                )
                return
            if owner is not None:
                for key, entry in list(entries.items()):
                    if entry == owner:
                        del entries[key]
            for key in keys:
                entries[key] = (vocabulary, sentence_id)
            self._undo_keys.difference_update(keys)
            bookmarks.changed.emit()
            if not current():
                return
            if after_saved is not None:
                after_saved(vocabulary, sentence_id)
            if on_saved is not None:
                on_saved(vocabulary, sentence_id)
            elif self._caption:

                def open_sentence() -> None:
                    if current():
                        self.open_requested.emit(language or "", sentence_id)

                self.saved.emit()
                if current():
                    show_toast(
                        "{saved} — {open}".format(
                            saved=saved_feedback(),
                            open=QCoreApplication.translate(
                                "SidePanel", "Open in Polyglotic"
                            ),
                        ),
                        surface,
                        at,
                        action=open_sentence,
                    )
            elif whole_line or toast_on_save:
                show_toast(saved_feedback(), surface, QCursor.pos())

        start()
