"""Deterministic made-up inputs shared by both sides of the proof judge.

The family deliberately describes behaviours rather than snapshots from a
real learner.  A seed completely identifies an input, which lets the judge
send precisely the same JSON value through two revisions without keeping
personal data or tailoring production code to fixtures.

Run the acceptance self-check with::

    python -m tools.proof.generators --count 1000
"""

import argparse
import hashlib
import json
import random
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

Json = dict[str, Any]
Generator = Callable[[random.Random, int], Json]
KINDS = ("caption_stream", "settings", "learning_events")


def _caption_stream(rng: random.Random, number: int) -> Json:
    language, target = rng.choice((("en", "es"), ("es", "en"), ("ja", "en")))
    total = rng.randint(1, 8)
    events = []
    for sequence in range(total):
        finished = sequence == total - 1 or rng.random() < 0.35
        events.append(
            {
                "type": "caption_update",
                "caption_id": f"made-up-{number}-{sequence // 3}",
                "source_id": "made-up-source",
                "kind": "finished" if finished else "live",
                "language": language,
                "languages_heard": [language],
                "clauses": [
                    {
                        "original": f"example {number} part {sequence}",
                        "translations": {
                            target: f"{target} example {number} part {sequence}"
                        },
                    }
                ],
                "replaces": [],
                "processing_ms": rng.randint(1, 500),
            }
        )
    return {"schema_version": 1, "events": events}


def _settings(rng: random.Random, number: int) -> Json:
    return {
        "spoken_language": rng.choice(("en", "es", "ja")),
        "translation_language": rng.choice(("en", "es", "zh")),
        "caption_layout": rng.choice(("steady", "instant", "scrolling")),
        "caption_lines": rng.randint(1, 4),
        "caption_scale": rng.randrange(80, 181, 10) / 100,
    }


def _learning_events(rng: random.Random, number: int) -> Json:
    actions = ("looked_up", "saved", "unsaved", "status")
    statuses = ("new", "learning", "known", "ignored")
    events: list[Json] = []
    for item in range(rng.randint(0, 12)):
        kind = rng.choice(actions)
        event: Json = {
            "id": f"made-up-event-{number}-{item}",
            "entry_id": f"made-up-entry-{number}-{item}",
            "kind": kind,
            "at": (
                datetime(2026, 1, 1, tzinfo=UTC)
                + timedelta(seconds=item * rng.randint(1, 60))
            ).isoformat(),
        }
        if kind == "status":
            event["status"] = rng.choice(statuses)
        events.append(event)
    return {"schema_version": 1, "events": events}


GENERATORS: dict[str, Generator] = {
    "caption_stream": _caption_stream,
    "settings": _settings,
    "learning_events": _learning_events,
}


def generate(kind: str, seed: int) -> Json:
    """Generate one canonical input without modifying global random state."""
    try:
        generator = GENERATORS[kind]
    except KeyError as error:
        raise ValueError(f"unknown fixture kind: {kind}") from error
    return generator(random.Random(f"platform-f:{kind}:{seed}"), seed)


def inputs(count: int = 1000) -> Iterator[tuple[str, int, Json]]:
    """Round-robin all kinds so a prefix never silently skips a kind."""
    for seed in range(count):
        kind = KINDS[seed % len(KINDS)]
        yield kind, seed, generate(kind, seed)


def canonical(value: Json) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def fingerprint(value: Json) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def self_check(count: int = 1000) -> None:
    """Run real-shaped inputs through the proof harness's two sides."""
    from tools.proof.harness import compare_generated

    cases = list(inputs(count))
    compare_generated(cases, exercise, exercise)


def exercise(kind: str, value: Json) -> bytes:
    """Parse a generated value through the same app types that consume it."""
    if kind == "settings":
        from polyglotic_desktop.adapters.json_settings import JsonSettingsStore

        with TemporaryDirectory(prefix="platform-f-settings-") as temporary:
            path = Path(temporary) / "settings.json"
            path.write_bytes(canonical(value))
            store = JsonSettingsStore(path)
            try:
                return canonical(store.load())
            finally:
                store.close()
    if kind == "learning_events":
        from polyglotic_desktop.connection.protocol import LearningEvent

        events = [
            LearningEvent.model_validate(event).model_dump()
            for event in value["events"]
        ]
        return canonical({"schema_version": value["schema_version"], "events": events})
    from polyglotic_desktop.connection.protocol import CaptionUpdate

    events = [
        CaptionUpdate.model_validate(event).model_dump() for event in value["events"]
    ]
    return canonical({"schema_version": value["schema_version"], "events": events})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=1000)
    args = parser.parse_args(argv)
    if args.count < 1:
        parser.error("--count must be at least 1")
    self_check(args.count)
    print(f"{args.count} generated inputs were identical through both sides.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
