# 0188 The packed Mac app tries its capture on GitHub's Mac, never on Windows

- **Status:** accepted
- **Date:** 2026-11-16

## Situation

[Mac capture](0187-mac-capture-through-catap-taps-and-portaudio.md) loads two native libraries from beside its packages'
code: catap's `libcatap_coreaudio.dylib` and sounddevice's PortAudio. No
PyInstaller hook collected catap's, so the packed `Polyglotic.app` would
have started, passed `--check-install` (which captures nothing) and then
heard nothing. The ten checks also needed a Mac, and nothing ran them.

## Decision

- **The bundle carries both libraries:** the spec collects catap's
  (`collect_dynamic_libs("catap")`), sounddevice's hook collects
  PortAudio's, and the spec drops the Windows PortAudio DLLs that come in
  the same macOS wheel. `build.MACOS.parts` lists both, so a build without
  them fails with "missing: ...". PortAudio's licence text, which the
  wheel doesn't carry, ships in `licenses/PortAudio/LICENSE.txt`.
- The [capture diagnostic](../../src/polyglotic_desktop/main/diagnostics.py)
  (`--check-capture REPORT`) listens to the system and default microphone
  for five seconds each. It reports counts, duration, peaks and errors
  without writing audio. It refuses to run on Windows to protect host audio.
- Select `capture` in the [Mac workflow](../../.github/workflows/macos.yml).
  The [checks](../../tools/macos_capture_checks.py) use BlackHole and
  the app's own FLEURS recording. Include `pack` or `release` to exercise
  the bundled app. The separate `measure` step is optional. A definite
  failure fails the job. An unknown result means the runner could not
  establish the outcome.

## Why

- Only a capture inside the bundle shows that the libraries load from
  where PyInstaller put them, with the bundle's signature and paths.
  Keep `--check-install` independent so installation checks never
  capture audio.
- A refusal inside the app itself is a stronger guard than relying on
  nobody running the mode on the user's PC.

## What would make us reverse it

- A Mac of our own, or a tester's, where the packed app is tried by hand.
- Velopack's macOS package bringing an install check of its own that
  captures.

## How we'd reverse it

Delete `check_capture`, its `_Heard`, the flag and the `packed` step of
`tools/macos_capture_checks.py`. The libraries stay in `MACOS.parts`.
