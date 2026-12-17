# 0105 Isolate timed Windows CI steps on each PC

- **Status:** Accepted. The exclusive lock now covers UI lab measurements
  as well as startup. [0312](0312-focus-desktop-checks.md) covers Linux
  timing separately.
- **Date:** 2026-11-14

## Situation

The two Windows runners (`hughs-pc-windows`, `hughs-pc-windows-2`) ran two jobs at once as services on the user's PC.

The start test (`tests/ui/test_start_with_a_big_learner.py`, 400 ms) slows about 45-55 ms for each 10 % of the PC in use. In 184 UI lab runs between 2026-11-10 and 2026-11-13, its median depended on what the other runner was doing:

| Other runner     | Median | Runs over 400 ms |
| ---------------- | ------ | ---------------- |
| idle             | 375 ms | 0 of 20          |
| a Checks job     | 380 ms | 11 of 110        |
| the other UI lab | 382 ms | 3 of 33          |

From 2026-11-13 14:00 UTC, with agents busy, the start was 472 ms beside the other UI lab (7 of 8 over), whose language walk then ran four processes at once.

## Decision

[Windows CI](../../.github/workflows/windows.yml) takes the
[PC's lock](../../tools/ci_lock.py) exclusively for each timed UI lab pass
and both startup tests. The Checks suite and the untimed language walk
share it. GitHub queues lab jobs, but a concurrency group alone would
serialize whole jobs and could not coordinate with another repository or a
local run.

- Keep `steps.lock` under `%PROGRAMDATA%\polyglotic-ci`. The runners'
  accounts can read that folder but cannot open each other's runner
  folders. Read access is enough for `LockFileEx`. Windows releases
  locks when the file handle closes, even if the holder is killed.
- The first byte protects the work. An exclusive waiter holds a second
  byte so new shared steps queue behind it while existing ones drain.
  Local runs can use `--if-present` to cooperate on a runner PC.
- The lab waits for enough free memory before locking and allows a full
  Checks run for the lock wait. If that wait expires, an exclusive step
  fails and a shared step reports that it runs unlocked. The
  [workflow tests](../../tests/test_workflows.py) check the limits.
  [Lock tests](../../tests/tools/test_ci_lock.py) exercise contention and
  cancellation on Windows.

## Load outside CI

On 2026-11-14 a startup test spent its full minute waiting at 77–79% CPU
load. The lock cannot stop unrelated work, so the [startup test](../../tests/ui/test_start_with_a_big_learner.py)
allows three minutes for the first calm period and one minute on retries.
[Startup measurements](0103-the-start-judged-on-a-calm-pc.md) still judge
the whole start. Comparing its parts alone could miss a regression that
slowed every part equally.

## When to revisit

If waits dominate the queue, check which jobs hold the lock and how much
load comes from outside CI before changing the steps that take it.
