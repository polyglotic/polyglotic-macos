# 0308 Design baseline at the trunk merge

- **Status:** Accepted for the [design detector](0140-impeccables-rules-in-the-ui-lab.md)
  on the machine that produced the images.
- **Date:** 2026-12-09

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

The baseline was set on the Windows PC that produced CI's images. The rerun reproduced all 669 new findings
against the prior baseline. The accepted baseline stores 130 distinct
state, rule and location keys, with 101 additions and 39 removals.

Keep shrinking this baseline as findings are resolved. Run
`uv run python -m tools.ui_lab design --accept` on the matching reference
machine after a fix and review the diff. The command rewrites the set
with all current findings. It does not enforce the shrink-only rule.
