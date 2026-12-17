# 0281 Check the Linux release on the packed AppImage

- **Status:** Accepted. Direct dispatch in this repository replaced the
  [public copy](0311-run-extra-checks-on-demand.md) on 2026-12-10.
- **Date:** 2026-11-20

## Situation

The original Linux tours ran from source. Only the installation and
update checks started the [AppImage](0259-linux-is-one-appimage-updated-per-user-at-exit.md).
Source tests missed failures caused by the packaged libraries, including
a missing `libxcb-cursor`, the loader's library path reaching a browser
and missing Qt platform themes.

## Decision

The release script dispatches the [Linux release check](../../.github/workflows/linux-release.yml)
on the release ref with the version and channel. The jobs run on GitHub's
hosted Ubuntu runners. A failed check stops publication.

- [Build once](../../tools/package/linux_build.sh) in Ubuntu 22.04 and pack
  both 0.0.1 and the release version. Use the release AppImage for linkage
  checks and desktop tours. Rehearse updates against the exact feed in the
  [publication files](../../tools/package/linux_publish_set.py). The build
  reads the public feed but never signs or publishes it.
- Check linkage and startup on Ubuntu 24.04, Ubuntu 26.04 and Fedora 45.
  Exercise updates at exit, a second user, a read-only location and
  Fedora's FUSE 3 without FUSE 2.
- Exercise the sound server and locked and unlocked keyrings from source.
  [Tour the packed app](../../tools/linux_packed_tour.py) on Ubuntu GNOME
  with and without AppIndicator, Fedora GNOME, KDE Plasma 6 and Xfce
  without a keyring. Use a stand-in server over TLS. Inspect what it hears
  and what the desktop shows, including the caption window over a full-screen
  app, the tray menu over D-Bus and the portal's file chooser. This checks
  the learner's view without adding test hooks to the app.
- The [verdict](../../tools/linux_release_verdict.py) combines linkage,
  startup, capture, windows, keyring, update and Fedora results with desktop
  behaviour. [Missing evidence fails the check](../../tests/tools/test_linux_release_check.py).

## When to revisit

If a real desktop exposes failures the tours miss, update the scenarios.
A distribution that packages the app separately needs its own checks
against the package it ships.
