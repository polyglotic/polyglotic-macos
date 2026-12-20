# 0017 Keep update policy in core and Velopack behind a port

- **Status:** The adapter and channel rules remain. [0090](0090-a-downloaded-update-is-offered-with-restart-now.md)
  added the restart offer. [0316](0316-clean-quit-updates.md) replaced
  routine installation at next start.
- **Date:** 2026-11-05

## Situation

An app left running for days must learn about new releases. A broken
release also needs a chance to update before the interface starts.
Velopack provides installer hooks and an update manager, but the server
decides which channel to follow and whether a version can still connect.

## Decision

- Run [installer hooks](../../src/polyglotic_desktop/main/boot.py) early.
  They can still apply a pending newer release on Windows and macOS.
- Keep [policy](../../src/polyglotic_desktop/core/releases/updates.py)
  behind a testable boundary. Only follow a different `welcome.channel`
  for a known channel with the same platform and processor. Allow a
  downgrade only on that switch. [Promotion](0044-one-build-per-tag-promoted-not-rebuilt.md)
  stamps each package with the installer's channel.
- [BackgroundUpdates](../../src/polyglotic_desktop/startup_updates.py)
  serialises checks and reports failures without stopping the app.
  Check at startup and hourly. The original six-hour interval kept
  testers waiting even though checks read only the small feed index.
- On a [metered connection](0122-dictionary-packs-arrive-by-a-signed-list.md)
  hold the download. Offer its size and **Download anyway**. An
  unmetered check can proceed without approval. The installer cannot
  pause a download, so ask before fetching even the verified package.
  A rehearsal caught an earlier check downloading the whole package
  before the learner could decide.
- On `update_required`, try to download and restart immediately even
  when metered. The server already refuses captions on this version.

## Why and cost of changing course

The [Updater port](../../src/polyglotic_desktop/ports/updates.py) lets
[tests](../../tests/releases/test_updates.py) exercise the policy without
an install. Replacing the installer requires a new
[adapter](../../src/polyglotic_desktop/adapters/velopack_updates.py)
and packing step. A change to rollout rules alone can retain both.
The [signed feed](0019-signed-update-feed.md) supplies the trust that
an installer checking hashes against an arbitrary index cannot.
