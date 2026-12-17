# 0243 Check the Mac app in a learner's environment

- **Status:** The learner checks are opt-in. [0311](0311-mac-distribution.md)
  changes the expected Gatekeeper result for distribution builds.
- **Date:** 2026-11-20
- **Decided by:** Claude (polyglotic-hq 523), from the user's request of
  2026-11-18 ~22:10: "try to make more foolproof ways of testing mac to
  minimise human tester failure loop."

## Situation

Two Mac failures reached people on 2026-11-18 although every macOS job had
passed. Sign-in failed on every learner's Mac (polyglotic-hq 512): GitHub's
Mac has python.org's Python, whose own root list the packed app read, and a
learner's Mac doesn't. A caption window couldn't be resized and its settings
opened behind it (515): the job never moved a real mouse with another app in
front. The checks proved the app on a developer's machine, not on the Mac a
learner has. And 17 of the Mac's own tests failed for wording, so a red
suite told nothing.

The original hosted-runner decision was #190.

## Decision

Maintainers can select `learner` in the [manual Mac workflow](../../.github/workflows/macos.yml).
It defaults off. Restrict these checks to disposable hosted Macs. The
[learner probe](../../tools/macos_learner_checks.py) moves developer tools
aside and removes installed copies to simulate a fresh download.

- The [settings sweep](../../tools/macos_sweep_evidence.py) uses the source
  app. To check a packed download and an [update from a published release](../../tools/package/macos_update_from_release.sh),
  also select `pack` or `release` and leave `keep_app` off. The release path
  uses its portable zip.
- A Developer ID download must pass Gatekeeper and open normally. The
  probe can simulate Open Anyway only for a non-Developer ID build.
  Keep the translocation and [move to Applications](0205-a-translocated-mac-app-moves-itself-to-applications.md)
  checks separate from signature verification.
- `parity` checks OS interactions. `updates` rehearses two versions from a
  local feed. Both are separate inputs. See the [Mac evidence guide](../macos.md)
  for the full list, including what still needs a person.

## Why

The hosted Mac has development tools and account state a learner may
lack. Pinning uv's own Python and temporarily hiding installed tools
exposes accidental dependencies without a custom image. A fresh user
can check installation and secure connections without a GUI session.
These checks complement [Mac trust roots](0236-a-mac-trusts-the-roots-macos-ships.md).

## When to revisit

If a failure escapes, reproduce it against the downloaded artifact.
A new Mac image or signing model requires repeating the download, launch
and update checks. A skipped check or unknown measurement leaves that
behavior unverified.
