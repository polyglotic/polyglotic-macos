"""Record protocol-v1 streams as plain caption-model view states.

Run ``uv run python -m tools.rebuild_fixtures.record`` from the repository root.
The streams below are deliberately small, public/made-up test utterances; never
add captured user speech here.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from polyglotic_desktop.connection import listening, protocol
from polyglotic_desktop.core.listening.caption_model import (
    CaptionModel,
    Link,
    caption_model,
)
from polyglotic_desktop.core.listening.captions import Language, WordClass, WordLink
from polyglotic_desktop.core.listening.history import CaptionHistory
from tools.rebuild_fixtures import learning

ROOT = Path(__file__).parents[2]
FIXTURES = ROOT / "fixtures" / "rebuild"
START = datetime(2026, 11, 24, tzinfo=UTC)


@dataclass(frozen=True)
class Spec:
    name: str
    covers: tuple[str, ...]
    target: str | None
    mode: str
    max_lines: int
    events: tuple[tuple[float, dict[str, Any]], ...]
    readings: dict[str, str] | None = None


def link(
    original: tuple[int, int],
    translation: tuple[int, int],
    *,
    key: bool = True,
    confidence: float = 0.9,
    original_pos: str | None = None,
    translation_pos: str | None = None,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "original": list(original),
        "translation": list(translation),
        "key": key,
        "confidence": confidence,
    }
    if original_pos is not None:
        value["original_pos"] = original_pos
    if translation_pos is not None:
        value["translation_pos"] = translation_pos
    return value


def clause(
    original: str,
    translation: str | None = None,
    *,
    target: str = "en",
    links: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    value: dict[str, Any] = {"original": original}
    if translation is not None:
        value["translations"] = {target: translation}
    if links:
        value["links"] = {target: links}
    return value


def message(
    cid: str,
    kind: str,
    language: str,
    clauses: list[dict[str, Any]],
    *,
    source: str = "speaker-a",
    replaces: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "type": "caption_update",
        "caption_id": cid,
        "source_id": source,
        "kind": kind,
        "language": language,
        "languages_heard": [language],
        "clauses": clauses,
        "replaces": list(replaces),
    }


ZH_LINKS = [
    link((0, 2), (0, 5), original_pos="pronoun", translation_pos="pronoun"),
    link((3, 5), (22, 27), original_pos="noun", translation_pos="noun"),
]
EN_LINKS = [
    link((0, 5), (0, 2), original_pos="pronoun", translation_pos="pronoun"),
    link((17, 22), (3, 5), original_pos="noun", translation_pos="noun"),
]


def specs() -> tuple[Spec, ...]:
    zh = clause(
        "你好，今天天气很好。", "Hello, the weather is nice today.", links=ZH_LINKS
    )
    en = clause("Hello, nice weather.", "你好，天气很好。", target="zh", links=EN_LINKS)
    ja = clause(
        "明日は学校へ行きます。",
        "I will go to school tomorrow.",
        links=[link((0, 2), (20, 28)), link((3, 5), (13, 19))],
    )
    return (
        Spec(
            "mandarin_to_english",
            ("B-D1",),
            "en",
            "everyday-instant",
            3,
            ((0, message("zh1", "finished", "zh", [zh])),),
        ),
        Spec(
            "english_to_mandarin",
            ("B-D1",),
            "zh",
            "steady",
            3,
            ((0, message("en1", "finished", "en", [en])),),
        ),
        Spec(
            "japanese_readings",
            ("B-D1", "B-D4"),
            "en",
            "steady",
            3,
            ((0, message("ja1", "finished", "ja", [ja])),),
            {"明": "あ", "日": "した", "学": "がく", "校": "こう", "行": "い"},
        ),
        Spec(
            "word_link_classes",
            ("B-D3",),
            "en",
            "everyday-instant",
            3,
            ((0, message("pos1", "finished", "zh", [zh])),),
        ),
        Spec(
            "word_link_class_unavailable",
            ("B-D3",),
            "en",
            "steady",
            3,
            (
                (
                    0,
                    message(
                        "pos2",
                        "finished",
                        "zh",
                        [
                            clause(
                                "猫睡觉。",
                                "The cat sleeps.",
                                links=[link((0, 1), (4, 7))],
                            )
                        ],
                    ),
                ),
            ),
        ),
        Spec(
            "live_supersedes_words",
            ("B-L1",),
            "en",
            "everyday-instant",
            3,
            (
                (
                    0,
                    message(
                        "live1", "live", "en", [clause("I like", "我喜欢", target="zh")]
                    ),
                ),
                (
                    0.8,
                    message(
                        "live1",
                        "live",
                        "en",
                        [clause("I love it", "我很喜欢", target="zh")],
                    ),
                ),
            ),
        ),
        Spec(
            "finished_replaces_live",
            ("B-L1", "B-F1"),
            "en",
            "steady",
            3,
            (
                (0, message("finish1", "live", "zh", [clause("早上", "Morning")])),
                (
                    1.1,
                    message(
                        "finish1",
                        "finished",
                        "zh",
                        [clause("早上好。", "Good morning.")],
                    ),
                ),
            ),
        ),
        Spec(
            "late_translation",
            ("B-T1",),
            "en",
            "everyday-instant",
            3,
            (
                (0, message("late1", "live", "zh", [clause("谢谢。")])),
                (0.7, message("late1", "live", "zh", [clause("谢谢。", "Thank you.")])),
            ),
        ),
        Spec(
            "two_speakers",
            ("B-S1",),
            "en",
            "steady",
            3,
            (
                (
                    0,
                    message(
                        "sp1",
                        "finished",
                        "zh",
                        [clause("你好。", "Hello.")],
                        source="speaker-a",
                    ),
                ),
                (
                    0.4,
                    message(
                        "sp2",
                        "finished",
                        "en",
                        [clause("Hi there.", "你好。", target="zh")],
                        source="speaker-b",
                    ),
                ),
            ),
        ),
        Spec(
            "language_switch",
            ("B-G1",),
            "en",
            "steady",
            3,
            (
                (0, message("lang1", "finished", "zh", [clause("再见。", "Goodbye.")])),
                (
                    0.5,
                    message(
                        "lang2",
                        "finished",
                        "en",
                        [clause("See you.", "回头见。", target="zh")],
                    ),
                ),
            ),
        ),
        *_stress_specs(),
    )


def _stress_specs() -> tuple[Spec, ...]:
    """Streams that press the display: joins of captions already shown,
    clauses that split and merge, finishing beside new arrivals, and two
    speakers interleaved with late translations."""
    you = "speaker-b"
    park = clause("我们明天去公园。", "We are going to the park tomorrow.")
    flowers = clause("公园里有很多花。", "There are many flowers in the park.")
    home = "下午我们回家，"
    film = "晚上看电影。"
    walk = ("今天天气很好，", "The weather is nice today,")
    where = ("你想去哪里？", "Where do you want to go?")
    plan = "我觉得这个办法很好。"
    return (
        Spec(
            "join_two_visible_captions",
            ("B-F1", "B-S1"),
            "en",
            "steady",
            3,
            (
                (0, message("j1", "live", "zh", [clause("我们明天", "We tomorrow")])),
                (0.5, message("j1", "finished", "zh", [park])),
                (0.4, message("j2", "finished", "zh", [flowers])),
                (
                    1.0,
                    message(
                        "j12", "finished", "zh", [park, flowers], replaces=("j1", "j2")
                    ),
                ),
                (
                    0.8,
                    message(
                        "j3",
                        "finished",
                        "zh",
                        [clause(home, "In the afternoon we go home,")],
                    ),
                ),
                (
                    0.3,
                    message(
                        "y1",
                        "finished",
                        "en",
                        [clause("That sounds lovely.", "听起来很好。", target="zh")],
                        source=you,
                    ),
                ),
                (
                    0.3,
                    message(
                        "j4",
                        "finished",
                        "zh",
                        [clause(film, "In the evening we watch a film.")],
                    ),
                ),
                (
                    1.0,
                    message(
                        "j34",
                        "finished",
                        "zh",
                        [
                            clause(
                                home + film,
                                "In the afternoon we go home and watch a film.",
                            )
                        ],
                        replaces=("j3", "j4"),
                    ),
                ),
            ),
        ),
        Spec(
            "clause_resegmentation",
            ("B-L1", "B-F1"),
            "en",
            "steady",
            3,
            (
                (0, message("r1", "live", "zh", [clause("今天天气很好", walk[1])])),
                (
                    0.4,
                    message(
                        "r1",
                        "live",
                        "zh",
                        [clause(*walk), clause("我们出去走走", "let's go for a walk")],
                    ),
                ),
                (
                    0.5,
                    message(
                        "r1",
                        "finished",
                        "zh",
                        [
                            clause(
                                walk[0] + "我们出去走走吧。",
                                "The weather is nice today, let's go out for a walk.",
                            )
                        ],
                    ),
                ),
                (0.6, message("r2", "live", "zh", [clause("你想去哪里", where[1])])),
                (
                    0.4,
                    message(
                        "r2",
                        "live",
                        "zh",
                        [clause(*where), clause("我想去", "I want to")],
                    ),
                ),
                (
                    0.5,
                    message(
                        "r2",
                        "finished",
                        "zh",
                        [
                            clause(*where),
                            clause("我想去河边。", "I want to go to the river."),
                        ],
                    ),
                ),
            ),
        ),
        Spec(
            "provisional_to_finished_burst",
            ("B-L1", "B-F1"),
            "en",
            "steady",
            3,
            (
                (0, message("p1", "live", "zh", [clause("一", "One")])),
                (0.2, message("p1", "live", "zh", [clause("一二三", "One two three")])),
                (0.1, message("p2", "live", "zh", [clause("四", "Four")])),
                (
                    0.1,
                    message(
                        "p1", "finished", "zh", [clause("一二三。", "One two three.")]
                    ),
                ),
                (0.1, message("p2", "live", "zh", [clause("四五", "Four five")])),
                (0.1, message("p3", "live", "zh", [clause("六", "Six")])),
                (
                    0.05,
                    message("p2", "finished", "zh", [clause("四五。", "Four five.")]),
                ),
                (
                    0.1,
                    message(
                        "p3", "finished", "zh", [clause("六七八。", "Six seven eight.")]
                    ),
                ),
                (0.1, message("p4", "live", "zh", [clause("九", "Nine")])),
                (0.1, message("p4", "finished", "zh", [clause("九十。", "Nine ten.")])),
            ),
        ),
        Spec(
            "two_speaker_interleave_late_translation",
            ("B-S1", "B-T1"),
            "en",
            "steady",
            3,
            (
                (0, message("a1", "live", "zh", [clause("我觉得")])),
                (0.15, message("b1", "live", "en", [clause("Yes I")], source=you)),
                (
                    0.15,
                    message("a1", "live", "zh", [clause("我觉得这个", "I think this")]),
                ),
                (
                    0.15,
                    message("b1", "live", "en", [clause("Yes I agree")], source=you),
                ),
                (0.15, message("a1", "live", "zh", [clause("我觉", "I think")])),
                (
                    0.15,
                    message(
                        "a1",
                        "live",
                        "zh",
                        [clause("我觉得这个办法很好", "I think this method is good")],
                    ),
                ),
                (
                    0.15,
                    message(
                        "b1", "finished", "en", [clause("Yes I agree.")], source=you
                    ),
                ),
                (0.2, message("a1", "finished", "zh", [clause(plan)])),
                (
                    0.3,
                    message(
                        "b1",
                        "finished",
                        "en",
                        [clause("Yes I agree.", "是的，我同意。", target="zh")],
                        source=you,
                    ),
                ),
                (0.2, message("a2", "live", "zh", [clause("那我们", "Then we")])),
                (
                    0.4,
                    message(
                        "a1",
                        "finished",
                        "zh",
                        [clause(plan, "I think this method is very good.")],
                    ),
                ),
                (
                    0.2,
                    message(
                        "a2",
                        "finished",
                        "zh",
                        [clause("那我们开始吧。", "Then let's begin.")],
                    ),
                ),
            ),
        ),
    )


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


def _words(
    model: CaptionModel, clause_number: int, readings: dict[str, str]
) -> list[dict[str, Any]]:
    clause = model.clauses[clause_number]
    found = []
    for start, end, after in clause.original_units:
        text = clause.original[start:end]
        found.append(
            {
                "span": [start, end],
                "after": after,
                "text": text,
                "reading": "".join(readings.get(char, "") for char in text) or None,
            }
        )
    return found


def _agreed(classes: Iterable[WordClass | None]) -> WordClass | None:
    values = set(classes)
    return next(iter(values)) if len(values) == 1 else None


def _recorded_link(value: Link, sent: tuple[WordLink, ...]) -> dict[str, Any]:
    """Keep v1 fixture classes from raw input after the display stopped using them."""
    originals = [(word.start, word.end) for word in value.original]
    translations = [(word.start, word.end) for word in value.translation]
    matching = [
        link
        for link in sent
        if link.original in originals and link.translation in translations
    ]
    return {
        "number": value.number,
        "key": value.key,
        "confidence": value.confidence,
        "original": [list(span) for span in originals],
        "translation": [list(span) for span in translations],
        "original_classes": [
            _agreed(link.original_pos for link in matching if link.original == span)
            for span in originals
        ],
        "translation_classes": [
            _agreed(
                link.translation_pos for link in matching if link.translation == span
            )
            for span in translations
        ],
    }


def _state(
    history: CaptionHistory,
    target: Language | None,
    max_lines: int,
    readings: dict[str, str],
) -> dict[str, Any]:
    models = [caption_model(caption, target) for caption in history.captions][
        -max_lines:
    ]
    lines = []
    for model in models:
        clauses = []
        for number, item in enumerate(model.clauses):
            links = [link for link in model.links if link.original[0].clause == number]
            sent = item.source.links.get(target, ()) if target is not None else ()
            clauses.append(
                {
                    "original": item.original,
                    "translation": item.translation,
                    "translation_language": item.language,
                    "settled": item.settled,
                    "tokens": _words(model, number, readings),
                    "links": [_recorded_link(value, sent) for value in links],
                }
            )
        lines.append(
            {
                "key": model.key,
                "caption_id": model.caption_id,
                "source_id": model.source,
                "language": model.language,
                "final": not model.live,
                "clauses": clauses,
            }
        )
    return {"lines": lines}


def record(spec: Spec) -> dict[str, Any]:
    clock = Clock()
    history = CaptionHistory(clock=clock)
    checkpoints = []
    elapsed = 0.0
    events = []
    target = Language(spec.target) if spec.target else None
    for delay, raw in spec.events:
        elapsed += delay
        clock.now = START + timedelta(seconds=elapsed)
        decoded = protocol.decode(json.dumps(raw))
        if not isinstance(decoded, protocol.CaptionUpdate):
            raise TypeError(f"{spec.name}: not a caption_update")
        history.apply(listening.caption_update(decoded))
        events.append({"at_seconds": elapsed, "message": raw})
        checkpoints.append(
            {
                "at_seconds": elapsed,
                "state": _state(history, target, spec.max_lines, spec.readings or {}),
            }
        )
    return {
        "schema_version": 1,
        "name": spec.name,
        "covers": list(spec.covers),
        "view": {"mode": spec.mode, "target": spec.target, "max_lines": spec.max_lines},
        "events": events,
        "checkpoints": checkpoints,
    }


def main(argv: list[str] | None = None) -> None:
    """Every rebuild fixture: the caption model's here, and the learning
    corpus with the store's ladder (`learning.py`, `ladder.py`)."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check", action="store_true", help="fail instead of rewriting stale fixtures"
    )
    args = parser.parse_args(argv)
    FIXTURES.mkdir(parents=True, exist_ok=True)
    stale = []
    for spec in specs():
        path = FIXTURES / f"{spec.name}.json"
        text = json.dumps(record(spec), ensure_ascii=False, indent=2) + "\n"
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                stale.append(path.name)
        else:
            path.write_text(text, encoding="utf-8")
    if args.check:
        stale += [f"learning/{name}" for name in learning.check()]
    else:
        learning.record()
    if stale:
        raise SystemExit("stale rebuild fixtures: " + ", ".join(stale))


if __name__ == "__main__":
    main()
