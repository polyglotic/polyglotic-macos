# 0140 Impeccable's design rules, translated for Qt, in the UI lab

- **Status:** accepted
- **Date:** 2026-11-15
- **Decided by:** the founder asked for Impeccable on the website and "this
  framework to the same level ... for the desktop app" (polyglotic-hq
  DECISIONS #163, 2026-11-15); built in polyglotic-hq project 347.

## Situation

Impeccable (pbakaus/impeccable, Apache-2.0) is a design skill for coding
agents with a deterministic detector of 62 rules run on a rendered web page:
contrast, line length, the type scale, corner radii, cramped padding, text
over text, generated-UI tells. It reads HTML and CSS only; Qt widgets have
no DOM and no DevTools port, so its detector can't see our windows. The UI
lab already draws every state offscreen and runs code checks on what each
window draws (`checks.py`: clipped and small text, contrast from the
pixels, names, keyboard reach, scrollbars, squashed layouts).

## Decision

`tools/ui_lab/design.py` asks Impeccable's questions of each window a state
shows, from what it draws (each run of text with its place, size, font and
colour; each rounded shape and its radius) and from its pixels: the type
scale, font families, text over text, targets under 24 px (with WCAG's
spacing exception), more than three accent hues, corner radii off the scale
or too many in one window, near-miss left edges, odd margins above 6 px,
lines over 80 characters, tight leading, capitals, wide tracking, cards in
cards, grey text on colour, cramped controls. Every lab run records its
findings in each state's JSON and `design.md`; the judge's kit includes
them.

The [UI lab gate](../../tools/ui_lab/__main__.py) checks new design
findings in gated states in English at 100% system text size and Normal
app text size. Each [reference machine](../../tools/ui_lab/machines.toml)
has a separate baseline keyed by state, rule and widget location.
Only a machine with `design_approved` can fail the gate on new design
findings. An unknown machine reports findings and cannot accept a baseline.

[0232](0232-checks-on-windows-run-on-any-runner-labelled-checks.md) covers
machine selection. Follow [0308](0308-design-baseline-at-the-trunk-merge.md)
when reducing existing debt. The [design tests](../../tests/tools/test_ui_lab_design.py)
exercise the detector.

## Why

- The same level as the website: a deterministic pass that catches drift
  before a person looks, so the judge spends its time on what only an eye
  can see (109's principles, hierarchy, the glossary).
- New findings only, as 0136 judges budgets beside main's record: a gate
  that failed on every old finding would be waived wholesale on day one.
- Alternatives not taken: running Impeccable's detector on a rendered
  screenshot (it needs a DOM); a separate CI step (it would draw every
  state twice).

## What would make us reverse it

- The gate fails on findings that aren't problems (a rule too noisy to
  keep), or a rule stops finding anything for months.
- Its time in the lab run grows past what the CI runner can carry.

## How we'd reverse it

Remove a noisy detector from `RULES` and review the baseline diff on
each affected machine. Retiring the detector entirely would also require
removing its use in the lab, reports, gates and tests.
