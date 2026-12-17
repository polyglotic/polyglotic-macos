# 0105 Keep Windows timing runs apart from heavy work on the same PC

- **Status:** accepted (reversible)
- **Date:** 2026-11-14
- **Decided by:** polyglotic-hq project 312, at Claude's request (2026-11-14: "a way to run the UI lab's timing job alone on the PC ... a runner lock or a concurrency group"). Claude accepted keeping the lock in ProgramData, given the runners' folders' permissions, with no ACL changes. Claude reviews it with the pull request.

## Situation

In the original setup two Windows services ran desktop jobs on the same PC.

The start test (`tests/ui/test_start_with_a_big_learner.py`, 400 ms) slows about 45-55 ms for each 10 % of the PC in use (312). In 184 UI lab runs between 2026-11-10 and 2026-11-13, its median depended on what the other runner was doing:

| Other runner     | Median | Runs over 400 ms |
| ---------------- | ------ | ---------------- |
| idle             | 375 ms | 0 of 20          |
| a Checks job     | 380 ms | 11 of 110        |
| the other UI lab | 382 ms | 3 of 33          |

From 2026-11-13 14:00 UTC, with agents busy, the start was 472 ms beside the other UI lab (7 of 8 over), whose language walk runs four processes at once.

## Decision

In the [development Windows workflow](../../.github/workflows/windows.yml),
hold the [machine lock](../../tools/ci_lock.py) exclusively for each timed
UI lab pass and both startup measurements. The main pytest steps,
[dependency smoke tests](../../.github/workflows/windows-dependencies.yml)
and untimed language walk take it shared. The language walk also runs at
lower priority. See [0232](0232-checks-on-windows-run-on-any-runner-labelled-checks.md)
for runner selection.

The lock lives in ProgramData because the service accounts cannot open
each other's runner folders. Windows releases the lock when the handle
closes, even on cancellation. One byte protects the running steps, another
lets a waiting exclusive step stop new shared steps from passing it.
Use `shared --if-present` for local work that should respect an existing
lock without creating one.

The UI lab sets a 60-minute lock wait to cover a full Checks run, with
150 minutes for the job including memory and CPU waits. On lock timeout
an exclusive step fails and a shared step runs unlocked. A missing lock
on other platforms leaves the command unchanged.
[Lock tests](../../tests/tools/test_ci_lock.py) cover these policies.

## Why

A workflow concurrency group would serialize whole jobs. The file lock
covers only competing steps on one machine and also works across
repositories. Removing a runner would also cut throughput (project 147). Other work can still skew the result. The [startup test](../../tests/ui/test_start_with_a_big_learner.py)
waits longer for the first calm sample and compares the parts with
[recorded timings](../../tools/start_record.py) (project 314). A uniform slowdown could
also be a regression, so a busy sample alone cannot establish a pass.

## When to revisit

If waits dominate the queue or unrelated work dominates the measured
load, try dedicated hardware. Update both Windows workflows and their
tests together before removing the lock.
