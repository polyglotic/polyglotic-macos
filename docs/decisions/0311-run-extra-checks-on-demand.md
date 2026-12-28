# 0311 Run extra checks on demand

- **Status:** accepted, refined by [0312](0312-focus-desktop-checks.md) and [0317](0317-dictionary-releases-and-synthetic-pr-ci.md) (dictionary pack PR triggers replaced by manual dispatch)
- **Date:** 2026-12-16
- **Replaces:** the daily feed check in [0018](0018-release-workflow.md)

## Situation

On 2026-11-15, running Windows checks and the UI lab on each push used
1,642 runner-minutes across two Windows runners. Batching saved runs
but made failures harder to trace. Requiring an integration branch
also left individual dictionary changes without a pack build before merge.

A push to `main` could cancel a Windows run on the same branch, then skip
Windows itself. Cancelling a secret scan also dropped a range of commits
because each push scans only its own range. A timer cannot tell which
commit needs extra checks before release.

## Decision

These CI triggers apply to the development repository. The macOS
snapshot enables only [macOS qualification](../../.github/workflows/macos.yml)
on demand and Dependabot workflows.

Review each pull request at its own head and merge directly into `main`.
Keep both Linux checks and Secrets for eligible changes. Supersede older
checks on the same pull request and ordinary CI pushes on `main`. Keep
each push's secret scan and each full qualification run independent.

Run [Linux CI](../../tools/linux_ci.py) directly on the private
`sola-linux-lg` pool, replacing [the original Linux runner](0025-ci-on-self-hosted-runners.md).
The former public test copy worked around a 3.8 GB
runner memory limit but lacked the private release tags needed by
[schema tests](../../tests/test_schema_versions.py). It was retired on
2026-12-10. The checkout now includes history. The
[source tours](0258-linux-is-an-x11-app-with-override-redirect-windows-libpulse-and-the-secret-service.md)
and [AppImage checks](0281-linux-is-released-on-the-packed-appimage-checked-without-a-person.md)
also run from this repository, on hosted Ubuntu runners.

Use [CI](../../.github/workflows/ci.yml) on demand and on `v*` tags for
full Linux and Windows coverage. Linux timing tests also run on pull
requests targeting `release/*`. Keep the [pre-tag checks](../../tools/release_check.py)
for manual CI and [Windows package](../../.github/workflows/package.yml).

[Windows CI](../../.github/workflows/windows.yml) also runs on changes
to Windows CI machinery and by hand. Keep the [runner labels](0232-checks-on-windows-run-on-any-runner-labelled-checks.md)
and [timing comparisons](0136-a-pull-request-over-budget-is-judged-beside-mains-record.md). Check the locked environment and
native imports before the full suite. Dependency changes alone no longer
start Windows. Linux can pass even when a Windows wheel fails to load.
Dispatch Windows to check a wheel before merging if needed.

Keep the existing pull request filters for the
[dependency audit](../../.github/workflows/audit.yml) and
[dictionary packs](../../.github/workflows/dictionary-packs.yml),
including `uv.lock` ([0317](0317-dictionary-releases-and-synthetic-pr-ci.md) later moved dictionary packs to manual dispatch). Agents can dispatch these workflows, the
[feed check](../../.github/workflows/feed-check.yml), standalone
[performance checks](../../.github/workflows/timing.yml) and
[Linux desktop integration scenarios](../../.github/workflows/linux.yml) when needed.
No Actions workflow runs on a schedule.

## When to revisit

If a regression escapes a check, review the relevant event or path
filter and add the missed case to the [workflow tests](../../tests/test_workflows.py).
