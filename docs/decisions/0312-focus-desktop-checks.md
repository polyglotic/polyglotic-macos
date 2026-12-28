# 0312 Focus desktop checks on the inputs and scenarios that matter

- **Status:** accepted; dictionary pack PR reuse replaced by [0317](0317-dictionary-releases-and-synthetic-pr-ci.md) (manual dispatch)
- **Date:** 2026-12-16
- **Refines:** [0311](0311-run-extra-checks-on-demand.md)

## Situation

A Linux-only change to the shared workflow started Windows. Later commits
on a pull request could repeat a pack build with identical inputs. Full
CI measured timings alongside other workers while Performance waited for
the pool to drain. The Actions picker gave little guidance on desktop tests.

## Decision

- Run Windows automatically for changes to [its workflow](../../.github/workflows/windows.yml)
  or its lock and record tools. Keep the manual and version-tag calls from
  [CI](../../.github/workflows/ci.yml). The [Linux workflow tests](../../tests/test_workflows.py)
  check the caller on edits to CI itself.
- Reuse successful [dictionary pack coverage](../../.github/workflows/dictionary-packs.yml)
  only for identical inputs on the same pull request. Build and test again
  on manual dispatch or when a match cannot be established. ([0317](0317-dictionary-releases-and-synthetic-pr-ci.md)
  later moved `dictionary-packs.yml` to manual dispatch, where each run builds
  and checks fresh.)
- Use the same [quiet timing lock](../../tools/ci_quiet.py) for CI and
  [Performance](../../.github/workflows/timing.yml) to limit interference
  from shared workers. Keep timing triggers and budgets unchanged.
  The [Windows lock](0105-ci-timed-steps-hold-the-pcs-lock-alone.md)
  still coordinates steps on a single PC.
- In the development repository, name the manual workflows
  [Linux desktop integration](../../.github/workflows/linux.yml)
  and [macOS desktop integration](../../.github/workflows/macos-deep-qa.yml).
  Show the selected scenario in the run name and keep
  [macOS qualification](../../.github/workflows/macos.yml) separate.

## When to revisit

If a change escapes Windows or pack coverage, extend the relevant inputs
and tests. Review timing contention if the pool repeatedly fails to drain.
