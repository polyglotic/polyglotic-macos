# 0196 Preserve Mac app identity when packaging updates

- **Status:** [0202](0202-the-mac-updates-itself-through-velopack.md)
  replaced the plain zip. [0311](0311-mac-distribution.md) replaced the
  self-signed distribution certificate. Keep the identity check.
- **Date:** 2026-11-16
- **Decided by:** the user, 2026-11-16 ~23:00 ("a self-signed certificate
  so permissions carry over between versions"; polyglotic-hq 422). Claude
  made the certificate at 23:01.

## Situation

The original [Mac bundle](0186-the-mac-app-is-a-signed-bundle-proved-on-githubs-mac-by-hand.md)
was signed ad hoc. Its designated requirement depended on the code hash,
which changes on every build. macOS uses the requirement for permissions
and Keychain access. Project 422 introduced a self-signed certificate
to keep it stable before Developer ID was available. Those early downloads
still needed explicit approval to open.

## Decision

Preserve the designated requirement when packing a certificate-signed
app. [The release checker](../../tools/package/macos_release.py) compares
the app extracted from the portable zip with the build. The
[update rehearsal](../../tools/package/macos_update_rehearsal.sh) checks
the updated app. Verification of an ad hoc signature only demonstrates
integrity for that build.

## When to revisit

A change in signing identity or bundle identifier can require renewed
permission grants. Check the transition on a real Mac before relying on
existing grants. A matching requirement in the package test alone does
not prove that a learner's permissions survived the update.
