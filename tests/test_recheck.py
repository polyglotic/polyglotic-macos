""" "Looks wrong?" (project 101): what differs between two versions of a line
and the transcript keeping the better line. Domain level, no Qt."""

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.recent_speech import HeldSpeech, RecentSpeech
from polyglotic_desktop.core.listening.recheck import (
    differences,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
from polyglotic_desktop.ports.capture import SourceCategory

EN = Language("en")
SMALL = (Clause("Mình đi ăn chước nha.", {EN: "We'll go eat chước."}),)
BEST = (Clause("Mình đi ăn trước nha.", {EN: "Let's go eat first."}),)


def boxed(text: str, spans: list[tuple[int, int]]) -> list[str]:
    return [text[a:b] for a, b in spans]


def test_differences_are_whole_words_in_spaced_languages() -> None:
    before, after = "Mình đi ăn chước nha.", "Mình đi ăn trước nha."
    mine, theirs = differences(before, after)
    assert boxed(before, mine) == ["chước"] and boxed(after, theirs) == ["trước"]
    before, after = "We'll go eat chước.", "Let's go eat first."
    mine, theirs = differences(before, after)
    assert boxed(before, mine) == ["We'll", "chước"]  # "We" + "ll", joined
    assert boxed(after, theirs) == ["Let's", "first"]


def test_differences_are_characters_in_chinese() -> None:
    before, after = "这个操做有点难。", "这个操作有点难。"
    mine, theirs = differences(before, after)
    assert boxed(before, mine) == ["做"] and boxed(after, theirs) == ["作"]


def test_neighbouring_differences_make_one_box_and_punctuation_alone_none() -> None:
    before, after = "I saw a red car today", "I saw the blue bus today"
    mine, theirs = differences(before, after)
    assert boxed(before, mine) == ["a red car"]
    assert boxed(after, theirs) == ["the blue bus"]
    assert differences("Hello, world.", "Hello world!") == ([], [])
    assert differences("Hello", "hello") == ([], [])  # case isn't a mistake
    mine, theirs = differences("one two", "one two three")
    assert mine == [] and boxed("one two three", theirs) == ["three"]


def finished(caption: str, clauses: tuple[Clause, ...]) -> CaptionUpdate:
    return CaptionUpdate(
        CaptionId(caption),
        SourceId("source-1"),
        CaptionKind.FINISHED,
        clauses,
        Language("vi"),
        (Language("vi"),),
    )


class NoDetector:
    def feed(self, start: float, audio: object) -> list[object]:
        return []


def test_the_pipeline_hands_out_held_speech_by_caption_id() -> None:
    pipeline = SpeechPipeline(
        NoDetector,  # type: ignore[arg-type]
        timing=None,  # type: ignore[arg-type]
        recent=RecentSpeech(lambda: 4.0),
    )
    held = HeldSpeech(
        CaptionId("c1"), SourceId("app"), SourceCategory.VIDEO, 1.0, 3.0, b"OggS"
    )
    pipeline.recent.add(held)
    assert pipeline.get(CaptionId("c1")) == held
    assert pipeline.get(CaptionId("c2")) is None  # not held (any more)
    pipeline.forget_recent()
    assert pipeline.get(CaptionId("c1")) is None
