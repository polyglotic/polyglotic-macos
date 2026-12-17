# 0186 Build a signed Mac app bundle and check it on demand

- **Status:** The bundle layout and manual checks remain. See [0196](0196-the-mac-release-is-signed-with-our-own-certificate.md)
  for identity across updates and [0313](0313-mac-distribution-signing.md)
  for distribution signing.
- **Date:** 2026-11-16

## Situation

Windows could keep dictionaries, notices and licences beside the
executable. The Mac bundle reserves `Contents/MacOS` for code. Its
signature seals the resources and macOS needs a reason for microphone
and system audio access before capture starts.

## Decision

[Build](../../tools/package/build.py) `Polyglotic.app` for Apple silicon
with Qt's Cocoa plugin. Core Audio process taps require macOS 14.2.
Keep the minimum version, the bundle identifier for the chosen build
and both usage descriptions in `Info.plist`. The [Intel investigation](../macos.md#intel-macs)
records the missing onnxruntime wheel.

Put data in `Contents/Resources` before signing. [Locate it](../../src/polyglotic_desktop/main/cli.py)
relative to the executable so callers can share one lookup across
layouts. Use ad hoc signing for a check build. Validate the sealed bundle
and run `--check-install`. [Capture](0188-the-packed-mac-app-tries-its-capture-on-githubs-mac.md)
needs a separate check.

Dispatch [macOS qualification](../../.github/workflows/macos.yml) with
explicit user approval. Select only the required checks because hosted
Mac minutes are metered. The original estimate in 2026 was US$840 a
month for running the job on every pull request. [Workflow tests](../../tests/test_workflows.py)
guard manual dispatch.

## When to revisit

A dedicated Mac runner could make routine checks affordable. A new
architecture also needs compatible wheels, a matching package layout
and an update channel.
