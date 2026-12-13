"""Worker-side matching of live saved words to kept History lines."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from polyglotic_desktop.ports.history import SessionLine, SessionMark


@dataclass(frozen=True, slots=True)
class AddMarkOp:
    mark: SessionMark


@dataclass(frozen=True, slots=True)
class RemoveMarkOp:
    kind: str
    saved_id: str


@dataclass(frozen=True, slots=True)
class PendingWordMark:
    saved_id: str
    headword: str
    source_sentence: str
    session_id: str | None = None
    line_number: int | None = None


type MarkOp = AddMarkOp | RemoveMarkOp | PendingWordMark
MARK_OPS = (AddMarkOp, RemoveMarkOp, PendingWordMark)


def saved_word_op(
    saved_id: str,
    headword: str,
    source_sentence: str,
    *,
    session_id: str | None = None,
    line_number: int | None = None,
    has_active: bool = False,
) -> PendingWordMark | None:
    if session_id is not None and line_number is not None:
        return PendingWordMark(
            saved_id, headword, source_sentence, session_id, line_number
        )
    if has_active:
        return PendingWordMark(saved_id, headword, source_sentence)
    return None


class SessionMarkSubscription:
    """Routes live and archived word/sentence mark saves onto History's worker."""

    def __init__(
        self,
        enqueue: Callable[[MarkOp], None],
        has_active: Callable[[], bool],
    ) -> None:
        self._enqueue = enqueue
        self._has_active = has_active

    def add_mark(self, mark: SessionMark) -> None:
        self._enqueue(AddMarkOp(mark))

    def remove_mark(self, kind: str, saved_id: str) -> None:
        self._enqueue(RemoveMarkOp(kind, saved_id))

    def word_saved(
        self,
        saved_id: str,
        headword: str,
        source_sentence: str,
        *,
        session_id: str | None = None,
        line_number: int | None = None,
    ) -> None:
        op = saved_word_op(
            saved_id,
            headword,
            source_sentence,
            session_id=session_id,
            line_number=line_number,
            has_active=self._has_active(),
        )
        if op is not None:
            self._enqueue(op)


def word_span(text: str, word: str) -> tuple[int, int]:
    if not text or not word:
        return 0, 0
    at = text.find(word)
    if at < 0:
        at = text.casefold().find(word.casefold())
    return (at, at + len(word)) if at >= 0 else (0, 0)


def match_word_mark(
    item: PendingWordMark, active_lines: dict[str, list[tuple[int, str]]]
) -> SessionMark | None:
    if item.session_id is not None and item.line_number is not None:
        start, end = word_span(item.source_sentence, item.headword)
        return SessionMark(
            item.session_id, item.line_number, "word", item.saved_id, start, end
        )
    sentence = item.source_sentence.strip()
    if sentence:
        for session_id, lines in active_lines.items():
            for number, original in reversed(lines):
                stripped = original.strip()
                if stripped and (
                    stripped == sentence or sentence in stripped or stripped in sentence
                ):
                    start, end = word_span(original, item.headword)
                    return SessionMark(
                        session_id, number, "word", item.saved_id, start, end
                    )
    if item.headword:
        folded = item.headword.casefold()
        for session_id, lines in active_lines.items():
            for number, original in reversed(lines):
                if folded in original.casefold():
                    start, end = word_span(original, item.headword)
                    return SessionMark(
                        session_id, number, "word", item.saved_id, start, end
                    )
    return None


class WorkerMarkTracker:
    """Tracks open-session lines on History's worker so word saves match off the UI thread."""

    def __init__(self) -> None:
        self._active: dict[str, list[tuple[int, str]]] = {}
        self._pending: dict[str, PendingWordMark] = {}

    def record_lines(
        self,
        session_id: str,
        lines: list[SessionLine],
        write_mark: Callable[[SessionMark], None],
    ) -> None:
        written = self._active.setdefault(session_id, [])
        written.extend((line.number, line.original) for line in lines)
        if not self._pending:
            return
        for saved_id, pending in list(self._pending.items()):
            matched = match_word_mark(pending, {session_id: written})
            if matched is not None:
                write_mark(matched)
                del self._pending[saved_id]

    def match_or_defer(self, item: PendingWordMark) -> SessionMark | None:
        matched = match_word_mark(item, self._active)
        if matched is None and item.session_id is None:
            self._pending[item.saved_id] = item
        return matched

    def discard_pending(self, kind: str, saved_id: str) -> None:
        if kind == "word":
            self._pending.pop(saved_id, None)

    def end_session(
        self,
        session_id: str,
        write_mark: Callable[[SessionMark], None] | None,
    ) -> None:
        ended_lines = self._active.pop(session_id, None)
        if write_mark is not None and self._pending and ended_lines:
            for saved_id, pending in list(self._pending.items()):
                matched = match_word_mark(pending, {session_id: ended_lines})
                if matched is None and not self._active:
                    last_num, last_text = ended_lines[-1]
                    start, end = word_span(last_text, pending.headword)
                    matched = SessionMark(
                        session_id, last_num, "word", pending.saved_id, start, end
                    )
                if matched is not None:
                    write_mark(matched)
                    del self._pending[saved_id]
        if not self._active:
            self._pending.clear()

    def clear(self) -> None:
        self._active.clear()
        self._pending.clear()

    def apply(
        self,
        item: MarkOp,
        add_mark: Callable[[SessionMark], None],
        remove_mark: Callable[[str, str], bool],
        saved: Callable[[str], None],
        report_failure: Callable[[str], None],
    ) -> None:
        if isinstance(item, AddMarkOp):
            try:
                add_mark(item.mark)
                saved(item.mark.session_id)
            except OSError:
                report_failure(item.mark.session_id)
        elif isinstance(item, PendingWordMark):
            if matched := self.match_or_defer(item):
                try:
                    add_mark(matched)
                    saved(matched.session_id)
                except OSError:
                    report_failure(matched.session_id)
        else:
            self.discard_pending(item.kind, item.saved_id)
            try:
                if remove_mark(item.kind, item.saved_id):
                    saved("")
            except OSError:
                pass
