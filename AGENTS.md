# Working in polyglotic-desktop

Polyglotic's desktop app for Windows, macOS and Linux. It captures one app's
audio, the whole system's or the mic, detects speech on the PC, sends it to
polyglotic-server, and shows captions, translations and word links over
whatever the user is doing, with dictionary lookups and saved words.
Python 3.12, PySide6 (Qt); PyInstaller and Velopack for installing and
updating.

This file is the short version of the standards, enough to work here on
its own. The full shared handbook lives in `polyglotic-docs`:
`engineering/standards.md` (architecture, change discipline, review),
`engineering/working-with-agents.md` (agent safety baseline, review and
acceptance), `engineering/ci.md` (checks and CI gates), `glossary.md`
(shared terms) and `privacy.md` (data and privacy principles). If this file
and the shared handbook disagree, the shared handbook wins. Flag the conflict.

## Before you change anything

- **Start from a written intent:** a brief, an issue, or
  `polyglotic-docs/product/mvp.md`. Fix small things in the files you
  touch and note bigger ones in the pull request.
- **One outcome per change**, on its own branch, as a pull request. Never
  commit or push to `main`. Maintainer acceptance gates every merge once
  required CI passes on the exact head commit; independent review is used
  when a change carries higher risk
  (`polyglotic-docs/engineering/working-with-agents.md`). Merge each pull
  request directly into `main` (decision 0311).
- **When requirements change, the domain changes first:** the glossary
  and domain rules (`polyglotic-docs/glossary.md`,
  `polyglotic-docs/architecture/desktop.md`), a decision record here if
  it's structural, then the code.
- **Delete as well as add:** dead code, superseded paths, flags that have
  reached everyone.
- The proof of concept (`../../vc-translator`) is a reference, not the
  product: bring pieces in deliberately, into the right module, rather
  than copying files wholesale.

## Architecture

The map is in [ARCHITECTURE.md](ARCHITECTURE.md). The rules:

- `core` is what the app does: plain Python, no I/O, no Qt. It never
  imports `ui`, `platform`, `connection`, `adapters`, `main` or any infrastructure
  library (PySide6, audio capture, Windows APIs, network, storage, vendor
  SDKs).
- When a context needs something from outside, it states a small
  `typing.Protocol` in `ports/` (with the plain value types that cross
  it); `platform`, `connection`, `ui` or `adapters` implement it, and
  `main` hands core the implementation (decision 0008). Ports sit below
  core and import nothing from the package.
- `ui`, `connection`, `platform` and `adapters` don't import each other;
  `main` wires them through core.
- One package per bounded context in `core` (history, listening, learning,
  lexicon, releases). Contexts meet through `core.shared` (published
  events and IDs) and never import each other.
- Use the glossary's words (`polyglotic-docs/glossary.md`) in names, docs
  and the UI - for example "finished caption", not "final"; "word split",
  not "segment".
- **Interface text is translated** (decision 0034): every string a learner
  sees goes through the module's `_tr("...")` - names in `{braces}`, never
  an f-string - and a count through `_trn("%n word(s)", n)`, never "(s)"
  or `if n == 1`. Then `uv run python -m tools.i18n update` and draft the
  new strings in each language (`translations/README.md`); the tests fail
  until the files are up to date.
- No speculative generality: no abstraction without a second use.
- import-linter checks the import rules. **Loosen a contract only with a
  decision record** in `docs/decisions/` saying why. A changed decision
  gets a new record that replaces the old one.
- **Module ownership and patch guard:** import directly from the owning
  submodule (including for monkeypatches). `tests/facades/patch_guard.py`
  and `tests/test_patch_guard.py` reject patches aimed at facades that
  never read the patched name.

## The protocol

- polyglotic-server's `docs/protocol.md` is the contract with the server;
  the server repo owns it, and its `docs/protocol-examples/v<N>/` are what
  both sides test against. Don't change the protocol from this repo -
  change it there first.
- Refresh protocol examples and the tracking plan from the same Server
  main commit with `--ref` using
  `uv run python -m tools.protocol_examples check|copy ../polyglotic-server` and
  `uv run python -m tools.tracking_plan check|copy ../polyglotic-server`. Both
  read Server through Git, accept `--remote <name>` (e.g. `agent-https`), and
  compare bytes; `tests/test_usage_events_fit_the_plan.py` enforces matching
  `MANIFEST.txt` commits.
- **Proof manifest merge-commit rule:** After committing changes to any
  tracked proof fixture, including protocol examples and generated README
  files, run `python -m tools.proof fixtures update`. The manifest pins the
  last commit that changed each fixture. Preserve those commits with a merge
  commit. Squashing or rebasing requires regenerating the manifest.
- Keep `connection/listening.py`'s timeline fallback on `live` (never
  `instant`), and remove expired tracking-plan exceptions in
  `tests/test_usage_events_fit_the_plan.py` when Server adopts them.
- The server is deployed before the app; an old app must keep working
  until the server raises `min_app_version`.

## Privacy - never break these

- Audio and caption text are processed to serve the user: never logged,
  put in crash reports or error messages, or sent anywhere except the
  server, for captioning. Test data must not come from real calls.
- Keep app names, source labels and window titles on the device, even
  with usage consent. Use a session-local source ID and report only the
  app category, mapping call apps to `other`
  ([tracking plan](tests/tracking_plan/tracking-plan.yaml)).
- Usage events: only those in polyglotic-server's `docs/tracking-plan.yaml`,
  only with the user's consent; per-caption detail stays in the app and is
  summarised once per listening session.
- Learning data sent to the server is entry IDs and times; a saved word's
  example sentence stays on the PC unless the user turns syncing on.

## Checks

CI triggers below apply to the development repository ([decision 0311](docs/decisions/0311-run-extra-checks-on-demand.md)).
Use [manual Mac checks](.github/workflows/macos.yml) in the macOS snapshot.

Ready, non-stacked pull requests from the development repository need both Linux jobs.
`Static checks (Linux)` covers lint, format, types and import rules.
`Checks (Linux)` runs functional and dictionary tests. Keep behavioral
assertions in the functional suite even when also measuring a budget. Linux
timings run on `v*` tags, on PRs targeting `release/*` and on demand
(see `polyglotic-docs/engineering/ci.md`). Pull requests targeting
`sandbox/**` and most prose edits skip these checks. Secrets also scans
prose changes and keeps each push to main separate.

Dispatch extra checks as needed (decision 0311). Full CI runs on demand
and on `v*` tags. Windows CI also runs on PRs changing its own workflow
or tooling. Keep caller checks in the Linux suite so edits to `ci.yml` alone
don't start Windows. Dispatch Windows CI to check native wheels when needed.
Dictionary packs run on eligible PRs changing a listed input or `uv.lock`
and on demand. Reuse successful coverage only within the same PR for
identical inputs ([decision 0312](docs/decisions/0312-focus-desktop-checks.md)).
Run the Windows-only tests you touch and the UI lab for interface changes
before opening the pull request. With [uv](https://docs.astral.sh/uv/) installed:

```
uv sync                                 # dev environment in .venv, from uv.lock
uv run pre-commit install               # once per clone: ruff, gitleaks and file checks on commit
uv run python -m tools.i18n build       # compile .qm translation catalogs for checks and tests
uv run ruff check --fix
uv run ruff format
uv run mypy                             # strict for core
uv run python -m tools.mypy_platforms   # macOS and Linux type-checks
uv run lint-imports                     # the import rules
uv run pytest
```

Add dependencies with `uv add` (or `uv add --dev`) so `uv.lock` stays in
step; CI fails if it isn't. Keep the ruff version in
`.pre-commit-config.yaml` equal to the one in `uv.lock`.

Tests don't need audio devices, a server or the GPU: test core through
fakes of the interfaces it states.

In functional UI lab tests, use `timed=False` when only the rendered state
matters, or supply a fixed CPU load when testing the gate. Waiting for an
idle machine can stall every parallel worker for a minute per state.

Use the detected machine's baselines throughout UI lab reports. An unknown
machine has no reference images or design baseline, so comparing it with
the CI machine creates false differences.

Keep Linux slot locks, timing priority and memory accounting compatible
across Desktop, Server, and Site. All four runners share one account, so a job
that ignores a waiting timing lane can repeatedly take its next slot.

Prefer `/var/tmp` for Linux CI scratch and release it as each batch finishes.
Shared runners can exhaust the RAM-backed `/tmp` before pytest writes JUnit.

`tools/linux_ci.py` runs 32 parallel file batches via `tools/ci_batches.py`
(8× weight on `tests/shell/`) and passes filtered timing files via
`POLYGLOTIC_TIMING_FILES` when all batches collect cleanly, falling back to
full discovery on standalone runs and collection/teardown errors. Collect
timing once. Run both CI and Performance with `timing --quiet` for an
exclusive timing lock. Release the budget lock between polls so running
jobs can drain.
Keep the stalled-scan quit deadline in its own serial functional batch after the
parallel work drains. It must run even when timing is skipped.

## Tests

When a test starts reading a Markdown file, include it in the CI path
filters for pull requests and pushes. Most prose edits skip CI.

- Domain logic is tested at the domain level - the timing state machine
  and caption display state above all.
- Every bug fix comes with a test that fails without the fix.
- Keep inputs and stores in memory by default, including shared fixtures.
  Share immutable inputs and give each case fresh readers and writable
  stores. Audit each case from setup through teardown, including child
  processes. Remove incidental reads, writes and temporary files, even on
  tmpfs. Explain in the test or fixture which behavior needs a file.
  See the per-test audit in `polyglotic-docs/engineering/testing.md`.
- `tools/pytest_fs_guard.py` enforces in-memory test I/O via a pytest audit
  hook; mark intentional disk tests with `@pytest.mark.real_fs(reason="...")`
  and shrink `tests/real_fs_allowlist.txt` rather than adding new entries.
- No coverage target. Each pull request says what was tested and what
  wasn't.

Mark tests that enforce real response times or measured ratios with
`@pytest.mark.timing`, including checks through helpers. Keep fixed samples,
judge policy, correctness timeouts, and memory and database-size limits
functional so they run on shared hosts; both lanes strictly enforce pytest's
exit status without downgrading budget failures to warnings, and
`budgets_not_judged()` (`-p tools.pytest_budgets_not_judged` /
`POLYGLOTIC_BUDGETS_NOT_JUDGED=1`) applies consistently to both the judge and
manual latency, CPU, or measured ratio checks.

### Test-authoring invariants

- **Proxy isolation:** override or unset both lowercase and uppercase proxy
  environment variables (`http_proxy`, `https_proxy`, and `no_proxy` take
  precedence in Python).
- Use [`in_memory_learning`](tests/conftest.py) for single-session UI tests
  that need no learning files. For single-connection tests, use in-memory
  SQLite. Pass the string `":memory:"` to `SqliteLearningStore` because a
  `Path` also accesses a shared `:memory:-level.json` in the working directory.
  Keep real files for reopen, multiple connections, WAL,
  secure deletion, size and disk performance checks. Use `learning_file` or
  `history_file` for disposable copies of an initialized schema. Only those
  copies can fall back to unjournaled scratch. For large file-backed History
  fixtures, seed in memory and use [`save_history`](tests/ui_next/history_seed.py)
  to write a fresh per-test file.
  When re-exporting a fixture, include its module-local dependencies so
  pytest can resolve them in the consuming module.
- Use `disposable_store_dir` for small private profiles that need real paths,
  or [`disposable_directory(expected_bytes=...)`](tests/sqlite_files.py) for
  larger or module-scoped disposable files. Keep Linux CI tmpfs allocations
  under the job cache root so cancellation cleanup reaches them. Finish child
  processes before teardown and keep creation, migration, restart, durability
  and disk performance checks on ordinary temporary storage.
- For children that need files, prepare immutable templates in the parent.
  Verify source and output hashes before reusing compiled `.qm` catalogs.
- **Controlled playback & Qt timers:**
  - Controlled-clock playback tests MUST pause mid-block and advance the clock
    while paused.
  - When driving Qt retry callbacks directly, assert the timer's interval and
    recurring mode before stopping it.
  - Clean up top-level Qt windows per test (not module teardown), and capture
    shared immutable UI replays lazily so per-test cursor and scale resets still
    run.
- **Shell crash sentinel:** synchronize shell crash/deletion-boundary tests with
  an explicit child exit sentinel (exit `86` at boundary, `0` on recovery) rather
  than fixed timeouts.
- **Timing AST audit & unjudged mode:** `tests/test_timing_marks.py` inspects
  clock-subtraction variables via AST; new timing tests MUST pass both with
  budgets judged and with `-p tools.pytest_budgets_not_judged`
  (`POLYGLOTIC_BUDGETS_NOT_JUDGED=1`), with `CODEX_CI` unset.

## Pull requests

No review checklist is pasted into pull requests: automatic checks run on
their own (`polyglotic-docs/engineering/ci.md`) and maintainer acceptance
(with independent review when risk warrants it) checks the change against
`polyglotic-docs/engineering/standards.md` and
`polyglotic-docs/engineering/working-with-agents.md` before merging. Say
what the change's one outcome is, what was and wasn't tested, and any
performance budgets touched. Write in plain language with absolute dates
(2026-11-04, not "today").
