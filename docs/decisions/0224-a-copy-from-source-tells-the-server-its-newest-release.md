# 0224 Report the newest release in the notes when running from source

- **Status:** Changes the server-facing version for unstamped copies.
  [0015](0015-version-from-the-tag-addresses-in-code.md) still governs
  the local version, build stamp and server defaults.
- **Date:** 2026-11-18

## Situation

On 2026-11-18 the server answered `hello` at `0.0.0` on both
`win-x64-alpha` and `macos-arm64-alpha` with `update_required` and a
minimum of `0.1.0`. A developer running current source could sign in
but could never caption. An unstamped copy cannot update itself.

## Decision

Only when `release.json` is absent, [AppInfo.this_app](../../src/polyglotic_desktop/connection/app.py)
reports the [highest released version](../../src/polyglotic_desktop/core/releases/notes.py)
in [the notes](../../RELEASE-NOTES.md) on the platform's first channel.
Unreleased changes do not count. Missing notes or no released section
give `0.0.0`. The local `this_release()` version stays `0.0.0`.

A present stamp always takes precedence. Even if the version reader
falls back to `0.0.0`, it never consults the notes. See the
[app identity tests](../../tests/test_app_info.py) and
[release notes tests](../../tests/releases/test_notes.py).

## Why

The notes travel with the code, including snapshots without Git history.
A generated stamp would make source look installed to local consumers.
A special development channel would require a protocol change. Lowering
the server minimum would admit outdated installations too.

## When to revisit

Revisit this if the notes get ahead of the code or the server needs
to distinguish source builds. Add a separate protocol field on the
server first in the latter case. Reverting the version rule would
require updating the sign-in tests and would again block source copies
whenever the minimum exceeds `0.0.0`.
