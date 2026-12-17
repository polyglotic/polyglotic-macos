# 0246 How the old caption modes map to stored values

- **Date:** 2026-11-20
- **Status:** Historical names used by the [tracking plan](../../tests/tracking_plan/tracking-plan.yaml).
  From 0.2.0 only Instant runs.

## Decision

The modes introduced in [0024](0024-caption-modes.md) changed names in 0.1.x. Keep their
stored meanings distinct when reading old files and usage events.

- `steady` was the original Steady, later called Whole captions.
- `live` was Live updates, renamed Instant.
- `words` was the later, word-by-word Steady. `calm` waited for established
  words. Both used [paced playout](0245-captions-words-are-played-out-at-the-pace-they-were-said.md).
- `preview` was Quick preview. It showed text sooner than the original
  Steady but cost about 1.4–1.7 times as much GPU work. When it retired,
  0.1.x mapped a choice of it to the new Steady.

A save wrote every setting, including defaults. `caption_timing` alone
couldn't distinguish a learner who chose Steady from one who never touched
it. Later builds kept `caption_mode_chosen` separately so a new default
could reach untouched installations. Moving a slider did not choose a mode.
[Decision 0220](0220-every-feature-on-for-a-new-learner.md) generalised
that distinction to other settings.

## What still applies

Using one timing for 0.2.0 simplified the release and let Desktop retire
the preset bundle and dedicated Video renderer together. [Settings](../../src/polyglotic_desktop/ui/settings.py)
preserve mode, playout and reading-path keys for rollback. Even a saved
Acquisition delay cannot hold back live translation. The interval and
maximum wait still apply under [0068](0068-every-caption-mode-has-a-longest-wait-for-text.md).

[Mode tests](../../tests/ui/test_caption_modes.py) exercise old choices
through a save. Reintroducing another mode would also require checking
the server's accepted event values first. Missing `words` and `calm`
once dropped whole [session summaries](0271-every-usage-event-checked-against-a-copy-of-the-tracking-plan.md).
