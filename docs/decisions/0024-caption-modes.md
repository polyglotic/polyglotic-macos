# 0024 Caption timing is a mode the learner picks - Steady by default - and the rules' own defaults stay the proof of concept's

- **Status:** Original timing rules. The mode choices changed in
  [0246](0246-steady-is-word-by-word-and-the-default-quick-preview-retires.md).
  Only Instant remains in 0.2.0.
- **Date:** 2026-11-05
- **Decided by:** the user accepted Steady as the default with Quick
  preview as the other choice (polyglotic-hq DECISIONS.md #4,
  2026-11-05); polyglotic-hq project 064 wired it; Claude reviews

## Situation

Project 033 added the timing options (a shorter hangover, breath cuts,
one glimpse, joins only onto fragments) to `TimingRules`, all off by
default, and projects 021, 037 and 046 measured every capacity and cost
figure with two sets of them: Y (Steady) and Z (Steady with a preview).
The app still ran the proof of concept's timing - live updates every
1.5s, a 0.8s hangover, whole-run joins - which 021 found the biggest
waste (project 062). Settings saved by earlier versions hold a
live-update interval (1.5s by default, or "Off"), never a mode.

## Decision

The selected timing used its own rules, leaving the defaults of
`TimingRules()` intact. Changing those defaults would also change the
meaning of timing tests, shared rule cases and server benchmarks.
The [timing module](../../src/polyglotic_desktop/core/listening/timing.py)
keeps `INSTANT_RULES` separate.

Before modes, every settings file contained a live-update interval.
An interval other than the old default of 1.5 seconds or Off indicated
a choice of Live updates. Carrying the default over as an explicit choice
would have put everyone on the most expensive timing.
