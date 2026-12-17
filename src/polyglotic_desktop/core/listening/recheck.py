"""Rechecks for caption refresh and the tracking plan's line_flagged event.

When the first part of a continued caption changes, the app can ask the
server to transcribe the later part on its own. The result updates the
display only. The tracking plan still covers the retired "Looks wrong?"
comparison (decision 0131). Refreshes do not flag lines.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from polyglotic_desktop.core.listening.captions import Clause, Language
from polyglotic_desktop.core.listening.sources import Source
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.capture import SourceCategory

ANSWER_WITHIN_SEC = 30.0
"""How long to keep a queued request or wait for a refresh answer."""


class RecheckOutcome(StrEnum):
    """Outcomes the app recognises in the server's recheck_result."""

    CHECKED = "checked"
    BEST_UNAVAILABLE = "best_unavailable"
    TRY_LATER = "try_later"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class RecheckRequest:
    """One finished line's speech, to check on the best models. `audio` is
    the Ogg Opus as it was first sent: never logged."""

    caption_id: CaptionId
    source: Source
    speech_start: float
    speech_end: float
    audio: bytes = field(repr=False)
    spoken_language: Language | None  # None: detect
    targets: tuple[Language, ...]
    second_languages: Mapping[Language, Language] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RecheckResult:
    """The best models' version of a line, or why there's none. `clauses`
    is empty for a check that heard no words (and for every other outcome).
    `retry_after`: seconds, with TRY_LATER."""

    caption_id: CaptionId
    outcome: RecheckOutcome
    clauses: tuple[Clause, ...] = ()
    language: Language | None = None
    languages_heard: tuple[Language, ...] = ()
    retry_after: int | None = None
    processing_ms: int | None = None


class Answer(StrEnum):
    """The learner's answer on the comparison - optional."""

    BEST_RIGHT = "best_right"
    BOTH_FINE = "both_fine"
    BOTH_WRONG = "both_wrong"


class FlagOutcome(StrEnum):
    """How a flagged line's check came out, as the tracking plan counts it."""

    DIFFERS = "differs"
    SAME = "same"
    NO_WORDS = "no_words"
    BEST_UNAVAILABLE = "best_unavailable"
    TRY_LATER = "try_later"
    NOT_HELD = "not_held"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class LineFlagged:
    """Consent-only usage data for a closed comparison. The source category
    is unknown if the audio expired. The learner's answer is optional."""

    language: Language
    source_category: SourceCategory | None
    outcome: FlagOutcome
    answer: Answer | None
