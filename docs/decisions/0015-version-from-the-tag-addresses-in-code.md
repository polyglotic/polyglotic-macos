# 0015 Stamp packaged versions and keep release addresses in code

- **Status:** The stamp and reviewed addresses remain.
  [0224](0224-a-copy-from-source-tells-the-server-its-newest-release.md)
  changes the version a source copy sends to the server.
- **Date:** 2026-11-05
- **Decided by:** polyglotic-hq project 035 (D5)'s brief, from the user's
  release plan (ENGINEERING.md, "Releases", 2026-11-04) and project 032's
  checklist for D5 (item 1); the mechanism chosen by project 035 on
  2026-11-05. Claude reviews it with the pull request.

## Situation

The package metadata version `0.0.0` could not satisfy the server's
minimum version. Early builds used `.invalid` placeholders until the
release domains existed.

## Decision

[The packager](../../tools/package/build.py) stamps `release.json` with
a version, channel and UTC build time. For Windows releases the version
comes from a tag such as `v0.1.0`. For a Mac distribution run,
[the workflow](../../.github/workflows/macos.yml) forms the tag from
the supplied version. [The reader](../../src/polyglotic_desktop/connection/app.py)
also accepts old stamps without a build time.

An invalid stamp falls back to `0.0.0` on the platform's first channel.
Only a missing stamp enables the source version rule in 0224.
[App identity tests](../../tests/test_app_info.py) cover the distinction.

The [release identity](../../src/polyglotic_desktop/core/releases/identity.py)
defines `https://api.polyglotic.io` and `https://updates.polyglotic.io/`.
A preview uses the live server and dictionary packs but has separate
app data, credentials and update settings. A rehearsal uses loopback.
[Build tests](../../tests/tools/test_build_identity.py) check isolation.
Use `--server` to override the server during development.

## Why

Changing package metadata for each release would invalidate the locked
build. Keeping addresses in code makes every change reviewable. If the
release ever needs channel-specific servers, update the stamp writer and
reader together and test the defaults with older stamps.
