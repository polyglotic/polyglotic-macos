# 0131 "Looks wrong?" leaves the interface; the protocol and the server keep the recheck

- **Status:** accepted
- **Date:** 2026-11-15
- **Decided by:** the user, 2026-11-15 ~06:55: "get rid of the looks wrong report button."; polyglotic-hq project 339's brief

## Situation

"Looks wrong?" (project 101) let a learner send a finished line's
held speech to the server's best models and compare the two versions. It
was reachable four ways: a pill on a hovered finished caption in a
caption window, the same on a hovered transcript line, the transcript
line's right-click menu, and Ctrl+Alt+W (the newest finished line), which
Settings > App listed among the hotkeys. The user asked for it to go.

## Decision

- **Gone from the interface:** the caption window's and the transcript's
  hover pill, the transcript line menu's item, Ctrl+Alt+W (it is no
  longer registered with Windows, and Settings no longer lists it), and
  the comparison card (`ui/looks_wrong.py`) with the wiring in `main`
  that sent a line, counted a closed comparison and passed the answer on.
  Help's "What we keep" no longer names it.
- **The listening session still carries rechecks.** Only the active
  capture pipeline holds the recent audio in memory
  ([0027](0027-recent-speech-store.md)). Reusing the session avoids
  opening a second connection. The server owns the binary frame and
  `recheck_result` contract.
- **Continuation refresh** uses that path. When a change to the first
  part invalidates a combined caption, [the listener](../../src/polyglotic_desktop/main/qt_listener.py)
  requests the later part's audio alone. It skips missing audio and
  duplicate requests, expires pending requests after 30 seconds and
  ignores stale or failed answers. Only the display receives the result.
  Retrying would send audio again without a new request.

[The app test](../../tests/ui/test_desktop_app.py) checks that no
comparison command remains. [The wiring test](../../tests/ui/test_main_wiring.py)
checks which audio goes out and that a newer answer wins.
