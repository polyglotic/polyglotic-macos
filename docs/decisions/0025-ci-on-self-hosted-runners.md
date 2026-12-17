# 0025 Use dedicated self-hosted runners for trusted jobs

- **Status:** Accepted. [0045](0045-install-test-in-the-runners-own-account.md)
  permits installation in a runner account. [0232](0232-checks-on-windows-run-on-any-runner-labelled-checks.md)
  and [0311](0311-run-extra-checks-on-demand.md) replace the original
  single-PC routing for Windows and Linux respectively.
- **Date:** 2026-11-06

## Situation

On 2026-11-05 the private repositories exhausted their free Actions
minutes in about 19 hours. Paying for hosted runs at that rate would
have cost about $11–12 a busy day. Manual checks left pull requests
without results on GitHub.

## Decision

Limit self-hosted runners to trusted work. The first Windows runner ran
as the user, so a dependency update could execute code with their
credentials and an install test could overwrite their app. The move to
dedicated standard service accounts on 2026-11-06 ended the temporary
Dependabot exclusion. Keep outside contributors' code off these runners.

[Windows CI](../../.github/workflows/windows.yml) checks the pull request's
source repository. Keep [publication](../../.github/workflows/release.yml)
on the designated Windows runner, separate from the [package rehearsal](0309-windows-packaging-on-tags.md).
Install the .NET SDK in the runner's own tools folder to avoid requiring
administrator access. Build releases without the uv cache.

The original Linux jobs ran in a container without access to the host's
folders or Docker socket. The [private Linux pool](0311-run-extra-checks-on-demand.md)
now runs routine checks. Hosted runners remain available for
[desktop integration](0312-focus-desktop-checks.md).

## When to revisit

Reconsider hosted runners before accepting untrusted contributions, or
if queue delays outweigh the cost savings. Check the runner labels,
installer account guard and release permissions together when moving jobs.
