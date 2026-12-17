# 0140 Impeccable's design rules, translated for Qt, in the UI lab

- **Status:** The detector remains. [0232](0232-checks-on-windows-run-on-any-runner-labelled-checks.md)
  explains machine selection and [0308](0308-design-baseline-at-the-trunk-merge.md)
  records the redesign baseline.
- **Date:** 2026-11-15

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

The [lab](../../tools/ui_lab/__main__.py) compares gated states in English
at 100% system text size and Normal app text size. The [detector](../../tools/ui_lab/design.py)
keys findings by state, rule and location. It normalises digits in
widget names and ignores changing measurements.

Use the detected [machine's baseline](../../tools/ui_lab/machines.toml).
With `--gate`, new design findings fail only when `design_approved` is
true for that machine. Picture approval is independent. The CI machine
`gpubox` reports new findings while its design baseline awaits approval.
An unknown machine reports findings without a baseline and cannot
accept one. [Machine tests](../../tests/tools/test_ui_lab_machines.py)
cover the selection and approval rules.

The rules here adapt the guidance to Qt. This repository includes no
Impeccable code, skill text or hooks.

## Why

- The same level as the website: a deterministic pass that catches drift
  before a person looks, so the judge spends its time on what only an eye
  can see (design principles, hierarchy, the glossary).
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

Revisit a noisy rule in the detector and its tests. Check the
resulting baseline diff on the matching machine. Removing the detector
would also require changing the lab's reports, judge and gate.
