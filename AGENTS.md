# Working in the macOS source snapshot

This checkout includes the cross-platform [desktop code](ARCHITECTURE.md)
and a manual [macOS workflow](.github/workflows/macos.yml). Follow the
local rules below. References to the shared handbook or older project IDs
describe development history. You don't need private planning files here.
Maintainers working across repositories should flag conflicts and follow
the shared handbook when it differs.

## Before you change anything

- Begin with a brief or issue. Keep each branch and pull request to one
  outcome. Never commit or push to `main`. Run applicable checks on the
  exact head, obtain independent review and maintainer acceptance, then
  merge directly to `main` ([0310](docs/decisions/0310-trunk-based-ci.md)).
- Update the domain rules and vocabulary before changing behavior.
  Document structural decisions with the [template](docs/decisions/template.md).
- **Delete as well as add:** dead code, superseded paths, flags that have
  reached everyone. Bring in code from the original proof of concept only
  at the appropriate module boundary.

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
- Use the [interface vocabulary](tools/ui_lab/checklist.md#the-glossarys-words)
  for names, documentation and controls, including “finished caption”
  and “word split”.
- **Interface text is translated** (decision 0034): every string a learner
  sees goes through the module's `_tr("...")` - names in `{braces}`, never
  an f-string - and a count through `_trn("%n word(s)", n)`, never "(s)"
  or `if n == 1`. Then `uv run python -m tools.i18n update` and draft the
  new strings in each language (`translations/README.md`); the tests fail
  until the files are up to date.
- No speculative generality: no abstraction without a second use.
- import-linter checks the import rules. **Loosen a contract only with a
  decision record** explaining why. Follow the template for full and
  partial replacements.
- **Facade compatibility snapshots:** split modules track their public import
  surface in `tests/facades/<module>.txt`, enforced by
  `tests/test_facades.py`. Import directly from the owning submodule (including
  for monkeypatches), run `tests/test_facades.py` after import edits, and run
  `python -m tools.facades --update` only for intentional facade changes.

## The protocol

- The server owns the protocol. Use the [examples](tests/protocol_examples/)
  and [tracking plan](tests/tracking_plan/tracking-plan.yaml) in this snapshot
  to check compatibility. Maintainers make protocol changes in Server first.

### Maintainers with Server access

- Refresh protocol examples and the tracking plan from the same Server
  main commit with `--ref` using
  `uv run python -m tools.protocol_examples check|copy ../polyglotic-server` and
  `uv run python -m tools.tracking_plan check|copy ../polyglotic-server`. Both
  read Server through Git, accept `--remote <name>` (e.g. `agent-https`), and
  compare bytes; `tests/test_usage_events_fit_the_plan.py` enforces matching
  `MANIFEST.txt` commits.
- **Proof manifest merge-commit rule:** after committing example changes, run
  `python -m tools.proof fixtures update` because the proof manifest records
  the exact Desktop commit SHA that modified each example. Preserve that commit
  via a merge commit; do not squash-merge or rebase after updating without
  regenerating the manifest.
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
  app category, mapping call apps to `other` ([tracking plan](tests/tracking_plan/tracking-plan.yaml),
  decisions #304 and #279).
- Usage events: only those in polyglotic-server's `docs/tracking-plan.yaml`,
  only with the user's consent; per-caption detail stays in the app and is
  summarised once per listening session.
- Learning data sent to the server is entry IDs and times; a saved word's
  example sentence stays on the PC unless the user turns syncing on.

## Checks

Run checks locally with [uv](https://docs.astral.sh/uv/). The
[development workflows](docs/decisions/0310-trunk-based-ci.md) don't run
on snapshot pull requests. Exercise platform-specific changes on the
affected OS and use the [UI lab](tools/ui_lab/JUDGE.md) for interface
changes. Report any checks that need a different machine.

```
uv sync --locked                        # dev environment in .venv, from uv.lock
uv run pre-commit install               # once per clone: ruff, gitleaks and file checks on commit
uv run python -m tools.i18n build       # compile .qm translation catalogs for checks and tests
uv run ruff check
uv run ruff format --check
uv run mypy                             # strict for core
uv run python -m tools.mypy_platforms   # macOS and Linux type-checks
uv run lint-imports                     # the import rules
uv run pytest
```

Add dependencies with `uv add` (or `uv add --dev`) so `uv.lock` stays in
step with the manifest. Keep the ruff version in
`.pre-commit-config.yaml` equal to the one in `uv.lock`.

Tests don't need audio devices, a server or the GPU: test core through
fakes of the interfaces it states.

In functional UI lab tests, use `timed=False` when only the rendered state
matters, or supply a fixed CPU load when testing the gate. Waiting for an
idle machine can stall every parallel worker for a minute per state.

Use the detected machine's baselines throughout UI lab reports. An unknown
machine has no reference images or design baseline, so comparing it with
the CI machine creates false differences.

### Development runner tools

Keep scheduling and lock behavior compatible across the development
repositories. Shared runners must release scratch space after each batch
and yield slots to waiting timed runs. The [Linux scheduler](tools/linux_ci.py)
keeps the stalled-scan quit deadline in a serial batch even when timing
is skipped. See the [Linux commands](README.md#running-linux-tests) for test selection.

## Tests

When a test starts reading a Markdown file, include it in the CI path
filters for development pull requests and pushes. Most prose edits skip CI.

- Domain logic is tested at the domain level - the timing state machine
  and caption display state above all.
- Every bug fix comes with a test that fails without the fix.
- Share large immutable test inputs, but give each case its own readers
  and writable stores. Keep real storage operations in the paths under test.
- No coverage target. Each pull request says what was tested and what
  wasn't.

Keep behavioral assertions in the functional suite even when also
measuring a budget. Mark tests that enforce real response times or measured ratios with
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
- **Low-write fixtures:** prepare templates in the parent process for
  subprocess-spawning tests; build large synthetic History DBs in memory and
  materialize via SQLite `.backup()` to per-test files; verify source and output
  hashes before reusing compiled `.qm` catalogs.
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

Use the [pull request template](.github/pull_request_template.md).
Include the outcome, test evidence, limits and affected performance
budgets. Write in plain language and use absolute dates.
