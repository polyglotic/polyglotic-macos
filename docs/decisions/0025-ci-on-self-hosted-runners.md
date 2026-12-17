# 0025 Isolate development jobs on self-hosted runners

- **Status:** Runner isolation remains. [0045](0045-install-test-in-the-runners-own-account.md)
  permits manual install tests and [0232](0232-checks-on-windows-run-on-any-runner-labelled-checks.md)
  replaces single-PC routing.
- **Date:** 2026-11-06
- **Decided by:** the user, 2026-11-06 ("lets do the self-hosted runner",
  polyglotic-hq DECISIONS.md, "Blocking", option A); set up by
  polyglotic-hq project 069. This changed where builds ran.
  [0309](0309-windows-packaging-on-tags.md) sets the Windows packaging
  schedule.

## Situation

The development repositories used a month's hosted allowance in about
19 hours (project 055). Local checks restored coverage but left pull
requests without automated results. The first Windows runner ran as the
user, exposing their account to every job. Dependabot jobs were briefly
excluded after project 074 flagged that risk.

## Decision

Keep the Windows service in its own standard account. The move on
2026-11-06 (decision #38) let dependency updates run without access to
the user's profile. Run the [install check](../../.github/workflows/package.yml)
on a hosted runner or explicitly in an approved runner account, then
remove the local installation.

Keep untrusted pull requests off development build runners (project 066).
The [Windows workflow](../../.github/workflows/windows.yml) checks the
source repository. [Release](../../.github/workflows/release.yml) separates
the Linux tag check from Windows publication. See [0310](0310-trunk-based-ci.md)
for development checks and [local checks](../../AGENTS.md#checks) for this
snapshot.

## When to revisit

A change in contributor access (decision #33) requires another
trust review. Move jobs to isolated hosted runners if account isolation
or queue capacity no longer suffices. Recheck install permissions and
the [machine-specific baselines](../../tools/ui_lab/machines.toml) before
moving work.
