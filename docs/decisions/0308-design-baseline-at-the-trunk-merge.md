# 0308 Design baseline at the trunk merge

- **Status:** accepted
- **Date:** 2026-12-09
- **Decided by:** the founder on 2026-12-09 at 10:39 (project 2828).

The 0.2.0 redesign did not run the full UI lab gate in its sandbox. The
normal-size gate on [desktop #1991, run 48195982627](https://github.com/polyglotic/polyglotic-desktop/actions/runs/48195982627)
at `48033e1ee` reported 669 new design findings.

| Detector rule  | New findings |
| -------------- | -----------: |
| Stray stroke   |          586 |
| Nested cards   |           70 |
| Line length    |            8 |
| Gray on colour |            4 |
| Accent count   |            1 |
| **Total**      |      **669** |

This recorded the baseline for [0140](0140-impeccables-rules-in-the-ui-lab.md)
with `tools.ui_lab design --accept` on the Windows PC
that produced CI's images. The rerun reproduced all 669 new findings
against the prior baseline. The accepted baseline stores 130 distinct
state, rule and location keys, with 101 additions and 39 removals.

[0232](0232-checks-on-windows-run-on-any-runner-labelled-checks.md)
describes how the lab selects a separate baseline for each machine.
Project 1017 owns this redesign debt. The baseline can only shrink from
here. Remove entries as the underlying findings are resolved.
