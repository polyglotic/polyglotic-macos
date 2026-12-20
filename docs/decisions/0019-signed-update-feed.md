# 0019 Verify the signed update feed before Velopack reads it

- **Status:** Enabled in 0.1.1. [0020](0020-feed-signed-as-served.md)
  determines what to sign and when. [0316](0316-clean-quit-updates.md)
  covers package selection and installation.
- **Date:** 2026-11-05

## Situation

The installer checks a package against the feed. A matching hash by
itself says nothing about who published the feed. Signing the Windows
executable would still leave the feed unchecked.

## Decision

- Windows CI signs the channel and served feed using `FEED_SIGNING_KEY` from
  the release environment. Publish the detached signature alongside
  the feed. The first signed feed had to precede the first app that
  required one so older installations could still update.
- [Build identities](../../src/polyglotic_desktop/core/releases/identity.py)
  carry public keys. A server flag cannot disable verification.
  [Use the verifier](../../src/polyglotic_desktop/main/releases_and_notices.py)
  for the built-in release feed. Local rehearsal folders exercise
  installation separately from HTTPS feed verification.
- [Verify](../../src/polyglotic_desktop/adapters/signed_feed.py) the feed
  before exposing it to Velopack in a local folder. Accept plain package
  names and check size and SHA-256 against signed metadata. Refuse an
  untrusted feed or package and leave the installed app running.
- **Key change:** two public keys may be built in; a release adds the new
  one, the workflow then signs with the new key, a later release drops the
  old one.
- **Library:** PyNaCl 1.6.2 (Apache-2.0; libsodium inside, ISC) for
  Ed25519 - not our own crypto. Chosen over `cryptography` 50.0.2 by size:
  measured 2026-11-05, `cryptography` added 9.9MB on disk and 3.6MB to the
  download (81.1MB zipped, over the 80MB budget); PyNaCl's wheel is
  0.24MB. `--check-install` verifies RFC 8032's first test vector, so a
  build whose libsodium doesn't load fails.

## Why

- Feed verification and executable signing serve different purposes.
  The former also works on systems without Windows code signing.
- **Alternatives not taken:** TUF (python-tuf) - complete (rollback,
  freeze, key thresholds) but heavy for one publisher; minisign or
  signify - the same Ed25519 idea with another file format and a tool to
  ship.

## What would make us reverse it

- A second publisher, or keys held offline: TUF's roles and thresholds.
- Velopack gaining its own feed signatures: use them instead.
- Revisit freshness controls if [channel switches](0017-updates-through-velopack.md)
  become routine. Signed feeds have no expiry or counter. Ordinary checks
  require a newer release, but switching can legitimately install an older
  one. The [manual feed check](0311-run-extra-checks-on-demand.md)
  compares published files to release records only when someone runs it.

## How we'd reverse it

A different signature format requires a staged rollout so installed
copies can still verify the next release. Keep signing the old format
until those copies can read its replacement.
