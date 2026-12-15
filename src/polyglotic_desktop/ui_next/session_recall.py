"""On-demand gap recall in the kept transcript and saved sentences."""

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace

from PySide6.QtCore import QCoreApplication, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.app.session_recall import RECALL_CHOICES, RecallQuestion
from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.ui_next import glyphs, style
from polyglotic_desktop.ui_next.controls import Flow, label
from polyglotic_desktop.ui_next.glyphs import Glyph

_SAVED_QUESTION_COUNT = 3
"""Maximum recall prompts built per saved-sentences practice pass (matches session_recall)."""
_WORD_SPAN = re.compile(r"[^\W\d_]+")


def _part_link_words(
    sentence: SavedSentence, *, key_only: bool
) -> list[tuple[int, int, str]]:
    if sentence.edited:
        return []
    found: list[tuple[int, int, str]] = []
    cursor = 0
    for part in sentence.parts:
        if not part.original:
            continue
        offset = sentence.original.find(part.original, cursor)
        if offset < 0:
            continue
        cursor = offset + len(part.original)
        for link in part.links:
            if key_only and not link.key:
                continue
            start, end = link.original
            if 0 <= start < end <= len(part.original):
                word = part.original[start:end]
                if word == word.strip() and any(ch.isalpha() for ch in word):
                    found.append((offset + start, offset + end, word))
    return found


def _fallback_sentence_words(
    sentence: SavedSentence, saved_headwords: Sequence[str]
) -> list[tuple[int, int, str]]:
    text = sentence.original
    stripped_len = len(text.strip())
    if stripped_len <= 1:
        return []
    found: list[tuple[int, int, str]] = []
    seen: set[tuple[int, int]] = set()
    for headword in sorted(
        (w.strip() for w in saved_headwords if w.strip()),
        key=len,
        reverse=True,
    ):
        if len(headword) >= stripped_len or not any(ch.isalpha() for ch in headword):
            continue
        ascii_word = headword.isascii()
        pattern = (
            rf"(?<!\w){re.escape(headword)}(?!\w)"
            if ascii_word
            else re.escape(headword)
        )
        for match in re.finditer(pattern, text, re.IGNORECASE if ascii_word else 0):
            span = (match.start(), match.end())
            if span not in seen:
                seen.add(span)
                found.append((span[0], span[1], match.group(0)))
    for match in _WORD_SPAN.finditer(text):
        word = match.group(0)
        span = (match.start(), match.end())
        if (
            len(word) < stripped_len
            and span not in seen
            and any(c.isalpha() for c in word)
        ):
            seen.add(span)
            found.append((span[0], span[1], word))
    found.sort(key=lambda item: item[0])
    return found


def saved_sentences_recall(
    groups: Sequence[tuple[str, Sequence[SavedSentence], Sequence[str]]],
    *,
    allow_source: bool = False,
) -> tuple[tuple[RecallQuestion, ...], list[tuple[str, int]]]:
    """Build deterministic same-language recall questions from saved sentences.

    Returns `(questions, sources)` where each question's `line_number` indexes
    into `sources` when `allow_source` is True and the sentence keeps a
    transcript line reference, or `-1` otherwise.
    """
    by_lang: dict[
        str,
        tuple[
            dict[str, str],
            dict[str, tuple[RecallQuestion, tuple[str, int] | None]],
        ],
    ] = {}
    for default_lang, sentences, saved_headwords in groups:
        for sentence in sentences:
            if not sentence.original.strip():
                continue
            words = _part_link_words(sentence, key_only=True)
            if not words:
                words = _part_link_words(sentence, key_only=False)
            if not words:
                words = _fallback_sentence_words(sentence, saved_headwords)
            if not words:
                continue
            lang = sentence.spoken_language or default_lang
            choices, prompts = by_lang.setdefault(lang, ({}, {}))
            need_prompt = len(prompts) < _SAVED_QUESTION_COUNT
            source = (
                (sentence.session_id, sentence.line_number)
                if allow_source
                and sentence.session_id is not None
                and sentence.line_number is not None
                else None
            )
            for start, end, word in words:
                key = word.casefold()
                if len(choices) < RECALL_CHOICES:
                    choices.setdefault(key, word)
                if need_prompt and key not in prompts:
                    prompts[key] = (
                        RecallQuestion(
                            -1,
                            word,
                            f"{sentence.original[:start]}____{sentence.original[end:]}",
                            sentence.translation,
                            (),
                        ),
                        source,
                    )
                    need_prompt = False

    best_questions: tuple[RecallQuestion, ...] = ()
    best_sources: list[tuple[str, int]] = []
    for choices, prompts in by_lang.values():
        if len(choices) < RECALL_CHOICES or not prompts:
            continue
        built: list[RecallQuestion] = []
        sources: list[tuple[str, int]] = []
        for key, (prompt, source) in prompts.items():
            others = [word for other, word in choices.items() if other != key]
            shown = (prompt.missing_word, *others[: RECALL_CHOICES - 1])
            line_number = -1
            if source is not None:
                line_number = len(sources)
                sources.append(source)
            built.append(
                replace(
                    prompt,
                    line_number=line_number,
                    choices=tuple(sorted(shown, key=str.casefold)),
                )
            )
        if len(built) > len(best_questions):
            best_questions = tuple(built)
            best_sources = sources
    return best_questions, best_sources


def _tr(text: str) -> str:
    return QCoreApplication.translate("SessionRecall", text)


class SessionRecall(QWidget):
    line_wanted = Signal(int)

    def __init__(
        self,
        load: Callable[[], Iterator[tuple[RecallQuestion, ...] | None]],
        *,
        heading: str = "",
        heading_glyph: Glyph | None = None,
        on_open_study: Callable[[], bool] | None = None,
        toggle_text: str | None = None,
        toggle_name: str = "history.recall",
        empty_text: str | None = None,
        show_source: bool = True,
    ) -> None:
        super().__init__()
        self._load = load
        self._on_open_study = on_open_study
        self._empty_text = empty_text
        self._source_visible = show_source
        self._pending: Iterator[tuple[RecallQuestion, ...] | None] | None = None
        self._questions: tuple[RecallQuestion, ...] | None = None
        self._index = 0
        self._answer: str | None = None
        self._step = QTimer(self, singleShot=True)
        self._step.timeout.connect(self._read_page)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.heading_label: QLabel | None = None
        self.count_badge: QLabel | None = None
        if heading:
            if heading_glyph is not None:
                icon_view = QLabel(self)
                side = style.px(14)
                icon_view.setPixmap(
                    glyphs.icon(heading_glyph, style.current()["ACCENT"], side).pixmap(
                        side
                    )
                )
                header.addWidget(icon_view)
            self.heading_label = QLabel(heading, self)
            self.heading_label.setObjectName("session_page.saved_heading")
            self.heading_label.setProperty("sectionHeading", True)
            header.addWidget(self.heading_label)
            self.count_badge = QLabel("0", self)
            self.count_badge.setObjectName("session_page.saved_count")
            self.count_badge.setProperty("countPill", True)
            header.addWidget(self.count_badge)
        header.addStretch(1)

        self.toggle = QPushButton(toggle_text or _tr("Review these"), self)
        self.toggle.setObjectName(toggle_name)
        self.toggle.setCheckable(True)
        self.toggle.setProperty("kind", "quiet")
        self.toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle.setIcon(
            glyphs.icon(Glyph.WORDS, style.current()["TEXT_DIM"], style.px(13))
        )
        self.toggle.toggled.connect(self._toggle)
        header.addWidget(self.toggle)
        root.addLayout(header)

        self.body = QWidget(self)
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 4, 0, 4)
        body.setSpacing(6)
        self.progress = label("", "Dim", wrap=True)
        self.cue = self._reading_label()
        self.translation = self._reading_label()
        for element in (self.progress, self.cue, self.translation):
            body.addWidget(element)

        choices = Flow(spacing=8, line_spacing=6)
        self.answers = tuple(QPushButton() for _ in range(RECALL_CHOICES))
        for index, button in enumerate(self.answers):
            button.clicked.connect(lambda _checked=False, at=index: self._choose(at))
            choices.addWidget(button)
        body.addLayout(choices)

        review = Flow(spacing=8, line_spacing=6)
        self.result = self._reading_label()
        review.add_widget(self.result, 1)
        self.source = QPushButton(_tr("Show in transcript"))
        self.source.clicked.connect(self._show_source)
        review.addWidget(self.source)
        self.advance = QPushButton()
        self.advance.clicked.connect(self._advance)
        review.addWidget(self.advance)
        body.addLayout(review)
        root.addWidget(self.body)
        self.body.hide()

    @staticmethod
    def _reading_label() -> QLabel:
        item = QLabel()
        item.setTextFormat(Qt.TextFormat.PlainText)
        item.setWordWrap(True)
        item.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        return item

    def reset(self, *, collapse: bool = False) -> None:
        """Drop cached recall questions when the underlying lines change."""
        self._step.stop()
        self._pending = None
        self._questions = None
        self._index = 0
        self._answer = None
        if collapse and self.toggle.isChecked():
            self.toggle.setChecked(False)
        elif self.toggle.isChecked():
            self._toggle(True)
        else:
            self.body.hide()

    def _toggle(self, shown: bool) -> None:
        if shown and self._on_open_study is not None and self._on_open_study():
            self.toggle.setChecked(False)
            return
        self.body.setVisible(shown)
        if shown:
            if self._questions is None:
                if self._pending is None:
                    self._pending = self._load()
                self._step.start(0)
            self._render()
        else:
            self._step.stop()

    def _read_page(self) -> None:
        assert self._pending is not None
        self._questions = next(self._pending, ())
        if self._questions is None:
            self._step.start(0)
        else:
            self._pending = None
            self._render()

    def _current(self) -> RecallQuestion | None:
        questions = self._questions or ()
        return questions[self._index] if self._index < len(questions) else None

    def _choose(self, index: int) -> None:
        question = self._current()
        if question is not None and self._answer is None:
            self._answer = question.choices[index]
            self._render()

    def _show_source(self) -> None:
        question = self._current()
        if question is not None:
            self.line_wanted.emit(question.line_number)

    def _advance(self) -> None:
        self._index = self._index + 1 if self._current() is not None else 0
        self._answer = None
        self._render()

    def _render(self) -> None:
        question = self._current()
        answered = self._answer is not None
        total = len(self._questions or ())
        if question is not None:
            self.progress.setText(
                _tr("Question {at} of {total}").format(at=self._index + 1, total=total)
            )
        elif self._questions is None:
            self.progress.setText(_tr("Finding lines for recall…"))
        elif total:
            self.progress.setText(_tr("Recall complete"))
        else:
            self.progress.setText(
                self._empty_text
                or _tr("There aren’t enough words in this session for recall.")
            )

        self.cue.setVisible(question is not None)
        self.translation.setVisible(question is not None)
        self.source.setVisible(
            question is not None
            and answered
            and self._source_visible
            and question.line_number >= 0
        )
        self.result.setVisible(question is not None and answered)
        self.advance.setVisible(bool(total))
        if question is None:
            self.advance.setText(_tr("Again"))
        else:
            self.advance.setText(_tr("Next") if answered else _tr("Skip"))
        for button in self.answers:
            button.setVisible(question is not None)
            button.setEnabled(not answered)
        if question is not None:
            self.cue.setText(question.cue)
            self.translation.setText(question.translation)
            for button, word in zip(self.answers, question.choices, strict=True):
                button.setText(word.replace("&", "&&"))
            if answered:
                self.result.setText(
                    _tr("Right.")
                    if self._answer == question.missing_word
                    else _tr("It was {word}.").format(word=question.missing_word)
                )
