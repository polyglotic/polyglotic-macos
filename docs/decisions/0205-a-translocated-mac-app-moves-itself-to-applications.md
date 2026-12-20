# 0205 A Mac app run from macOS's temporary copy offers to move itself to Applications

- **Status:** accepted
- **Date:** 2026-11-17

## Situation

Opening a downloaded app in place can start a read-only copy under
`AppTranslocation`. [Velopack](0202-the-mac-updates-itself-through-velopack.md)
cannot update that copy. [Distribution signing](0313-mac-distribution-signing.md)
checks whether the app can open. The updater still needs a writable
installation.

## Decision

- At its start (after the interface language, before the first run's
  screens), the packed Mac app asks `ports.system.Translocation` whether it
  runs translocated: its path, or Security's `SecTranslocateIsTranslocatedURL`
  (`platform/macos/translocation.py`).
- If so, it asks once - whatever the answer (`applications_offered` in
  settings) - **Move Polyglotic to Applications?**, with how to do it by
  hand in the same box (`ui/move_to_applications.py`).
- **Move to Applications** moves the real app (found with
  `SecTranslocateCreateOriginalPathForURL`, never the copy) into
  `/Applications`, or `~/Applications` when the learner can't write there.
  A Polyglotic already there goes to the Bin, not deleted. Then the
  `com.apple.quarantine` attribute comes off the moved app, and a small
  shell waits for this process to end and `open`s the app from its new
  place. If the move fails, a second box says plainly how to do it by hand.
- Windows has no such thing: `OsAdapters.translocation` is None there.

## Why

- **The quarantine attribute comes off** after the learner accepts
  the move, so the app can reopen at the chosen location without
  another translocation. The move leaves the bundle signature intact.
  [Learner checks](0243-the-mac-is-checked-as-a-learners-mac.md)
  verify the offer, move and restart.
- **Asked once**, as "Start Polyglotic with Windows?" is:
  a learner who says Not now still has the steps in the box and the help
  page, and isn't nagged at every start.
- **Before the first run**, because moving restarts the app: better before
  the learner answers anything.
- **Not taken:** quitting with only an explanation (leaves the work to the
  learner); moving silently (moves a file the
  learner didn't ask us to move).
- The [disk image](0313-mac-distribution-signing.md) now offers an
  Applications shortcut, but launching from the mounted image still
  leaves the app on a read-only volume. [Update recovery](../../src/polyglotic_desktop/main/releases_and_notices.py)
  can offer a move for a translocated copy. Otherwise show manual steps
  and open the containing folder.

## What would make us reverse it

- Velopack detecting translocation itself and moving the app (then this
  is redundant).
- A change to macOS that stops translocation for downloaded apps,
  or an installer that puts the app in Applications.
- Testers reporting that the move or the restart fails on their Macs.

## How we'd reverse it

Retire the [startup offer](../../src/polyglotic_desktop/main/releases_and_notices.py),
its UI, platform adapter and port together. Check how older settings
containing `applications_offered` load and save before dropping that field.
