# 0310 Check each pull request for a direct merge to main

- **Status:** accepted
- **Date:** 2026-12-16
- **Decided by:** the user, confirming the switch to trunk-based development.
- **Replaces:** [0167](0167-batched-windows-checks.md)

## Situation

Changes now land individually on `main`. Requiring a separate integration
branch to trigger checks left dictionary changes without a pack build
before merge.

## Decision

Review and check each pull request at its own head. Keep both Linux jobs
and the separate secret scan for eligible changes. Use the existing path
filters to select [Windows checks](../../.github/workflows/windows-parts.yml),
[dependency smoke tests](../../.github/workflows/windows-dependencies.yml)
and [dictionary packs](../../.github/workflows/dictionary-packs.yml).
Pack inputs include the dependency lockfile. Drafts, forks and lower
branches marked `stacked` stay out of those jobs.

The full Windows suite and UI lab also run on the three-hour schedule
when `main` changes, on version tags and on demand. Linux timing tests
run nightly, on version tags, on pull requests targeting `release/*` and
on demand. Weekly and manual pack builds still check pinned sources.

## When to revisit

If relevant changes repeatedly escape a check, extend its path filter
and update the workflow tests with the missed case.
