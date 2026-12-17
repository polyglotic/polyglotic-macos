# 0270 Compare Linux budget tests with Linux measurements on main

- **Status:** Accepted. Extends the [Windows comparison](0136-a-pull-request-over-budget-is-judged-beside-mains-record.md)
  to Linux. Frame timings now have their own rule.
- **Date:** 2026-11-20

## Situation

`tests/ui/test_look_drag.py::test_a_step_of_a_look_drag_within_a_frame`
(the `frame` budget, 8 ms) failed Checks (Linux) on four pull requests on
2026-11-20, at medians of 8.2-10 ms. None of them had touched it. Main's
own Linux run that day passed it only on a second try (7.4 ms, after 8.0).
On Windows the same day it measured 5.9 ms. The Linux runner was a container
on the user's PC with 2 CPUs, beside the live server and the Windows runners.
Each failure forced a re-run of the job for the entire batch.

The Windows record lived under `C:\ProgramData`. Linux treated that as a
relative path inside the checkout and lost the record on each clean run.

## Decision

The [pytest judge](../../tests/budget_judge.py) keeps `pytest-linux`
separate from `pytest-win32`. The [timing record](../../tools/timing_record.py)
lives under `~/.polyglotic-ci` on Linux so a fresh checkout does not
erase it. A manual measurement on a self-hosted Linux runner on `main`
records the result without comparing `main` to itself. See
[0311](0311-run-extra-checks-on-demand.md) for the timing triggers.

For comparable tests over budget after retries, the [comparison](../../tests/test_budget_judge_beside_main.py)
requires both the median and the longest sample to stay within 1.5 times
the recorded values. Missing records give no allowance. Startup has its
own [absolute budgets](0103-the-start-judged-on-a-calm-pc.md).

The original drag test is gone. The [frame policy](../../tests/test_budget_judge_frame_policy.py)
excludes frames from comparison with `main`. In a self-hosted Linux
pull request run, a frame median over budget produces a timing notice
if the longest sample stays within the slot limit. A slot overrun still
fails.

## When to revisit

If regressions below the comparison threshold escape detection, review
measurements on `main`. If records keep disappearing, check the runner's
storage before changing a budget.
