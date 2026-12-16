# 0167 Windows CI checked ready pull requests in batches

- **Status:** replaced by [0310](0310-trunk-based-ci.md) on 2026-12-16.
- **Date:** 2026-11-16
- **Decided by:** the user, 2026-11-16 ~00:25 (polyglotic-hq DECISIONS.md
  #177: "yes approved go ahead"), on Claude's proposal; built by
  polyglotic-hq project 379. Claude reviewed it with the pull request.

## Situation

On 2026-11-15 the desktop's CI queue reached 18-27 runs on its three
runners (two Windows, one Linux), and pull requests waited up to 90 minutes
to start. That day (polyglotic-hq 379, from `gh run list` and each run's
jobs):

- 147 CI runs: 131 on 80 pull requests' branches, 16 on pushes to main.
- The Windows jobs ran 182 times: Checks (Windows) 92, about 8 minutes each,
  and UI lab (Windows) 90, about 10 minutes each. That is 1,642 runner-minutes
  on two runners; another 112 were cancelled before they started.
- A Windows job's wait from its run's creation: median 22-26 minutes, p90
  148-239, longest 358-411.

Every push to every pull request ran both Windows jobs, though the agents
worked on Windows and ran the affected tests and the UI lab before pushing
(polyglotic-hq projects/README.md). Claude had already combined four pull
requests into one by hand (#700) to check them once.

## Decision

- **Individual pull requests** ran Checks (Linux) and the secret scan.
  Lint, format, types (mypy, including checks as macOS and Linux) and
  the import rule moved from Windows to Linux so every pull request got
  them. The default mypy target was win32 on any machine (`pyproject.toml`).
- **Checks (Windows) and UI lab (Windows)** shared a reusable workflow,
  `windows.yml`. Two workflows called it.
  - `ci.yml` ran it on pushes to main, labelled pull requests combining
    ready changes, and manual runs on any branch.
  - `windows-parts.yml` ran it for changes to workflows or runner tools
    (`tools/ci_lock.py`, `timing_record.py`, `start_record.py`), including
    changes that also updated dependencies. GitHub matched paths against
    the entire pull request diff before assigning a runner.
- **Dependency changes** (2026-12-14 amendment) to `pyproject.toml` or
  `uv.lock` on individual ready, internal, non-stacked pull requests ran
  [a smoke test](../../.github/workflows/windows-dependencies.yml) on
  `checks`. Windows wheels could fail to load even when Linux passed.
  The smoke test covered imports, Windows adapters, speech inference,
  audio and signatures.
  The combined pull request still ran the full suite and UI lab.
- **Batching** used polyglotic-hq's merge script and merge-stack skill.
  Claude combined pull requests with green quick checks and reviewed
  reports using merge commits on a timestamped branch from main.
  Merging that branch with a merge commit marked each pull request
  merged. After a failure, the script rebuilt the branch without the
  pull request that touched the affected files.
- **Drafts** ran neither CI nor the secret scan until marked ready.
  Claude labelled the combined pull request while it was still a draft
  so its first run saw the label. The `labeled` event could neither
  start a check nor cancel one in progress.
- The `stacked` label (344) still skipped checks on lower branches.
- `tests/test_workflows.py` evaluated each job's `if` for each event
  and label to verify these rules.

## Why

- **The Windows runners were the bottleneck.** A first-come replay of
  2026-11-15 using actual job durations gave a median Windows wait of
  22 minutes and a maximum of 111. Actual waits were longer because the
  replay omitted re-runs. With one batch per merge to main that day (12)
  plus the pull requests that changed CI itself (10 of 80), Windows jobs
  would have run 70 times for 633 runner-minutes, with a median wait of
  0 and a maximum of 8 minutes.
- **Agents already tested on Windows.** CI still had to check its own
  workflows, runner locks and records, and dependency updates that no
  one had tried locally.
- **Alternatives considered**
  - A preliminary job to select checks by changed file would have run
    on the only Linux runner. Windows jobs on main and combined pull
    requests would then have waited in the Linux queue too.
  - A longer `paths` list (the UI lab and its goldens, `main.py`, every
    test marked `windows_only`) matched 52 of the 80 pull requests on
    2026-11-15, mostly for the UI lab. The queue would have persisted.
  - Using `labeled` as a trigger would have started a run and cancelled
    the one in progress whenever someone added a label.

## Expected costs

- **Linux would become the bottleneck.** Quick checks took about 1.5
  minutes longer and ran on each individual and combined pull request.
  The replay put the median Linux wait at 42 minutes (previously 16)
  and the maximum at 197. A second Linux runner for the desktop would
  have reduced those to 0.3 and 36 minutes. Adding a runner to the PC
  was the user's call (polyglotic-hq scripts/RUNNERS.md).
- **Windows failures surfaced later.** A failure on the combined pull
  request had to be traced to an individual change by the files it
  touched before that change could be dropped.

## Original criteria for reconsideration

- Frequent batch failures or failures that could not be traced to one
  pull request would have justified Windows jobs on each pull request
  again, with a second Windows runner if the PC could support it.
- Checks on main failing more often after merging batches.
