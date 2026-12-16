# 0309 Build Windows packages automatically on version tags

- **Status:** accepted
- **Date:** 2026-12-16
- **Decided by:** the user, who requested tag builds and manual dispatch.

## Situation

[0021](0021-installer-built-on-main-not-pull-requests.md) ran the Windows
rehearsal on pushes to `main` that could change the installer. That rebuilt
the dictionaries, app and installers throughout development. Moving the
same work to every release branch commit would still repeat it before a tag.

## Decision

[Release](../../.github/workflows/release.yml) already builds once on a
`v*` tag. Keep that as the only automatic Windows packaging run.
[Package](../../.github/workflows/package.yml) remains available by hand
on any branch for a rehearsal against a local feed.

Before tagging, [the release check](../../tools/release_check.py) requires
a successful Package dispatch on `main` at the candidate or an ancestor
with unchanged build inputs. It compares those inputs directly, including
the shared build action, replacing the workflow path filter used by
[0050](0050-one-job-builds-and-publishes-a-release.md). Cutting release
notes alone can reuse a rehearsal because the checker verifies the notes
separately. A failed comparison requires a fresh rehearsal.

## When to revisit

If packaging failures repeatedly surface too late, restore a targeted
push trigger in Package and update the workflow and release checks together.
