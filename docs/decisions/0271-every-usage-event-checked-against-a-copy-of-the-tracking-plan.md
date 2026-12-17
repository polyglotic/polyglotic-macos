# 0271 Check usage events against a copy of the server's tracking plan

- **Status:** Accepted. The checks enforce category-only reporting for captioned apps.
- **Date:** 2026-11-20

## Situation

The server drops a whole usage event if its name, version, properties or
values fall outside `docs/tracking-plan.yaml`. After the [caption modes](0246-steady-is-word-by-word-and-the-default-quick-preview-retires.md)
changed, Desktop sent `words` and `calm` before the plan accepted those
values. Every Steady and Calm session summary disappeared. The only sign
was a low count. The [caption timeline event](0255-each-caption-update-is-timed-from-the-sound-to-the-screen.md) also reached Desktop
before the server's plan included it.

## Decision

Check the app's event builders against a [local copy](../../tests/tracking_plan/tracking-plan.yaml)
so Desktop CI can catch mismatches without credentials for the server
repository. Refresh it with [tools.tracking_plan](../../tools/tracking_plan.py)
using the same Server main commit as the [protocol examples](0011-protocol-models-and-a-checked-copy-of-the-examples.md).
Both tools read Git objects at `--ref` and accept `--remote` to select the
remote whose main branch contains that commit. Use `check` to compare
the files with line endings normalised and `copy` to refresh the plan
and its manifest.

[Tests](../../tests/test_usage_events_fit_the_plan.py) verify the plan's
SHA-256 and the shared commit. They exercise session summaries, timelines,
source selections, flagged lines, feature suggestions and installation
milestones. Every new summary text field needs a value list. The current
summary uses `live` for Instant, plus the capture modes and source
categories from the app's enums. Events can identify a captioned app
only by category. The tests reject `known_app` and the category `call`.
Call apps count as `other`.

A temporary exception in `WAITING_FOR_THE_SERVER` must name the open
Server pull request that adds support. Release waits for deployment.
After refreshing the plan, the tests fail on any exception the server
now covers. Remove it in the same change.

Revisit the copy if stale data lets an incompatible event ship. Checking
the server checkout directly in CI would require access to that repository.
The copy and manifest are test inputs only.
