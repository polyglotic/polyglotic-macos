# 0195 GitHub's Mac judges an interface budget's median at twice the budget

- **Status:** accepted
- **Date:** 2026-11-16

## Situation

The suite times interface actions against their budgets
(`tests/budget_judge.py`, `perf.budgets`): the median of the runs within
the budget and each caption update within the 50 ms slot. On GitHub's own
Mac runner, a live caption update with pinyin took a
median of 4.1 ms and then 5.0 ms against `NEW_CAPTION`'s 4 ms. Its longest
runs were 7.8 and 9.1 ms. That VM can't say how busy it is ("the PC's load
unknown"), so the judge gives it two tries, not the busy PC's extra ones.
The VM is noisy at this scale: in tests its 50 ms and 60 ms sleeps took
125 and 151 ms.

## Decision

On macOS with `RUNNER_ENVIRONMENT=github-hosted`, the
[pytest judge](../../tests/budget_judge.py) doubles the median limit.
For any one sample it uses the greater of the ordinary action budget
and the slot budget (50 ms). For example the [hosted Mac tests](../../tests/test_budget_judge_on_githubs_mac.py)
allow an 8 ms median for a new caption but reject a 60 ms sample.

The multiplier applies only to hosted Mac medians. The [packed startup check](0193-a-macs-start-is-judged-after-its-first-launch.md)
has its own limit. Windows reference machines have their own timing factors.

## Why

A budget of a few milliseconds measures the app on a calm machine. On that
VM, the noise is as large as the budget, so a failure there can't tell a
slow app from a slow VM. Twice the budget still catches a doubling, such as
an extra layout pass per caption, and the 50 ms limit on any one run still
catches a stall. Other options were weaker:

- a bigger Mac budget would hide a real slowdown on people's Macs;
- skipping the budget tests on the Mac would lose the guard;
- re-running until green is a flake, not a check.

## What would make us reverse it

If a person's Mac (not the runner) shows these actions over their budgets,
the code needs the work, not the judge. Also reverse it if a slowdown under
twice the budget gets through on the Mac and is found later.

## How we'd reverse it

Remove the hosted multiplier from `median_allowed` and update the tests.
Keep the machine-specific budget and the single-sample limit.
