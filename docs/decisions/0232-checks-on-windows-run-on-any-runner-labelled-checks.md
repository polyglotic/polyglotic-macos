# 0232 Route Windows checks separately from the UI lab and releases

- **Status:** Accepted. The `checks` label from the second-PC trial still
  applies. Machine-specific baselines replaced the restriction that
  `gpubox` could run only Checks. This refines [0025](0025-ci-on-self-hosted-runners.md).
  See [0311](0311-run-extra-checks-on-demand.md) for triggers.
- **Date:** 2026-11-18

## Situation

On 2026-11-18 memory pressure on the PC hosting the live server stalled
merges for hours. The server VM used 15.8 GB of 31 GB. The two Windows
runners' jobs (about 2.4 GB each) were the biggest load that could move. A third
Windows runner, `gpubox-windows`, was added on a second PC
(`gpubox`, Windows 10 22H2, Ryzen 5 5600X, 16 GB).

Its trial run (both Windows jobs on it alone, 2026-11-18, run 44202642634):

- **UI lab:** 193 of 215 states drew as their goldens; 22 didn't (Windows
  10 has no Segoe Fluent Icons and an older Malgun Gothic, and one popover
  moves with the icons). The start with 30,000 words took 510 ms against
  its 400 ms budget. The goldens and main's timing record belonged to the
  user's PC (decision records 0031, 0136).
- **Checks (Windows):** 6,632 passed, 3 failed: the trial's own workflow
  edit; `test_this_pc_is_as_before`, which wants Windows 11; and a pack
  learner's start, whose interface thread froze a median 101 ms against
  100 on the slower CPU. pytest took 16 minutes (12-13 on the user's PC),
  close to the job's 20. (Segoe Fluent Icons, which the band's tests
  measure with, is installed on gpubox from Microsoft's design download.)

A runner with the default Windows labels could pick up any job
requesting only `[self-hosted, windows]`.

## Decision

Use a label for each job's requirements. A new machine can take
[Windows checks](../../.github/workflows/windows.yml) with the `checks`
label without also taking jobs that depend on its fonts or access to
release secrets.

- The UI lab runs on `gpubox`. The [machine registry](../../tools/ui_lab/machines.toml)
  separates pictures, design baselines and timing records by host and font
  fingerprint. Its timing factor accounts for the slower CPU. Using
  another PC's baselines would flag differences caused by the machine
  itself. Image comparisons and [design findings](0140-impeccables-rules-in-the-ui-lab.md)
  gate independently after approval on the matching machine.
- [Package](../../.github/workflows/package.yml) rehearses on `gpubox` or
  GitHub's Windows runner. [Release](../../.github/workflows/release.yml)
  keeps the `self-hosted` and `windows` labels for publication.
- The [dependency audit](../../.github/workflows/audit.yml) and
  [dictionary packs](../../.github/workflows/dictionary-packs.yml) moved
  to Linux.

[Workflow tests](../../tests/test_workflows.py) check the labels and the
time allowed for Checks. [Machine tests](../../tests/tools/test_ui_lab_machines.py)
check how the lab selects its baselines.

## When to revisit

If the queue stalls, another qualified runner can take `checks`. Moving
the lab also requires measuring the new machine and reviewing its images.
