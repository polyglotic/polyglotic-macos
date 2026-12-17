# 0310 Check each pull request for a direct merge to main

- **Status:** accepted
- **Date:** 2026-12-16
- **Decided by:** the user, confirming the switch to trunk-based development.

## Situation

On 2026-11-15 the Windows suite and UI lab used 1,642 runner-minutes
on two runners. Median queue times reached 22–26 minutes. A replay of
that day estimated 633 runner-minutes with batching, at the cost of
having to isolate the change behind each failure. A separate integration
branch also left dictionary changes without a pack build before merge.

When the Linux runner hit its memory limit, checks moved to a public
copy. That copy lacked the release tags needed for schema tests. On
2026-12-10 the development repository resumed running the [Linux suite](../../tools/linux_ci.py)
directly on private runners. The public test copy is archived.

## Decision

These workflows describe the development repository. In this snapshot
use the [local checks](../../AGENTS.md#checks). [0025](0025-ci-on-self-hosted-runners.md)
covers runner isolation and [0232](0232-checks-on-windows-run-on-any-runner-labelled-checks.md)
covers Windows job routing.

Review and check each pull request at its own head before merging
directly to `main`. Keep both [Linux jobs](../../.github/workflows/ci.yml)
and the separate secret scan for eligible changes. Use the existing path
filters to select [Windows checks](../../.github/workflows/windows-parts.yml),
[dependency smoke tests](../../.github/workflows/windows-dependencies.yml)
and [dictionary packs](../../.github/workflows/dictionary-packs.yml).
A Windows wheel can fail to load even when the same dependency passes
on Linux. Pack inputs include the dependency lockfile. Drafts, forks
and lower branches marked `stacked` stay out of those jobs.

The full Windows suite and UI lab also run on the three-hour schedule
when `main` changes, on version tags and on demand. Linux timing tests
run nightly, on version tags, on pull requests targeting `release/*` and
on demand. Weekly and manual pack builds still check pinned sources.

## When to revisit

If relevant changes repeatedly escape a check, extend its path filter
and update the workflow tests with the missed case.
