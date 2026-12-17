"""Measure Arabic dialect lookup coverage on spoken test lines.

Measures spoken Arabic coverage measurement directly against
a built `wiktar` SQLite pack through Polyglotic's installed lookup path
(`BasicDictionary` + `SpacedSplit("ar", simplemma=False)`).

    uv run python -m tools.dictionaries.arabic_dialects \\
        --pack build/dictionaries/packs/wiktar.sqlite \\
        --lines path/to/casablanca_ar_asr.jsonl \\
        [--before path/to/wiktar-before.sqlite] [--check] [--json out.json]

The spoken test lines (UBC-NLP/Casablanca, CC BY-NC-ND 4.0) stay outside the
repository and are passed in via `--lines` for offline measurement only.
"""

from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from polyglotic_desktop.adapters.spaced_split import SpacedSplit
from polyglotic_desktop.adapters.sqlite_dictionary import SqliteDictionary
from polyglotic_desktop.core.lexicon import arabic as ar_core
from polyglotic_desktop.core.lexicon.basic import BasicDictionary

VARIETIES = ("egy", "lev", "glf", "mag")
"""Spoken Arabic varieties."""

TARGETS_1011: Mapping[str, float] = {
    "egy": 94.22,
    "lev": 92.47,
    "glf": 89.84,
    "mag": 85.15,
}
"""Spoken token-coverage targets (%, origin/main lookup + all 7
Kaikki Wiktionary Arabic dialect sections)."""

TARGETS_1011_POST_989: Mapping[str, float] = {
    "egy": 94.64,
    "lev": 93.24,
    "glf": 91.02,
    "mag": 87.07,
}
"""Spoken token-coverage targets with the Arabic lookup
(PR #1270) + all 7 Kaikki Wiktionary Arabic dialect sections."""

TOLERANCE_PP = 0.5
"""Maximum allowed shortfall below the spoken targets (percentage points)."""

SAMPLE_WORDS = ("مش", "عشان", "دا", "بدي", "هلا")
"""Everyday dialect words checked for lookup and dialect tagging."""


@dataclass(frozen=True)
class VarietyCoverage:
    variety: str
    lines: int
    tokens: int
    hits: int
    pct: float
    top_misses: tuple[tuple[str, int], ...]


def is_arabic_word(token: str) -> bool:
    letters = [c for c in token if c.isalpha()]
    return bool(letters) and all("ARABIC" in unicodedata.name(c, "") for c in letters)


def load_spoken_lines(path: Path) -> dict[str, list[str]]:
    """Read JSONL lines with `dialect` and `reference` fields, grouped by variety."""
    grouped: dict[str, list[str]] = defaultdict(list)
    with path.open(encoding="utf-8") as f:
        for raw in f:
            if not raw.strip():
                continue
            obj = json.loads(raw)
            dialect = str(obj.get("dialect") or "")
            text = str(obj.get("reference") or obj.get("text") or "")
            if dialect and text:
                grouped[dialect].append(text)
    return dict(grouped)


def measure_variety(
    dictionary: BasicDictionary,
    split: SpacedSplit,
    variety: str,
    lines: Iterable[str],
) -> VarietyCoverage:
    line_count = 0
    tokens = 0
    hits = 0
    misses: Counter[str] = Counter()
    for line in lines:
        line_count += 1
        for span in split.words(line):
            word = line[span.start : span.end]
            if not is_arabic_word(word):
                continue
            tokens += 1
            if dictionary.lookup(word):
                hits += 1
            else:
                misses[ar_core.plain(unicodedata.normalize("NFC", word))] += 1
    pct = round(100.0 * hits / max(1, tokens), 2)
    return VarietyCoverage(
        variety=variety,
        lines=line_count,
        tokens=tokens,
        hits=hits,
        pct=pct,
        top_misses=tuple(misses.most_common(12)),
    )


def measure_pack(
    pack_path: Path, grouped: Mapping[str, Sequence[str]]
) -> tuple[dict[str, VarietyCoverage], dict[str, list[str]]]:
    """Measure per-variety coverage and check `SAMPLE_WORDS` on `pack_path`."""
    file = SqliteDictionary(pack_path)
    try:
        split = SpacedSplit("ar", simplemma=False)
        dictionary = BasicDictionary(file, split, "ar")
        results = {
            v: measure_variety(dictionary, split, v, grouped[v])
            for v in VARIETIES
            if v in grouped
        }
        samples: dict[str, list[str]] = {}
        for word in SAMPLE_WORDS:
            entries = dictionary.lookup(word)
            dialects = [
                sense.dialect
                for entry in entries
                for sense in entry.senses
                if sense.dialect
            ]
            samples[word] = list(dict.fromkeys(dialects)) if entries else []
        return results, samples
    finally:
        file.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pack", type=Path, required=True, help="built wiktar.sqlite")
    parser.add_argument(
        "--lines",
        type=Path,
        required=True,
        help="spoken Arabic JSONL (dialect + reference fields, e.g. 1011 Casablanca)",
    )
    parser.add_argument(
        "--before",
        type=Path,
        default=None,
        help="optional baseline wiktar.sqlite for before/after comparison",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit non-zero if any variety falls >0.5 pp below 1011's target",
    )
    parser.add_argument(
        "--post-989",
        action="store_true",
        help="compare against 1011's post-989 targets instead of origin/main's",
    )
    parser.add_argument("--json", type=Path, default=None, help="write JSON report")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    targets = TARGETS_1011_POST_989 if args.post_989 else TARGETS_1011
    grouped = load_spoken_lines(args.lines)
    after, samples = measure_pack(args.pack, grouped)
    before: dict[str, VarietyCoverage] | None = None
    if args.before is not None:
        before, _ = measure_pack(args.before, grouped)

    print(f"Pack: {args.pack} ({args.pack.stat().st_size:,} bytes)")
    if args.before is not None:
        b_size = args.before.stat().st_size
        a_size = args.pack.stat().st_size
        growth = 100.0 * (a_size - b_size) / max(1, b_size)
        print(f"Before: {args.before} ({b_size:,} bytes) | growth: {growth:+.2f}%")

    print(
        f"\n{'Variety':8s} {'Toks':>5s} {'Before':>8s} {'After':>8s} {'Target':>8s} {'Diff':>7s}"
    )
    failures: list[str] = []
    for v in VARIETIES:
        if v not in after:
            continue
        cur = after[v]
        prev_str = f"{before[v].pct:7.2f}%" if before and v in before else "       -"
        target = targets[v]
        diff = cur.pct - target
        print(
            f"{v:8s} {cur.tokens:5d} {prev_str} {cur.pct:7.2f}% "
            f"{target:7.2f}% {diff:+6.2f}"
        )
        if args.check and diff < -TOLERANCE_PP:
            failures.append(
                f"{v}: {cur.pct:.2f}% is more than {TOLERANCE_PP:.1f} pp below "
                f"1011 target {target:.2f}%"
            )

    print("\nSample dialect words:")
    for word, dialects in samples.items():
        print(f"  {word}: dialects={dialects}")
        if args.check and not dialects:
            failures.append(f"{word}: not found with a dialect label")

    if args.json is not None:
        payload: dict[str, object] = {
            "pack": str(args.pack),
            "pack_bytes": args.pack.stat().st_size,
            "after": {k: asdict(v) for k, v in after.items()},
            "samples": samples,
            "targets_1011": dict(targets),
        }
        if args.before is not None and before is not None:
            payload["before_pack"] = str(args.before)
            payload["before_bytes"] = args.before.stat().st_size
            payload["before"] = {k: asdict(v) for k, v in before.items()}
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    if failures:
        print("\nFAILED:")
        for msg in failures:
            print(f"  - {msg}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
