# Working in polyglotic-desktop

Polyglotic's desktop app for Windows, macOS and Linux. It captures one app's
audio, the whole system's or the mic, detects speech on the PC, sends it to
polyglotic-server, and shows captions, translations and word links over
whatever the user is doing, with dictionary lookups and saved words.
Python 3.12, PySide6 (Qt); PyInstaller and Velopack for installing and
updating.

This file is the short version of the standards, enough to work here on
its own. The full versions are in polyglotic-hq: `../../polyglotic-hq/ENGINEERING.md`
(v2: architecture, change discipline, review, performance budgets, checks,
releases, flags), `../../polyglotic-hq/RULES.md` (operating rules) and
`../../polyglotic-hq/DOMAIN.md` (bounded contexts, glossary, data and
privacy). If this file and those disagree, they win - say so.

## Before you change anything

- **Start from a written intent:** a brief, an issue, or a line in
  polyglotic-hq's MVP.md. Fix small things in the files you touch and note
  bigger ones in the pull request.
- **One outcome per change**, on its own branch, as a pull request. Never
  commit or push to `main`. Claude merges once the checks pass and Claude
  has reviewed: usually on a train, a branch of ready pull requests merged
  together whose Windows checks run once (decision 0167; polyglotic-hq's
  merge-stack skill).
- **When requirements change, the domain changes first:** the glossary and
  domain model in DOMAIN.md, a decision record here if it's structural,
  then the code.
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
- Use the glossary's words (DOMAIN.md) in names, docs and the UI - for
  example "finished caption", not "final"; "word split", not "segment".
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

## The protocol

- polyglotic-server's `docs/protocol.md` is the contract with the server;
  the server repo owns it, and its `docs/protocol-examples/v<N>/` are what
  both sides test against. Don't change the protocol from this repo -
  change it there first.
- Refresh protocol examples and the tracking plan from the same Server
  main commit with `--ref`. After committing example changes, run
  `python -m tools.proof fixtures update` because the proof manifest
  records the Desktop commit that changed each example.
- The server is deployed before the app; an old app must keep working
  until the server raises `min_app_version`.

## Privacy - never break these

- Audio and caption text are processed to serve the user: never logged,
  put in crash reports or error messages, or sent anywhere except the
  server, for captioning. Test data must not come from real calls.
- The captioned app leaves the PC only as a category (browser, video,
  call, game, other), never its name or window title - except a
  well-known app's public name (the known-apps list: Discord, Zoom,
  Chrome...) in the usage statistics the user agreed to share
  (polyglotic-hq DECISIONS.md #30, the user, 2026-11-05). Never in
  `source.id`, never an app not on the list.
- Usage events: only those in polyglotic-server's `docs/tracking-plan.yaml`,
  only with the user's consent; per-caption detail stays in the app and is
  summarised once per listening session.
- Learning data sent to the server is entry IDs and times; a saved word's
  example sentence stays on the PC unless the user turns syncing on.

## Checks

Ready, non-stacked pull requests from this repository run Checks (Linux)
for lint, format, types, the import rules and tests that can run on Linux.
Pull requests targeting `sandbox/**` and most prose edits skip these checks.
Secrets also scans prose changes.
The full Windows suite and UI lab run every three hours when main changes,
on eligible `release/*` pushes, train PRs, manual runs and PRs changing
Windows CI machinery (decision 0167, DECISIONS #378). Ordinary PRs changing
`uv.lock` or `pyproject.toml` run a Windows compatibility smoke test. Changing
`.github/workflows/windows-dependencies.yml` exercises both paths.
Run the Windows-only tests you touch and the UI lab for interface changes
before opening the pull request. With [uv](https://docs.astral.sh/uv/) installed:

```
uv sync                     # dev environment in .venv, from uv.lock
uv run pre-commit install   # once per clone: ruff, gitleaks and file checks on commit
uv run ruff check --fix
uv run ruff format
uv run mypy                 # strict for core
uv run lint-imports         # the import rules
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

Keep Linux slot locks, timing priority and memory accounting compatible
across Desktop and Server. All four runners share one account, so a job
that ignores a waiting timing lane can repeatedly take its next slot.

Prefer `/var/tmp` for Linux CI scratch and release it as each batch finishes.
Shared runners can exhaust the RAM-backed `/tmp` before pytest writes JUnit.

## Tests

When a test starts reading a Markdown file, include it in the CI path
filters for pull requests and pushes. Most prose edits skip CI.

- Domain logic is tested at the domain level - the timing state machine
  and caption display state above all.
- Every bug fix comes with a test that fails without the fix.
- No coverage target. Each pull request says what was tested and what
  wasn't.

Mark tests that enforce real response times or measured ratios with
`@pytest.mark.timing`, including checks through helpers. Keep fixed samples,
judge policy and correctness timeouts functional so they run on shared hosts.

## Pull requests

No review checklist is pasted into pull requests: automatic checks run on
their own and Claude reviews against polyglotic-hq's `ENGINEERING.md` (v2)
and `RULES.md` before merging. Say what the change's one outcome is, what
was and wasn't tested, and any performance budgets touched. Write in plain
language with absolute dates (2026-11-04, not "today").
