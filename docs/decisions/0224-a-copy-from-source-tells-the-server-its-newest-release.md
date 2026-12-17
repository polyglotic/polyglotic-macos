# 0224 A copy run from source tells the server the newest release its notes name

- **Status:** accepted
- **Date:** 2026-11-18
- **Decided by:** polyglotic-hq project 483 ("make sure the open source
  version connects to the server", the user, 2026-11-18); Claude reviews
  it with the pull request. Amends the source version rule in
  [0015](0015-version-from-the-tag-addresses-in-code.md).

## Situation

On 2026-11-18, the server replied `update_required` to version `0.0.0`
on the Windows and Mac alpha channels. A copy run from source could
sign in but never caption, and could not update itself.

## Decision

- **A copy run from source tells the server the newest release its
  `RELEASE-NOTES.md` names** (`## 0.1.7 - 2026-11-17` -> `0.1.7`), on its
  OS's first channel - in `hello`, at sign-in, in feedback and problem
  reports (`AppInfo.this_app`, `connection.app.source_version`, the
  domain rule in `core.releases.notes.newest_released`). With no notes, or
  none released, it stays `0.0.0`.
- **Local identity:** `this_release()` still reports `0.0.0` for a source
  copy. A valid stamp takes priority. An invalid stamp also yields
  `0.0.0`, even if the notes name a newer version.
- **No server change:** the minimum stays the server's lever. When it rises
  past the newest release a copy's notes name, that copy is refused until
  it's brought up to date - the same as an installed app that hasn't
  updated.

Tests: `tests/test_app_info.py` (the notes' newest release from source, a
stamp wins, a broken stamp is `0.0.0`, this repo from source tells a
released version) and `tests/releases/test_notes.py`.

## Why

- **The question the minimum asks is "does this app speak what I need?"**
  Code holding a release's changes speaks at least what that release does.
  `0.0.0` said "older than every release", which a copy of main never is.
- **RELEASE-NOTES.md is already kept at every release** (the notes cut), is
  in every clone - the private repo and the public copy alike - and needs
  no development history in a source snapshot. Nothing new to keep in
  step.
- **Not taken:**
  - _A version file written by the public copy's script_ - only the public
    copy would have it, a stamp in the source tree would make the copy a
    "release" to the app (packs, what's new) and break the tests that
    expect none, and it's one more step to forget.
  - _A `dev` channel the server accepts at any version_ - a protocol change
    (the server's `hello` refuses a channel it doesn't know), a server
    deploy first, and a way round the minimum for anyone who says it.
  - _A minimum of `0.0.0` on the live server_ - would let every old
    installed app in too.

## What would make us reverse it

- The server needs to tell source builds from releases (their numbers, a
  fault only source builds have): then `hello` gains an optional field
  saying so (a protocol addition, server first) - the version stays.
- A copy from source that is older than its notes say (notes edited by
  hand ahead of the code).

## How we'd reverse it

`AppInfo.this_app` goes back to `this_release().version`, and its tests and
`test_sign_in`'s expectation back to `0.0.0`: under an hour.
