# 0186 The Mac app is a signed bundle, proved on GitHub's Mac by hand

- **Status:** The bundle and manual workflow remain. See [0196](0196-the-mac-release-is-signed-with-our-own-certificate.md)
  for stable identity and [0311](0311-mac-distribution.md) for distribution.
- **Date:** 2026-11-16
- **Decided by:** Claude, within the user's "the Mac now" (2026-11-16,
  polyglotic-hq topic #10, 408's report, project 410). The bundle
  identifier and the permission prompts' wording were drafts pending
  user approval. The first run awaited a decision on
  macOS minutes (polyglotic-hq DECISIONS #190).

## Situation

The app was packed for Windows only: one PyInstaller folder, files the
build adds (dictionaries, notices, release notes, licences) beside
`Polyglotic.exe`. A Mac app is an app bundle with an Info.plist; macOS
ends an app that touches the microphone or a Core Audio tap without a
sentence saying why; `Contents/MacOS` may hold only code, since the
bundle's signature seals everything else; and Apple silicon needs every
binary signed. Nothing checked any of it on a Mac.

## Decision

- **The bundle:** the spec makes `Polyglotic.app` on macOS (Apple silicon
  only: onnxruntime has no Intel-Mac wheel), with Qt's cocoa plugin kept.
  Its Info.plist comes from `tools/package/build.py`'s `info_plist`:
  identifier `io.polyglotic.desktop`, minimum macOS 14.2 (Core Audio's
  process taps), `NSMicrophoneUsageDescription` and
  `NSAudioCaptureUsageDescription`.
- **The build's files go in `Contents/Resources`** (`build.Layout`), and
  the packed app finds them through `main.beside_the_app`, which knows
  both layouts from where the program is.
- **Signing:** [the build](../../tools/package/build.py) signs an ordinary
  package ad hoc without a certificate. Distribution uses [0311](0311-mac-distribution.md).
- **Proved on GitHub's macOS machine, by hand only:** `.github/workflows/macos.yml`
  (`workflow_dispatch`): the tests, mypy as macOS sees the code, the
  import rule, the app's tour on real windows (`tools/app_tour.py`), the
  packed app's `--check-install`, and what the machine allows for capture
  (`tools/macos_measure.py`). Enforced by `tests/test_workflows.py`.

## Why

- The identifier is what macOS keeps a learner's permissions under, so it
  has to be chosen once, before a tester grants one; the domain's reverse
  (`io.polyglotic`) is Apple's convention.
- Resources, not beside the program: a data file in `Contents/MacOS`
  breaks the signature's seal, and Apple's guidance puts data in Resources.
  Finding it from the program's own path keeps the rule in one function
  with no OS check.
- Ad hoc signing lets the job test packaging without release credentials.
  The original cost estimate (projects 408 and 171) motivated manual
  dispatch for hosted Mac runs.

## When to revisit

A dedicated Mac runner could change when to run the checks. A change to
the identifier affects permission continuity and needs a migration test.
