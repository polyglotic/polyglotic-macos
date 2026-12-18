# 0313 Sign and notarise the Mac app learners download

- **Status:** Accepted in [Desktop #2207](https://github.com/polyglotic/polyglotic-desktop/pull/2207).
- **Date:** 2026-12-16
- **Affected repositories:** polyglotic-desktop and its polyglotic-macos copy.

## Situation

The [self-signed release](0196-the-mac-release-is-signed-with-our-own-certificate.md)
kept a stable identity across updates but required a Gatekeeper exception.
[Velopack](0202-the-mac-updates-itself-through-velopack.md) changes the bundle
after the build signs it. Checking the build alone misses the app in the zip.

## Decision

Use Developer ID Application for both distribution paths in the
[macOS workflow](../../.github/workflows/macos.yml). The job skips a
distribution request outside `main` in `polyglotic/polyglotic-macos`.
Both paths require a version, a matching signing identity and team, and
notarisation credentials in a temporary keychain.

- For a preview, select `keep_app` and `pack` with `release` off. Sign the
  isolated `io.polyglotic.desktop.preview` bundle and notarise it before
  creating the zip and a compressed (`UDZO`) disk image via
  [macos_dmg.sh](../../tools/package/macos_dmg.sh) alongside a `/Applications`
  symlink.
- For a release, select `release`. The [signing wrapper](../../tools/package/macos_codesign.sh)
  signs Velopack's additions and the final app with a timestamp and the
  hardened runtime. Only the app gets the [audio input entitlement](../../tools/package/macos.entitlements).
  Submit the final bundle to Apple and staple the ticket before Velopack
  archives it. After Velopack builds and checks the portable zip, `.nupkg` and
  feed, extract the final notarised `Polyglotic.app` (including `UpdateMac` and
  `sq.version`) to build, sign, notarise and staple `Polyglotic-<channel>.dmg`
  and record its checksum in `SHA256SUMS`.

Both `.dmg` images are signed with Developer ID Application and a timestamp
(without hardened-runtime flags or app entitlements on the image itself),
notarised, stapled, and checked with `codesign --verify --strict`,
`xcrun stapler validate`, and `spctl -a -t open --context context:primary-signature`.

[Verify](../../tools/package/macos_notary.sh) the extracted app's signature,
ticket and Gatekeeper acceptance. A missing distribution artifact fails the
job. Keep signer diagnostics out of public reports.
[Distribution tests](../../tests/tools/test_macos_distribution.py) exercise
these steps with stand-ins. The [learner checks](0243-the-mac-is-checked-as-a-learners-mac.md)
also require a Developer ID download to open normally.

## Why

Verifying the download catches packaging damage and missing tickets.
The [bundle checks](0186-the-mac-app-is-a-signed-bundle-proved-on-githubs-mac-by-hand.md)
can still use ad hoc signing without access to distribution credentials.

## Alternatives considered

Ad hoc signatures change with the build. The earlier self-signed
certificate solved that problem but could not satisfy the distribution
check. Signing only the original bundle leaves the updater outside its seal.

## Condition for revisiting

Revisit the wrapper if Velopack supports the same entitlements and
notarisation order directly, or changes how it invokes the signer.

## Cost of changing course

Replacing the wrapper requires checking both distribution paths and rehearsing an
update from the published build. Changing the designated requirement also
risks new permission prompts for every existing installation.
