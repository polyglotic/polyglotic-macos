# 0202 Update the Mac app through Velopack and the signed feed

- **Status:** The portable zip replaces the standalone download in
  [0196](0196-the-mac-release-is-signed-with-our-own-certificate.md).
  [0313](0313-mac-distribution-signing.md) added the notarised disk image alongside the zip.
- **Date:** 2026-11-16

## Situation

The first Mac zip required a manual download for every update. Velopack
already supplied the Windows updater and could pack Mac apps on a Mac.
The app could reuse the [feed verification](0019-signed-update-feed.md)
and public keys on both platforms.

## Decision

- [Pack](../../tools/package/pack.sh) the release app on a Mac. The
  portable zip includes `UpdateMac` and `sq.version` so the first install
  can update itself. Use full packages for subsequent updates. A `.pkg`
  would need a separate installer certificate.
- Adding the updater breaks the original seal. Sign the additions and
  bundle before archiving. [Check](../../tools/package/macos_release.py)
  the app in the zip against the built app and the full package's size
  and SHA-256 against the feed.
- The [workflow](../../.github/workflows/macos.yml) keeps the release set
  including the unsigned feed and `SHA256SUMS` for one day. Keep the feed
  signing key off the Mac runner. Publication is separate. Check the
  digests and sign the feed with the same key as Windows. Publish the
  full package and downloads before the signature and feed.
- With `pack` or `release` selected and `keep_app` off, `updates` runs a
  [local rehearsal](../../tools/package/macos_update_rehearsal.sh) from
  0.0.1 to 0.0.2. The installed copy must find, download and apply the
  update on restart and still verify. This exercises the updater. A
  folder feed skips the network signature check. [0316](0316-clean-quit-updates.md)
  covers normal installation on quit.

## Why

Sparkle would add an updater, feed format, signing scheme and Objective-C
integration. Rewriting a signed package after packing would invalidate its
digest. Inserting the updater before packing would couple the build to
Velopack's private layout.

## When to revisit

Check the [move to Applications](0205-a-translocated-mac-app-moves-itself-to-applications.md)
and update on a tester's Mac if permissions prevent replacement. Going
back to plain zips would strand installed copies on manual downloads.
