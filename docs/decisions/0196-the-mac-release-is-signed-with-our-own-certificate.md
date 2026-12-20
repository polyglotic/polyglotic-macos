# 0196 Keep the Mac app's identity stable across updates

- **Status:** [0313](0313-mac-distribution-signing.md) replaced self-signing
  with Developer ID. [0202](0202-the-mac-updates-itself-through-velopack.md)
  replaced the plain zip. The identity check remains.
- **Date:** 2026-11-16

## Situation

An [ad hoc signature](0186-the-mac-app-is-a-signed-bundle-proved-on-githubs-mac-by-hand.md)
identifies a build by its hash. Each update can therefore cause new
microphone and system audio prompts and lose access to a Keychain item.
The original self-signed certificate (`Polyglotic Mac Signing`) kept a stable designated requirement
without a paid developer account. Gatekeeper still required Open Anyway.

## Decision

Keep the release identifier `io.polyglotic.desktop` and preserve the
bundle's designated requirement when repacking. Store
[verified updates](../../src/polyglotic_desktop/main/releases_and_notices.py)
outside the sealed bundle. [Check the extracted release](../../tools/package/macos_release.py)
against the build. Verifying the signature alone could pass with only
PyInstaller's ad hoc signature.

The [update rehearsal](../../tools/package/macos_update_from_release.sh)
compares the two designated requirements. A match passes. A difference
is inconclusive for an ad hoc candidate or the one-time move to Developer
ID (only the new requirement contains `anchor apple generic`). Other
changes fail. A surviving Keychain item cannot establish whether a
learner sees a permission prompt.

## When to revisit

A change of signing identity or bundle identifier requires testing the
upgrade path on a Mac with permissions already granted. Budget for
learners to grant them again if the requirement changes.
