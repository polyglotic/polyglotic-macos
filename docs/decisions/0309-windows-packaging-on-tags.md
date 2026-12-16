# 0309 Build Windows packages automatically on version tags

- **Status:** accepted
- **Date:** 2026-12-16
- **Decided by:** the user, who requested tag builds and manual dispatch.

## Situation

On 2026-11-04 and 2026-11-05, installer rehearsals on pull requests
accounted for about 480 of the 1,650 minutes counted against the
Actions allowance. Moving them to relevant pushes to `main` still
rebuilt the dictionaries, app and installers throughout development.
A release branch would repeat that work before tagging.

## Decision

In the development repository, [Release](../../.github/workflows/release.yml)
builds Windows packages automatically only on `v*` tags. On any branch,
a manual [Package](../../.github/workflows/package.yml) run rehearses
the [build](0016-pyinstaller-one-folder-build.md) and
[feed checks](0020-feed-signed-as-served.md) against a local folder.

Packaging changes have broken the build before. Rehearse on the branch
before merging changes to `tools/package/`, the packaging workflow,
`pyproject.toml` or `uv.lock`. This catches failures before release day.
A branch run cannot satisfy the pre-tag check on `main`.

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
