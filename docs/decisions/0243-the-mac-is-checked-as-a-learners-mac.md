# 0243 Check the Mac release in a learner's environment

- **Status:** The learner checks remain. [0313](0313-mac-distribution-signing.md)
  changed the expected Gatekeeper verdict for distribution builds.
- **Date:** 2026-11-20

## Situation

Two failures reached learners on 2026-11-18 despite passing Mac checks.
The runner's Python installation masked [missing TLS roots](0236-a-mac-trusts-the-roots-macos-ships.md).
A caption window could not be resized and its settings opened behind it.
The checks had never moved a real mouse with another app in front.
Seventeen wording failures already obscured regressions in the Mac suite.

## Decision

Include `learner` in [Mac release qualification](../../.github/workflows/macos.yml).
It defaults to off even when `release` is selected. The [workflow tests](../../tests/test_workflows.py)
check which steps run. A green job alone cannot show which inputs were
selected. See the [evidence checklist](../macos.md#the-mac-as-a-learners-mac-decision-0243).

- Test [settings changes and restoration](../../tools/macos_sweep_evidence.py)
  from source. Select `parity` separately for full-screen interaction
  and sound output.
- With `pack` or `release` enabled and `keep_app` off, [test the bundle](../../tools/macos_learner_checks.py)
  and [update from the published release](../../tools/package/macos_update_from_release.sh).
  A Developer ID download must pass Gatekeeper and open normally. Only
  a test build can retry with emulated approval.

## Why

Temporarily hiding the runner's extra tools exposes accidental dependencies
without maintaining a separate Mac image. Pin uv's managed Python so the
checks can keep running, then restore the hidden directories even after
failure. A fresh account exercises installation and TLS without the
runner's existing settings. It has no second desktop session.

## When to revisit

Review a missed failure against the evidence for that build. If the
extra time forces routine omissions, reconsider the split between the
hosted checks and [hands-on checks](../macos.md#what-still-needs-a-person).
The learner tools run separately from normal startup. Omitting the input
also loses the check against the published release.
