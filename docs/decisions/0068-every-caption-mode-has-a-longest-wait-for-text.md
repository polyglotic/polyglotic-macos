# 0068 Bound the wait for a live caption update

- **Date:** 2026-11-11
- **Status:** The wait still applies to Instant. [0246](0246-steady-is-word-by-word-and-the-default-quick-preview-retires.md) covers the
  retired schedules.

## Decision

Without a separate limit, a long stretch of speech could leave the screen
unchanged until a breath cut. Cutting speech into shorter finished captions
would break more sentences and discard context.

In [CaptionTiming](../../src/polyglotic_desktop/core/listening/timing.py)
a live update is due at the earlier of the interval and the maximum wait
since the last update or the caption's start. The server's pace hint can
stretch both. The [speech budget](0097-live-updates-wait-their-turn-under-the-speech-ceiling.md)
can defer a due update, so this rule bounds scheduling, not delivery or
paint time. Finished captions never wait for a live slot.

[Settings](../../src/polyglotic_desktop/ui/settings.py) still accept saved
intervals from 0.5 to 20 seconds and waits from 2 to 6 seconds. An interval
of 10 seconds cannot override a shorter wait. This was why the old Timing
panel offered intervals only up to 6 seconds. That panel has gone.
[Migration tests](../../tests/ui/test_caption_modes.py) distinguish explicit
choices from the old defaults. The defaults are now one second between
updates and two seconds for the maximum wait.

Revisit this limit if the server takes over scheduling or the extra
requests exhaust the speech budget.
