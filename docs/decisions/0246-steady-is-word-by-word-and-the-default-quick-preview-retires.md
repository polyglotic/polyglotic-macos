# 0246 Steady is word by word and the default; the modes are renamed; Quick preview retires

- **Status:** 0.1.x mode names and migration from [0024](0024-caption-modes.md).
  The [tracking plan](../../tests/tracking_plan/tracking-plan.yaml)
  retains the values for old clients. Only Instant remains in 0.2.0.
- **Date:** 2026-11-20
- **Decided by:** Claude asked for it to be built on polyglotic-hq
  DECISIONS #230's recommendations, reversibly, before the user's formal
  answer (526's brief, Phase 2; the user, 2026-11-20: the polish and
  Steady "ship these together"; #233: "A is fine, can have them as
  options"). The user tries a preview build before any release.

## Situation

Quick preview first replaced Steady on 2026-11-08. The original
Steady became the default again on 2026-11-09 because its
listening mark made the wait clear. Quick preview could stall after
one glimpse. Continuous updates during long speech brought Quick preview
back as the default on 2026-11-18. It showed words after about 2 seconds
instead of 4.5–5.5, at 1.4–1.7 times the GPU cost.

The playout ([0245](0245-captions-words-are-played-out-at-the-pace-they-were-said.md))
shows a caption's words at the pace they were said. It needs a caption
mode to live in, and the three modes' names no longer said what each did:
"Steady" showed whole captions; "Live updates" is also the glossary's word
for an update.

## Decision

The 0.1.x choice rule kept `caption_mode_chosen` separate from the effective
`caption_timing`. Every save wrote the effective value for older builds.
From 2026-11-18 changing an interval or the longest wait alone no longer
pinned a learner to a mode. Only an explicit choice did.

- `words` was the new Steady, the default at this change. A saved
  Quick preview (`preview`) choice moved to it.
- `calm` paced only words the server called established.
- `steady` became Whole captions and `live` became Instant. Keeping
  those stored values preserved earlier choices across a rollback.

## Since 0.2.0

[Settings](../../src/polyglotic_desktop/ui/settings.py) keeps old modes,
the Follow, Acquisition and Both reading paths and their delays for
rollback. None selects a renderer. Instant still reads the live-update
interval, longest wait for text and settling time. The old Timing panel
capped intervals at six seconds because the longest wait would have
triggered an update first. That cap belonged to the control.

[The timing tests](../../tests/ui/test_caption_modes.py) check the old
values against Instant and verify that a save preserves them.
