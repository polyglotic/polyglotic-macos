"""Words at 1,000, 10,000 and 30,000 words met, timed and profiled
(polyglotic-hq 1044, 933 learning-3; M1 criterion 1.6: the first show at
30,000 words met within 50 ms, a first search within 30).

    python -m tools.words_timing run --out RUN.json [--sizes 1000 10000 30000]
    python -m tools.words_timing profile --size 30000 --out PROFILE.txt
    python -m tools.words_timing summary RUN.json ... [--out SUMMARY.md]

`run` times, for a made-up learner of each size (the UI lab's
`met_learner_tools`, read ahead as at the start), what the UI lab's
`words_met` state times - the first show (the median of five fresh pages)
and a first search - the same way, so its numbers stand beside job 12's on
gpubox (83.9 and 60.7 ms at 30,000, 2026-11-26); and what that state
doesn't: the first show after a finished caption was counted (a learner
listening, then opening Words), one counted caption, and a status set, a
word saved and removed and a level change, each with the next read of what
Words lists. It uses only what main has too, so the same file times main
(copied into its checkout) and a branch alike: before and after on one
machine. `profile` writes cProfile's view of the first show, the first show
after a caption and a first search. `summary` takes several runs' medians.

Offscreen (QT_QPA_PLATFORM=offscreen); the garbage collector held off while
timing, as the UI lab does. Made-up data only."""

from __future__ import annotations

import argparse
import cProfile
import gc
import io
import json
import os
import platform
import pstats
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

SIZES = (1_000, 10_000, 30_000)
"""Words met: the plan's three sizes (933 learning-3)."""
FRESH = 5
"""Fresh pages per first show: the UI lab's `FRESH_TIMES`."""
CAPTIONS = 40
"""Counted captions timed per size, for their median."""
CAPTION_WORDS = 8
"""Words in a made-up caption: the UI lab's 100 a minute, one every 5 s."""


def _setup() -> object:
    """The lab command's start (`tools.ui_lab`): its fonts and heading face,
    the interface's languages English's. The command's only: it sets them
    for the process."""
    from polyglotic_desktop.ui_next import languages
    from tools.ui_lab import lab

    lab.as_the_app_starts()
    own = languages.own_targets(["en"])
    languages.own_languages = lambda: own
    return lab.application()


class Learner:
    """A made-up learner of `met` words, read ahead as at the start, and
    what times its Words (the budget tests use it too: `tests/ui_next/
    test_words_budgets.py`). `app`: the running QApplication."""

    def __init__(self, met: int, app: object) -> None:
        from tools.ui_lab import heard
        from tools.ui_lab.lab import Lab, Result

        self.met = met
        self.zh = heard.met_dictionary(met)
        self.tools = heard.met_learner_tools(met, self.zh)
        self.lab = Lab(app, Path("build/words-timing"))  # type: ignore[arg-type]
        self.lab.result = Result(f"words_met_{met}", False)
        self.tools.prepare()
        deadline = time.monotonic() + 60
        while not self.tools.texts_read_ahead and time.monotonic() < deadline:
            self.lab.pump()
            time.sleep(0.005)
        assert self.tools.texts_read_ahead, "the read ahead never came back"
        self.shown: list[tuple[object, object]] = []
        self._caption = 0

    def fresh(self) -> Callable[[], object]:
        """A new Words page in a new window, the last one closed - the UI
        lab's `words_met` `fresh`: what its first show is timed on."""
        from polyglotic_desktop.ui_next.words_page import WordsPage
        from tools.ui_lab.pages import window_with

        if self.shown:
            last, window = self.shown[-1]
            self.tools.changed.disconnect(last.learning_changed)  # type: ignore[attr-defined]
            window.close()  # type: ignore[attr-defined]
        page = WordsPage(self.tools, None)
        self.tools.changed.connect(page.learning_changed)
        window = window_with(self.lab, "words", page)
        self.shown.append((page, window))
        return partial(window.go_to, "words")

    def caption(self) -> None:
        """One finished caption from the PC: `CAPTION_WORDS` words met,
        counted, and its listening time - as a caption finishing does."""
        from polyglotic_desktop.core.shared import EntryId, WordInLine

        vocabulary = self.tools.vocabulary
        words = []
        for n in range(CAPTION_WORDS):
            rank = 1 + (self._caption * 131 + n * 977) % max(1, int(self.met * 0.8))
            found = self.zh.facts(EntryId(f"lab:{rank}"), "hsk-2025")
            if found is not None:
                words.append(WordInLine(0, 3, found))
        self._caption += 1
        vocabulary.caption_finished(f"timing.{self._caption}", words, False)
        vocabulary.listened("video")

    def timed(self, do: Callable[[], object]) -> float:
        """`do` and everything it queues, in ms, as `Lab.time` has it."""
        collecting = gc.isenabled()
        gc.disable()
        try:
            start = time.perf_counter()
            do()
            self.lab.pump()
            return (time.perf_counter() - start) * 1000
        finally:
            if collecting:
                gc.enable()

    def first_shows(self, after_a_caption: bool) -> list[float]:
        runs = []
        for _ in range(FRESH):
            show = self.fresh()
            if after_a_caption:
                self.caption()
                self.lab.pump()
            runs.append(self.timed(show))
        return runs

    def tab_open(self, tab: int, *, warm: bool) -> float:
        """Median open over ``FRESH`` pages, cold or returning to a kept tree."""
        runs = []
        for _ in range(FRESH):
            self.timed(self.fresh())
            page = self.shown[-1][0]
            if warm:
                self.timed(partial(page.tabs.setCurrentIndex, tab))  # type: ignore[attr-defined]
                other = (tab + 1) % page.tabs.count()  # type: ignore[attr-defined]
                self.timed(partial(page.tabs.setCurrentIndex, other))  # type: ignore[attr-defined]
            runs.append(
                self.timed(partial(page.tabs.setCurrentIndex, tab))  # type: ignore[attr-defined]
            )
        return statistics.median(runs)

    def search(self, term: str) -> float:
        from polyglotic_desktop.ui_next.views.words import WordShow

        page = self.shown[-1][0]
        page.tabs.setCurrentIndex(1)  # type: ignore[attr-defined]
        self.lab.pump()
        page.show_filter.choose(WordShow.ALL)  # type: ignore[attr-defined]
        self.lab.pump()

        def run() -> None:
            page.search.setText(term)  # type: ignore[attr-defined]
            page._searching.stop()  # type: ignore[attr-defined]
            page._refresh_words()  # type: ignore[attr-defined]  # what the search's pause runs

        ms = self.timed(run)
        page.search.setText("")  # type: ignore[attr-defined]
        page._searching.stop()  # type: ignore[attr-defined]
        page._refresh_words()  # type: ignore[attr-defined]
        return ms

    def change_then_read(self, change: Callable[[], object]) -> float:
        """A learning change and the next read of what Words lists: its
        words met, its list and the words you keep hearing - the page
        hidden, as while listening."""
        vocabulary = self.tools.vocabulary

        def run() -> None:
            change()
            vocabulary.met_words()
            vocabulary.met_entries()
            vocabulary.keep_hearing(51)

        return self.timed(run)

    def close(self) -> None:
        for _, window in self.shown:
            window.close()  # type: ignore[attr-defined]
        self.lab.pump()


def _changes(learner: Learner) -> dict[str, Callable[[], object]]:
    """A status set and cleared, a save and its removal, a level change."""
    from polyglotic_desktop.core.learning.lookups import LookupContext
    from polyglotic_desktop.core.shared import EntryId, Level, WordStatus

    vocabulary = learner.tools.vocabulary
    word = EntryId(f"lab:{max(1, learner.met // 3)}")
    entry = learner.zh.entry(word)
    assert entry is not None
    statuses = [WordStatus.LEARNING, WordStatus.NEW]
    levels = [4, 5]

    def status() -> None:
        vocabulary.set_status(word, statuses[0])
        statuses.reverse()

    def save() -> None:
        if vocabulary.saved_word(word) is None:
            vocabulary.save(
                word, entry.headword, entry.traditional, entry.reading,
                entry.meanings[0], LookupContext(entry.headword),
            )  # fmt: skip
        else:
            vocabulary.unsave(word)

    def level() -> None:
        vocabulary.set_level(Level("hsk-2025", levels[0]))
        levels.reverse()

    return {"status_set": status, "save_or_remove": save, "level_change": level}


def measure(met: int, app: object) -> dict[str, float]:
    """One size's timings, in ms (medians where several are taken)."""
    learner = Learner(met, app)
    try:
        found: dict[str, float] = {}
        found["first_show"] = statistics.median(learner.first_shows(False))
        for tab, name in enumerate(("sentences", "words", "progress")):
            if tab:
                found[f"{name}_cold"] = learner.tab_open(tab, warm=False)
            found[f"{name}_warm"] = learner.tab_open(tab, warm=True)
        found["first_search"] = learner.search("sky")
        found["search"] = statistics.median(
            learner.search(term) for term in ("tian", "sky", "tian", "sky")
        )
        found["first_show_after_a_caption"] = statistics.median(
            learner.first_shows(True)
        )
        learner.shown[-1][1].go_to("home")  # type: ignore[attr-defined]
        learner.lab.pump()
        found["caption_counted"] = statistics.median(
            learner.timed(learner.caption) for _ in range(CAPTIONS)
        )
        found["caption_then_read"] = statistics.median(
            learner.change_then_read(learner.caption) for _ in range(9)
        )
        for name, change in _changes(learner).items():
            found[f"{name}_then_read"] = statistics.median(
                learner.change_then_read(change) for _ in range(6)
            )
        return {name: round(ms, 3) for name, ms in found.items()}
    finally:
        learner.close()


def profile(met: int, app: object, out: Path) -> None:
    """cProfile's view of the first show, the first show after a caption
    and a first search, at `met` words met."""
    learner = Learner(met, app)
    report = io.StringIO()
    try:
        for name in ("first show", "first show after a caption", "first search"):
            if name == "first search":
                do: Callable[[], object] = partial(learner.search, "sky")
            else:
                do = learner.fresh()
                if name == "first show after a caption":
                    learner.caption()  # counted with the page hidden
                    learner.lab.pump()
            profiler = cProfile.Profile()
            start = time.perf_counter()
            profiler.enable()
            do()
            learner.lab.pump()
            profiler.disable()
            took = (time.perf_counter() - start) * 1000
            report.write(
                f"\n## {name} at {met:,} words met: {took:.1f} ms (profiled)\n"
            )
            stats = pstats.Stats(profiler, stream=report)
            stats.sort_stats("cumulative").print_stats(45)
            stats.sort_stats("tottime").print_stats(25)
        report.write(_steps(learner))
        out.write_text(report.getvalue(), encoding="utf-8")
    finally:
        learner.close()


STEPS = (
    ("polyglotic_desktop.ui_next.words_page", "WordsPage", "_run_refresh"),
    ("polyglotic_desktop.ui_next.heard_card", "HeardCard", "refresh"),
    ("polyglotic_desktop.ui_next.word_bands", "WordBands", "set_words"),
    ("polyglotic_desktop.ui_next.words_page", "WordsPage", "_refresh_words"),
    ("polyglotic_desktop.ui_next.words_page", "WordsPage", "_refresh_progress"),
    ("polyglotic_desktop.ui_next.saved_sentences", "SavedSentences", "refresh"),
    ("polyglotic_desktop.core.learning.vocabulary", "Vocabulary", "met_words"),
    ("polyglotic_desktop.core.learning.vocabulary", "Vocabulary", "new_words"),
    ("polyglotic_desktop.core.learning.vocabulary", "Vocabulary", "met_entries"),
    ("polyglotic_desktop.core.learning.vocabulary", "Vocabulary", "keep_hearing"),
)
"""What a first show's steps are timed by, unprofiled (`_steps`); nested
ones are inside the ones above them."""


def _steps(learner: Learner) -> str:
    """The first show after a caption, step by step on the wall clock: the
    median of `FRESH` shows for each of `STEPS`, and the whole show."""
    import importlib

    took: dict[str, list[float]] = {}
    real: list[tuple[type, str, object]] = []
    for module, owner, name in STEPS:
        kind = getattr(importlib.import_module(module), owner)
        method = getattr(kind, name)
        real.append((kind, name, method))

        def timed(
            *args: object, _m: object = method, _k: str = f"{owner}.{name}"
        ) -> object:
            start = time.perf_counter()
            try:
                return _m(*args)  # type: ignore[operator]
            finally:
                took.setdefault(_k, []).append((time.perf_counter() - start) * 1000)

        setattr(kind, name, timed)
    try:
        shows = learner.first_shows(True)
    finally:
        for kind, name, method in real:
            setattr(kind, name, method)
    lines = [
        f"\n## steps of the first show after a caption, unprofiled (median of {FRESH})\n"
    ]
    lines.append(f"whole show: {statistics.median(shows):.2f} ms")
    for key, runs in took.items():
        per_show = sum(runs) / FRESH
        lines.append(f"{key}: {per_show:.2f} ms a show ({len(runs)} calls)")
    return "\n".join(lines) + "\n"


def _commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False
        ).stdout.strip()
    except OSError:
        return ""


def summary(runs: list[Path]) -> str:
    """Each side's (its commit's) medians over its runs, size by size."""
    by_side: dict[str, list[dict[str, object]]] = {}
    for path in runs:
        run = json.loads(path.read_text(encoding="utf-8"))
        by_side.setdefault(str(run["side"]), []).append(run)
    lines = []
    for side, found in by_side.items():
        commit = str(found[0]["commit"])[:9]
        lines.append(f"\n### {side} ({commit}), median of {len(found)} runs, ms\n")
        sizes = found[0]["sizes"]
        assert isinstance(sizes, dict)
        names = list(next(iter(sizes.values())))
        lines.append("| case | " + " | ".join(f"{int(s):,}" for s in sizes) + " |")
        lines.append("|---" * (len(sizes) + 1) + "|")
        for name in names:
            cells = []
            for size in sizes:
                values = [run["sizes"][size][name] for run in found]  # type: ignore[index]
                cells.append(f"{statistics.median(values):.2f}")
            lines.append(f"| {name} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.words_timing")
    parser.add_argument("command", choices=("run", "profile", "summary"))
    parser.add_argument("runs", nargs="*", type=Path, help="summary: the run files")
    parser.add_argument("--sizes", nargs="+", type=int, default=list(SIZES))
    parser.add_argument("--size", type=int, default=30_000, help="profile: words met")
    parser.add_argument("--side", default="", help="run: base or head, for summary")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "summary":
        args.out.write_text(summary(args.runs), encoding="utf-8")
        return 0
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = _setup()
    if args.command == "profile":
        profile(args.size, app, args.out)
        return 0
    found = {
        "side": args.side,
        "commit": _commit(),
        "machine": platform.node(),
        "python": sys.version.split()[0],
        "sizes": {str(size): measure(size, app) for size in args.sizes},
    }
    args.out.write_text(json.dumps(found, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
