# 0232 Route Windows jobs by capability

- **Status:** The `checks` label survives from the change to
  [0025](0025-ci-on-self-hosted-runners.md). The second PC now also runs
  the UI lab and Package. See [0310](0310-trunk-based-ci.md) for development triggers.
- **Date:** 2026-11-18
- **Decided by:** Claude, 2026-11-18, on polyglotic-hq project 504's
  proposal (its brief: "If its goldens differ, don't let it take UI lab
  jobs (labels) until resolved"; "move load off the main PC"). Claude
  reviews it with the pull request.

## Situation

Two Windows jobs using about 2.4 GB each competed with a live server on
2026-11-18. A trial on a second PC (project 504, run 44202642634) found
22 of 215 golden images differed across machines, including differences
in Windows fonts. Startup took 510 ms against a 400 ms budget. Checks
passed 6,632 tests with three failures. A Windows label alone could not
tell which jobs the second PC could take.

## Decision

The development workflows in this snapshot route each job separately.

- [Windows checks](../../.github/workflows/windows.yml) take the `checks`
  label and allow 60 minutes. The [dependency smoke test](../../.github/workflows/windows-dependencies.yml)
  also uses `checks`.
- The UI lab targets `gpubox`. Keep [timed runs separate](0105-ci-timed-steps-hold-the-pcs-lock-alone.md).
  The [machine registry](../../tools/ui_lab/machines.toml) gives each
  reference machine its own images, timing factor and [design baseline](0140-impeccables-rules-in-the-ui-lab.md).
  Picture and design approval are independent. Both are pending for
  `gpubox` in this snapshot.
- [Package](../../.github/workflows/package.yml) can rehearse on `gpubox`
  or a hosted Windows runner. The Windows job in [Release](../../.github/workflows/release.yml)
  still requires both `self-hosted` and `windows`.
- [Dependency audit](../../.github/workflows/audit.yml) and
  [dictionary packs](../../.github/workflows/dictionary-packs.yml) use Linux.

## When to revisit

If a move reduces queue time, verify the job on the target machine before
assigning its label. Recheck [workflow selection](../../tests/test_workflows.py)
and [machine detection](../../tests/tools/test_ui_lab_machines.py). Approving
one machine's images for another would hide font and rendering changes.
