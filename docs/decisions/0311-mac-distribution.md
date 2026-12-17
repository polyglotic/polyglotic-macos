# 0311 Sign and notarise Mac releases and isolated previews

- **Status:** in use in this snapshot
- **Date:** 2026-12-17 (documented)
- **Decided by:** no individual approval is recorded here. The [macOS workflow](../../.github/workflows/macos.yml)
  implements this policy in the source snapshot.
- **Affected repositories:** `polyglotic-macos`, including the package builder, Velopack wrapper and download checks

## Situation

[0186](0186-the-mac-app-is-a-signed-bundle-proved-on-githubs-mac-by-hand.md)
defines the app bundle. Ad hoc signatures change with the build. The
self-signed certificate in [0196](0196-the-mac-release-is-signed-with-our-own-certificate.md)
gave builds a stable identity but left downloaded apps without Gatekeeper
approval. Keep the identity check and replace self-signing for distribution.

## Decision

Maintainers dispatch the macOS workflow on this repository's `main`
with a numeric `X.Y.Z` version for either distribution path. Both require
Developer ID Application signing, hardened runtime, an Apple timestamp
and notarisation. Ordinary pack checks can still sign ad hoc.

- For an isolated preview, enable `keep_app` and `pack`. Leave `release`
  off. The preview identifier is `io.polyglotic.desktop.preview`.
  The workflow staples the preview before zipping and checks the unpacked
  app again.
- For a release, enable `release` and leave `keep_app` off. Velopack
  changes the bundle in [0202](0202-the-mac-updates-itself-through-velopack.md).
  The [signing wrapper](../../tools/package/macos_codesign.sh) signs the
  final bundle and invokes [notarisation](../../tools/package/macos_notary.sh)
  before Velopack writes the archives. The [release check](../../tools/package/macos_release.py)
  validates the portable zip's app against the build and checks the
  stapled ticket and Gatekeeper verdict.

The workflow keeps successful distribution artifacts for one day.
Publication is separate. [0243](0243-the-mac-is-checked-as-a-learners-mac.md)
covers the optional learner checks. [Distribution tests](../../tests/tools/test_macos_distribution.py)
check the workflow and packaging rules.

## Why

Signing credentials belong only in the trusted job. A separate preview
identifier lets a test build coexist with the installed app. The final
archive must contain the same signed app that passed verification.

## Alternatives considered

An ordinary ad hoc build tests the bundle layout but cannot prove that a
download will pass Gatekeeper. Notarising only the initial build leaves
the files Velopack adds outside that verification.

## Condition for revisiting

Recheck the signing order if Velopack changes when it modifies the bundle,
or a downloaded build fails verification after the workflow passes.

## Cost of changing course

Changing the signing identity can require renewed permissions. A different
packager would require coordinated changes to signing, ticket validation
and both archive checks, followed by an install and update rehearsal.
