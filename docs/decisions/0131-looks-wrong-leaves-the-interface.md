# 0131 Keep caption refresh after removing “Looks wrong?”

- **Date:** 2026-11-15
- **Status:** Accepted. The comparison interface and comparison code are gone.

## Decision

“Looks wrong?” once let a learner send a finished line to the best model,
compare two versions and choose one. The caption and transcript actions,
comparison card and Ctrl+Alt+W shortcut have been removed.
[The application test](../../tests/ui/test_desktop_app.py) checks that
the command stays out of the interface.

The [listening session](../../src/polyglotic_desktop/connection/session.py)
still carries a binary recheck request and its result. Reusing the session
avoids opening another connection for audio already held by the
[recent speech store](0027-recent-speech-store.md). The server owns this
[protocol](../../AGENTS.md#the-protocol).

## Current use

If the first part of a displayed continuation changes independently,
[the listener](../../src/polyglotic_desktop/main/qt_listener.py) can request
the second part's own audio by caption ID. A later answer or withdrawal
wins over a pending refresh. A failed or expired request cannot replace
the line. Only the display consumes the result. The refresh does not emit
the old comparison's `line_flagged` event.

[Wiring tests](../../tests/ui/test_main_wiring.py) check which audio is
sent and what happens if a newer answer arrives first. Reintroducing a
learner-facing comparison would need a new interaction and a review of
what it sends and keeps.
