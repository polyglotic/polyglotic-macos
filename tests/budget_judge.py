"""Judge typical action times against the UI lab budgets in `perf.budgets`."""

from __future__ import annotations

import gc
import os
import statistics
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from tests import budget_debts
from tools.pytest_budgets_not_judged import budgets_not_judged
from tools.ui_lab import machines

from polyglotic_desktop.perf import budgets
from polyglotic_desktop.perf.budgets import Budget
from tools import busy_pc, start_record, timing_record

if TYPE_CHECKING:  # the summary (conftest) needs no Qt
    from PySide6.QtWidgets import QApplication


@dataclass(frozen=True)
class Sampled:
    """One try: the judged runs and the warm-up's, in milliseconds."""

    runs: tuple[float, ...]
    warm_up: tuple[float, ...] = ()
    busy: float | None = None
    """How busy the rest of the PC was during the runs, where the try read
    it (the start's: its starts' median); else it's read after the try."""

    @property
    def median(self) -> float:
        return statistics.median(self.runs)

    @property
    def longest(self) -> float:
        return max(self.runs)

    def describe(self) -> str:
        return f"median {self.median:.1f} ms, longest {self.longest:.1f} ms"


@dataclass(frozen=True)
class Judged:
    """A budget test's verdict: one try, or more if the first was over."""

    test: str
    budget: Budget
    tries: tuple[Sampled, ...]
    passed: bool
    busy: tuple[float | None, ...] = ()
    """The PC's load for each try from the second that was over."""
    busy_from: float = busy_pc.SATURATED
    """The share from which the PC counted as busy for this action."""
    as_main: str = ""
    """Over its budget, but not slower than main's record, which this says
    (decision 0136): not failed."""
    notice: str = ""
    """An over-budget median reported for review on the shared Linux runner."""
    debt: str = ""
    """Over its budget, within its listed debt's ceiling (`budget_debts`),
    which this says: not failed."""
    not_judged: bool = False
    """A release PR ran the measured action with budget enforcement off."""

    @property
    def on_a_busy_pc(self) -> bool:
        """Over, and every reading of the PC's load said busy: the load, as
        far as the judge can tell - not told apart from a slower action."""
        return (
            not self.passed
            and bool(self.busy)
            and all(busy_pc.saturated(b, self.busy_from) for b in self.busy)
        )

    def verdict(self) -> str:
        """The verdict, with the first try's numbers if there were more."""
        if self.not_judged:
            return "not judged"
        n = len(self.tries)
        if n == 1:
            return "ok"  # a first try over is always taken again
        first = f"try 1: {self.tries[0].describe()}"
        if self.busy:
            first += f"; {busy_pc.describe(self.busy[-1])}"
        if self.debt:
            return f"{KNOWN_DEBT}: {self.debt} ({first})"
        if self.as_main:
            return f"{OVER_AS_MAIN_IS}: {self.as_main} ({first})"
        if self.notice:
            return f"timing notice: {self.notice} ({first})"
        if self.passed:
            return f"ok on try {n} ({first})"
        if self.on_a_busy_pc:
            return f"{OVER_ON_A_BUSY_PC} in {_all(n)} ({first})"
        return f"over in {_all(n)} ({first})"


OVER_AS_MAIN_IS = "over its budget as main is"
"""The verdict's words for a pull request's test over its budget but not
slower than main's record here (decision 0136): not failed."""

KNOWN_DEBT = "known debt"
"""The verdict's words for a listed debt over its budget but within its
ceiling (`budget_debts`, ADR-015): not failed."""

OVER_ON_A_BUSY_PC = "over on a busy PC"
"""The verdict's words when every reading said busy (`Judged.on_a_busy_pc`)."""


def _all(tries: int) -> str:
    return "both tries" if tries == 2 else f"all {tries} tries"


JUDGED: list[Judged] = []
"""Every judgement of this run, in order, for the summary."""

NOTES: list[str] = []
"""What a budget test found beside its judgement, for the summary after
the judgements, pass or fail: the start's parts beside main's (`tools/
start_record.py`). Names and numbers only."""


FIRST_TIME_CACHES = (
    ("polyglotic_desktop.ui_next.render.large_glyphs", "_GLYPHS"),
    ("polyglotic_desktop.ui_next.render.reading_lines", "_DRAWN"),
    ("polyglotic_desktop.ui_next.render.caption_layout", "_RUNS"),
    ("polyglotic_desktop.ui_next.main_window", "_SIDEBAR_PIXMAPS"),
)
"""The drawing caches that outlive a test (module, name): a first time
starts with them empty, or it measures whatever the test before it drew."""


def _empty_first_time_caches() -> None:
    """Empties `FIRST_TIME_CACHES` in the modules already loaded; imports
    nothing, so a test without them stays without them."""
    for module_name, name in FIRST_TIME_CACHES:
        module = sys.modules.get(module_name)
        if module is not None:
            getattr(module, name).clear()


def timed(qapp: QApplication, action: Callable[[], object]) -> float:
    """Milliseconds for `action` and everything it queues."""
    start = time.perf_counter()
    action()
    qapp.processEvents()
    return (time.perf_counter() - start) * 1000


def sampled(
    qapp: QApplication, actions: Sequence[Callable[[], object]], warm: bool = True
) -> Sampled:
    """Each of `actions` timed, after one pass of them all if `warm` (timed
    for the record, not judged), with the garbage collector held off.
    `warm=False` for a first time, judged as one, from empty drawing
    caches (`FIRST_TIME_CACHES`)."""
    if not warm:
        _empty_first_time_caches()
    collecting = gc.isenabled()
    gc.disable()
    try:
        warm_up = tuple(timed(qapp, action) for action in actions) if warm else ()
        return Sampled(tuple(timed(qapp, action) for action in actions), warm_up)
    finally:
        if collecting:
            gc.enable()


def machine_for_budgets() -> machines.Machine | None:
    """The detected reference machine on self-hosted/local Windows
    (`tools/ui_lab/machines.toml`), or None on other platforms, GitHub-hosted
    runners, or an unknown machine."""
    if (
        sys.platform != "win32"
        or os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    ):
        return None
    return machines.current()


def effective_budget(budget: Budget) -> Budget:
    """`budget` scaled by the current machine's timing factor (and any per-part
    override), or unchanged when no machine entry applies."""
    machine = machine_for_budgets()
    return machine.budget_for(budget) if machine is not None else budget


def longest_allowed(budget: Budget) -> float:
    """What any one run may take: the slot budget, or the budget itself
    where that's longer (a theme change, a start), scaled to this machine."""
    return max(effective_budget(budget).ms, effective_budget(budgets.SLOT).ms)


GITHUB_MAC_TIMES = 2.0
"""The hosted Mac runner gets twice the median budget because of VM jitter. The slot
budget still applies to every run."""


def on_githubs_mac() -> bool:
    return (
        sys.platform == "darwin"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    )


def median_allowed(budget: Budget) -> float:
    """What the median may take: this machine's budget, or `GITHUB_MAC_TIMES`
    it on GitHub's Mac."""
    return effective_budget(budget).ms * (GITHUB_MAC_TIMES if on_githubs_mac() else 1.0)


def fits(budget: Budget, sample: Sampled) -> bool:
    return sample.median <= median_allowed(
        budget
    ) and sample.longest <= longest_allowed(budget)


def _load(sample: Sampled) -> float | None:
    """The PC's load for a try: read during its runs if it was, else now."""
    return sample.busy if sample.busy is not None else busy_pc.busy_share()


def _frame_budget_is_advisory(budget: Budget) -> bool:
    """The shared Linux PR runner has a slower frame median."""
    return (
        budget == budgets.FRAME
        and sys.platform == "linux"
        and os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_ENVIRONMENT") == "self-hosted"
        and os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
    )


def within(
    budget: Budget,
    take: Callable[[], Sampled],
    busy_from: float = busy_pc.SATURATED,
) -> None:
    """`take`'s samples within `budget`: the median within it and no run
    over `longest_allowed`. If over, they're taken once more, and again
    while the PC measures busy - `busy_from` and up; saturated unless the
    test says - up to `busy_pc.MOST_TRIES`; the test
    fails only if the last try is over too, and says what every try found
    and how busy the PC was: "over on a busy PC" if every reading said
    busy, else "over". On the shared Linux PR runner, a frame median miss
    within the slot limit is reported as a timing notice. In functional-only
    mode, `take` runs once and its samples are recorded without a budget check.
    """
    tries = [take()]
    test = os.environ.get("PYTEST_CURRENT_TEST", "").split(" (")[0]
    if budgets_not_judged():
        JUDGED.append(Judged(test, budget, tuple(tries), passed=True, not_judged=True))
        return
    busy: list[float | None] = []
    while not fits(budget, tries[-1]) and len(tries) < busy_pc.MOST_TRIES:
        if len(tries) >= 2:
            busy.append(_load(tries[-1]))
            if not busy_pc.saturated(busy[-1], busy_from):
                break
        tries.append(take())
    last = tries[-1]
    passed = fits(budget, last)
    if not passed and len(busy) < len(tries) - 1:
        busy.append(_load(last))  # the last try's: to say how busy
    debt = known_debt(test, budget, last, passed)
    as_main = "" if passed or debt else beside_main(test, budget, last)
    notice = ""
    if (
        not passed
        and not debt
        and _frame_budget_is_advisory(budget)
        and last.longest <= longest_allowed(budget)
    ):
        notice = "frame median over budget on the shared Linux pull request runner"
    judged = Judged(
        test,
        budget,
        tuple(tries),
        passed or bool(debt or as_main or notice),
        tuple(busy),
        busy_from,
        as_main,
        notice,
        debt,
    )
    JUDGED.append(judged)
    if debt or as_main or notice:
        title = (
            "Known debt"
            if debt
            else "Timing notice"
            if notice
            else "Over its budget as main is"
        )
        line = f"{test} {budget.name}: {last.describe()} - {judged.verdict()}"
        print(f"\n{title} - {line}", file=sys.stderr)
        if os.environ.get("GITHUB_ACTIONS"):
            print(f"::warning title={title}::{line}")
        return
    listed = budget_debts.debt_of(test, budget)
    assert passed, (
        (
            f"{OVER_ON_A_BUSY_PC.upper()} (every reading {busy_from:.0%} busy or more): "
            if judged.on_a_busy_pc
            else ""
        )
        + (
            f"worse than its known debt's ceiling of {listed.ceiling_ms:g} ms"
            f" (tests/budget_debts.py; {listed.measured}): "
            if listed
            else ""
        )
        + f"{budget.name} over its {median_allowed(budget):g} ms (any one run"
        f" {longest_allowed(budget):g} ms) in {_all(len(tries))}: "
        + "; ".join(f"try {n}: {t.describe()}" for n, t in enumerate(tries, 1))
        + f"; {busy_pc.describe(busy[-1])}"
    )


def known_debt(test: str, budget: Budget, last: Sampled, passed: bool) -> str:
    """For a test listed in `budget_debts`: over its budget but within its
    debt's ceiling (median at most `Debt.ceiling_ms`, no run over the slot
    budget, or over `Debt.ceiling_ms` when the budget itself is longer than
    the slot) - the words for the verdict - else "" (it passes or fails as
    any other). A listed test within its budget is noted in the summary:
    its entry goes once the reference PC agrees."""
    debt = budget_debts.debt_of(test, budget)
    if debt is None:
        return ""
    if passed:
        note = (
            f"known debt within its budget here - {test} {budget.name}:"
            f" {last.describe()}; remove its entry in tests/budget_debts.py"
            f" once it's within on the reference PC"
        )
        if note not in NOTES:
            NOTES.append(note)
        return ""
    run_limit = (
        max(longest_allowed(budget), debt.ceiling_ms)
        if budget.ms > budgets.SLOT.ms
        else longest_allowed(budget)
    )
    if last.median > debt.ceiling_ms or last.longest > run_limit:
        return ""
    return (
        f"over by {last.median - median_allowed(budget):.1f} ms (median"
        f" {last.median:.1f} of {median_allowed(budget):g}; ceiling"
        f" {debt.ceiling_ms:g}); paid at {debt.milestone} (tests/budget_debts.py)"
    )


BESIDE_MAIN_ON = ("win32", "linux")
"""CI keeps separate timing records for its Windows and Linux runners."""

RECORD_KIND = f"pytest-{sys.platform}"
"""Main's record of the budget tests on this system: Windows' and Linux's
are kept apart (the drag's step: 5.9 ms on Windows, 7.4-10 on Linux, the
same day)."""


NOT_BESIDE_MAIN = (budgets.START_FROM_SOURCE, budgets.START_PACKED)
"""Startup has its own budget because a relative threshold could hide a 200 ms
regression."""


def _main_budget_run() -> bool:
    # Manual Linux measurements on main must face the absolute budgets
    # instead of excusing misses against main itself.
    return start_record.on_main() or (
        sys.platform == "linux"
        and os.environ.get("RUNNER_ENVIRONMENT") == "self-hosted"
        and os.environ.get("GITHUB_REF") == "refs/heads/main"
        and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    )


def beside_main(test: str, budget: Budget, last: Sampled) -> str:
    """For a comparable test over budget on Windows or Linux:
    main's record of it, if the last try isn't `timing_record.SLOWER` - the
    words for the verdict - else "" (it fails)."""
    if (
        sys.platform not in BESIDE_MAIN_ON
        or _main_budget_run()
        or budget == budgets.FRAME
        or budget in NOT_BESIDE_MAIN
    ):
        return ""
    machine = machine_for_budgets()
    record_machine = machine.timing_record if machine is not None else None
    record = timing_record.load(RECORD_KIND, machine=record_machine)
    main = record.timings.get(test) if record else None
    if record is None or main is None:
        return ""
    if timing_record.Timing(last.median, last.longest).slower_than(main):
        return ""
    return (
        f"main's ({record.commit[:8]}) median {main.median_ms:.1f} ms,"
        f" longest {main.longest_ms:.1f}"
    )


def keep_mains_record() -> bool:
    """On CI's run of main, on Windows or Linux: every judgement's last try
    kept as main's record for this machine (decision 0136). False if not kept."""
    if sys.platform not in BESIDE_MAIN_ON or not _main_budget_run() or not JUDGED:
        return False
    new = {
        j.test: timing_record.Timing(j.tries[-1].median, j.tries[-1].longest)
        for j in JUDGED
        if j.budget not in NOT_BESIDE_MAIN
    }
    if not new:  # only the starts: nothing to keep (and nothing hidden)
        return False
    sha = os.environ.get("GITHUB_SHA", "")
    machine = machine_for_budgets()
    record_machine = machine.timing_record if machine is not None else None
    record = timing_record.load(RECORD_KIND, machine=record_machine)
    # added to what main's other sessions kept of this commit (the UI lab
    # job runs some budget tests by themselves)
    kept = dict(record.timings) if record and record.commit == sha else {}
    kept.update(new)
    return timing_record.save(RECORD_KIND, kept, sha, machine=record_machine)


def _ordered() -> list[Judged]:
    """Over first, then retried, then the rest as they ran."""
    return sorted(JUDGED, key=lambda j: (j.passed, len(j.tries) == 1))


def summary_lines() -> list[str]:
    """Every judgement, one line each, for pytest's summary."""
    lines = []
    for judged in _ordered():
        last, first = judged.tries[-1], judged.tries[0]
        warm = f"{max(first.warm_up):.1f}" if first.warm_up else "-"
        lines.append(
            f"{judged.test.rsplit('/', 1)[-1]}  {judged.budget.name}"
            f" {judged.budget.ms:g}: median {last.median:.1f}, longest"
            f" {last.longest:.1f}, warm-up longest {warm} - {judged.verdict()}"
        )
    return lines


def summary_markdown() -> str:
    """Every judgement as a table, for CI's run page."""
    lines = [
        "## Budget tests",
        "",
        (
            "Each timed action in the main suite (pytest), offscreen, in ms."
            " When judged, its median is held to the budget and its longest run to"
            " 50 ms (or the budget, if longer). A try over either is taken once"
            " more - up to twice more again while the PC measures saturated"
            " (decision 0040) - and the first is shown with the last. A test"
            ' over in every try while every reading said busy is "over on a'
            ' busy PC" (decision 0103). On the shared Linux pull request runner,'
            " a frame median miss within the slot limit is a timing notice. A test"
            " listed as a known debt (tests/budget_debts.py, ADR-015) over its budget"
            " but within its ceiling is named so, not failed. The warm-up"
            " (a first pass of the same actions) is recorded, not judged."
        ),
        "",
        "| Test | Budget | Median | Longest | Warm-up longest | |",
        "|---|---|---|---|---|---|",
    ]
    for judged in _ordered():
        last, first = judged.tries[-1], judged.tries[0]
        warm = f"{max(first.warm_up):.1f}" if first.warm_up else ""
        verdict = judged.verdict()
        lines.append(
            f"| {judged.test.rsplit('/', 1)[-1]} | {judged.budget.name}"
            f" {judged.budget.ms:g} | {last.median:.1f} | {last.longest:.1f} |"
            f" {warm} | {verdict if judged.passed else f'**{verdict}**'} |"
        )
    return "\n".join(lines) + "\n"
