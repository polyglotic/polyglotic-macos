# 0015 Take the release version from the tag and addresses from code

- **Status:** The stamp and reviewed defaults remain. [0224](0224-a-copy-from-source-tells-the-server-its-newest-release.md)
  changed the version reported to the server when running from source.
- **Date:** 2026-11-05

## Situation

The original package version, `0.0.0`, fell below the server minimum.
Updating `pyproject.toml` at build time would invalidate `uv.lock` and
break the locked build. The product domains were still undecided.

## Decision

[Stamp](../../tools/package/stamp.py) the packaged app with the tag's
version (`v0.1.0` becomes `0.1.0`), the target channel and the UTC build
time. The build checks `release.json` with both readers.

- [Connection metadata](../../src/polyglotic_desktop/connection/app.py)
  accepts a three-part numeric version and a known channel. Older stamps
  can omit the build time. A malformed version or channel logs an error
  and falls back to `0.0.0` on the supplied first channel.
- [Build identity](../../src/polyglotic_desktop/core/releases/identity.py)
  selects the release defaults for an absent stamp or omitted flavour.
  An unreadable stamp or invalid identity stops that selection. A broken
  preview must never silently adopt release credentials.

[Startup](../../src/polyglotic_desktop/main/cli.py) takes the selected
identity's server and update feed. The release defaults are
`https://api.polyglotic.io` and `https://updates.polyglotic.io/`.
Previews use the live server and rehearsals use loopback. Both use a
private update folder when present, otherwise the program directory.
Development runs can override the server with `--server`.

## Why

Deriving the version prevents a forgotten manual bump. Keeping release
addresses in code makes each change reviewable. The release stamp cannot
redirect the feed. [Identity tests](../../tests/tools/test_build_identity.py)
and [stamp tests](../../tests/tools/test_stamp.py) exercise these boundaries.

## When to revisit

If channels need different servers, change the identity and stamp
validation together. Check the selected endpoints and isolation of
each build before shipping.
