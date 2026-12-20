# 0316 Apply downloaded releases on a clean quit

- **Status:** Implemented
- **Date:** 2026-12-19
- **Affected repository:** polyglotic-desktop

## Situation

[0017](0017-updates-through-velopack.md) left ordinary upgrades to the
next launch on Windows and macOS. This could interrupt startup with
another restart. A user who dismissed the [Home offer](0090-a-downloaded-update-is-offered-with-restart-now.md)
and kept the app in the tray could miss even a newer release.

## Decision

- [Enable apply on quit](../../src/polyglotic_desktop/main/boot.py)
  for installed Velopack copies, including the [Linux AppImage](0259-linux-is-one-appimage-updated-per-user-at-exit.md).
  Quit installs a completed download after the process exits, without
  relaunching. Restart now requests a relaunch. If a language change
  also needs a restart, [let the updater](../../src/polyglotic_desktop/startup_updates.py)
  do it once. The [Store](0056-the-store-gets-the-same-build-as-an-msix.md)
  updates its own copy. A source checkout has no installation to replace.
- **Later** hides the Home card for a ready or metered update for
  24 hours within this run. A strictly newer version can return it
  sooner. Keep a ready update accessible from the tray. Dismissal
  neither cancels installation on quit nor interrupts a call.
- Use full packages by default for the [signed feed](0019-signed-update-feed.md).
  [Signed deltas](../../src/polyglotic_desktop/adapters/signed_feed.py)
  are implemented but disabled. The [rehearsal](../../tests/test_release_rehearsal.py)
  enables them to check the smaller download and fallback to a verified
  full package when a delta is unavailable.

## Alternatives and cost of revisiting

Installing on a timer could interrupt speech. Waiting for the next
launch avoided racing a quick reopen, but delayed installation.
If a fast relaunch causes problems, retest [shutdown and restart](../../tests/ui/test_main_updates.py)
on installed copies before changing policy. Linux still needs access
to its per-user package directory. Enabling deltas adds another path
to rehearse, including metered size estimates and fallback.
