# 0309 Build Windows packages automatically on version tags

- **Status:** accepted
- **Date:** 2026-12-16
- **Replaces:** packaging trigger and push-filter rules in [0018](0018-release-workflow.md) and [0050](0050-one-job-builds-and-publishes-a-release.md)

## Situation

Windows packaging used about 480 of Desktop's 1,650 counted Actions minutes
on 2026-11-04 and 2026-11-05. Moving rehearsals from every relevant pull
request push to `main` still rebuilt dictionaries, app and installers
throughout development. Doing this on every release branch commit would
repeat the same work before a tag.

## Decision

[Release](../../.github/workflows/release.yml) already builds once on a
`v*` tag. Keep that as the only automatic Windows packaging run.
[Package](../../.github/workflows/package.yml) remains available by hand
on any branch. It rehearses the [build](0016-pyinstaller-one-folder-build.md)
and [signed feed](0020-feed-signed-as-served.md) locally before publication.
A newer rehearsal on the same branch cancels the previous one. Releases
run separately so a rehearsal cannot interrupt publication.

Packaging changes have broken builds in the past. Before merging a pull
request that changes `tools/package/`, the Package workflow, `pyproject.toml`
or `uv.lock`, run a manual build on its branch. This can catch failures
while there is still a single change to investigate.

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
