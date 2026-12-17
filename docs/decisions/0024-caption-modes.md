# 0024 Keep timing defaults separate from the app’s caption timing

- **Date:** 2026-11-05
- **Status:** The rule defaults still apply. [0246](0246-steady-is-word-by-word-and-the-default-quick-preview-retires.md) covers the renamed
  0.1.x modes and the move to Instant alone.

## Decision

Desktop originally offered Steady, Quick preview and Live updates. A mode
selected a set of timing rules and an update interval locally. The server
did not need a mode switch.

Keep the default constructor in [timing.py](../../src/polyglotic_desktop/core/listening/timing.py)
independent of the app's choice. `TimingRules()` uses a 0.8 s silence
hangover, no breath cuts and joins of unrestricted fragment length.
Changing those defaults with the app would silently change the inputs
to [timing tests](../../tests/test_timing.py) and [shared rule cases](../rule-cases/README.md).

Desktop now passes `INSTANT_RULES` explicitly. It cuts long speech at a
breath or the six-second limit and joins only onto fragments shorter
than two seconds. The [longest wait](0068-every-caption-mode-has-a-longest-wait-for-text.md)
can bring a live update forward without forcing a finished caption.
