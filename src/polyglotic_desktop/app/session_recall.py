"""Build optional recall from the exact words already kept in a session."""

import json
from collections.abc import Iterator
from dataclasses import dataclass, field, replace

from polyglotic_desktop.ports.history import SessionLine, SessionLines

_QUESTION_COUNT = 3
"""Maximum recall lines per session (1–3 available), as agreed in decision 272."""

RECALL_CHOICES = 4
"""Exactly four choices per question so each offers three distractors."""

_READ_PAGE = 64
"""Read 64 archive lines per UI turn (16–128 lines) to keep the window responsive."""


@dataclass(frozen=True, slots=True)
class RecallQuestion:
    line_number: int
    missing_word: str
    cue: str
    translation: str
    choices: tuple[str, ...]


def _words(
    original: str, raw: str, *, key_links: bool
) -> Iterator[tuple[int, int, str]]:
    try:
        spans = json.loads(raw)
    except (TypeError, ValueError):
        return
    if not isinstance(spans, list):
        return
    for span in spans:
        if not isinstance(span, dict) or (key_links and span.get("key") is not True):
            continue
        area = span.get("original")
        if not isinstance(area, list) or len(area) != 2:
            continue
        start, end = area
        if type(start) is not int or type(end) is not int:
            continue
        if 0 <= start < end <= len(original):
            word = original[start:end]
            if word == word.strip() and any(letter.isalpha() for letter in word):
                yield start, end, word


@dataclass(slots=True)
class _Language:
    choices: dict[str, str] = field(default_factory=dict)
    prompts: dict[str, RecallQuestion] = field(default_factory=dict)

    def add(self, line: SessionLine) -> None:
        words = tuple(_words(line.original, line.links_json, key_links=True))
        if not words:
            words = tuple(_words(line.original, line.words_json, key_links=False))
        new_prompt = len(self.prompts) < _QUESTION_COUNT
        for start, end, word in words:
            key = word.casefold()
            if len(self.choices) < RECALL_CHOICES:
                self.choices.setdefault(key, word)
            if new_prompt and key not in self.prompts:
                self.prompts[key] = RecallQuestion(
                    line.number,
                    word,
                    f"{line.original[:start]}____{line.original[end:]}",
                    line.translation,
                    (),
                )
                new_prompt = False

    def questions(self) -> tuple[RecallQuestion, ...]:
        if len(self.choices) < RECALL_CHOICES:
            return ()
        questions = []
        for key, prompt in self.prompts.items():
            others = [word for other, word in self.choices.items() if other != key]
            shown = (prompt.missing_word, *others[: RECALL_CHOICES - 1])
            questions.append(
                replace(prompt, choices=tuple(sorted(shown, key=str.casefold)))
            )
        return tuple(questions)


def session_recall(
    archive: SessionLines, session_id: str
) -> Iterator[tuple[RecallQuestion, ...] | None]:
    """Yield one page's progress, then deterministic questions for one language.

    Only the as-heard text and its exact spans are used. There are no learning,
    dictionary or archive writes, and no extra data is read until requested.
    """
    languages: dict[str, _Language] = {}
    after: int | None = None
    while lines := archive.lines_after(session_id, after, limit=_READ_PAGE):
        for line in lines:
            if line.by_you or not line.spoken_language or not line.translation.strip():
                continue
            language = languages.setdefault(line.spoken_language, _Language())
            language.add(line)
            if (
                len(language.choices) == RECALL_CHOICES
                and len(language.prompts) == _QUESTION_COUNT
            ):
                yield language.questions()
                return
        after = lines[-1].number
        yield None
    yield max(
        (language.questions() for language in languages.values()), key=len, default=()
    )
