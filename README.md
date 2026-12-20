# Polyglotic desktop

The app learners install on Windows, macOS and Linux.

It captures one app's audio (or the whole system's) and the user's mic,
detects speech on the PC, streams the speech to `polyglotic-server`,
and shows what comes back - captions, their translation, word links -
over whatever the user is doing, with dictionary lookup and saved words.

- **Stack:** Python 3.12, PySide6 (Qt), PyInstaller one-folder, Velopack
  for installing and updating (decided 2026-11-04).
- **Talks to the server** as `../polyglotic-server/docs/protocol.md`
  describes.
- **Built from the proof of concept** (`../../vc-translator`), brought in
  piece by piece rather than copied wholesale.
- **Plans and standards** live in `polyglotic-docs` (`product/mvp.md`,
  `engineering/standards.md`).
- **How it's organised:** [ARCHITECTURE.md](ARCHITECTURE.md); decisions in
  [docs/decisions/](docs/decisions/).

## Build it yourself

Start in the root of this checkout with Git and [uv](https://docs.astral.sh/uv/)
installed. uv fetches Python 3.12. You can build and test the desktop app
without checking out the server. Live speech recognition, translation and
word links use the server.

Use 64-bit Windows 10 or 11, an Apple silicon Mac running macOS 14.2 or
later (preview), or Linux. The
[Linux desktop integration](.github/workflows/linux.yml) workflow shows how
to set up a desktop session for capture and keyring tests.

```
uv sync --locked                            # install the versions in uv.lock
uv run python -m tools.i18n build           # the interface's translations
uv run python -m tools.dictionaries.build   # the built-in dictionaries, from their public sources
uv run pytest                               # no server, account, sound device or GPU needed
uv run python -m polyglotic_desktop.main --data build/try --credentials Polyglotic/source
```

- **Without an account:** `uv run python -m tools.app_tour build/tour`
  runs the app signed in to a stand-in server on your own machine
  (`tests/fake_server.py`) and captions the app's own sample recording
  (FLEURS, CC BY 4.0). Its captions are made up - no speech recognition -
  and it saves a picture of each window in `build/tour`.
- **With our server** (`https://api.polyglotic.io`, the default): you need
  an account. The alpha is by invitation; a waitlist opens at
  <https://polyglotic.io>. The app asks for the invite code on its first
  run. `--data` and `--credentials` keep this copy's settings and sign-in
  apart from an installed Polyglotic's. Run from source, the app tells the
  server it is the newest release `RELEASE-NOTES.md` names (decision
  0224); if it says an update is needed, this copy is older than the
  server takes - get the newest source.
- The [protocol examples](tests/protocol_examples/) ship with the tests.
- The [dictionary sources](tools/dictionaries/sources.py) are public.
  Packaging the app locally requires no publishing keys. Signing the
  update feed and the dictionary pack list requires separate keys.
- **Licences:** the code is Apache-2.0 ([LICENSE](LICENSE),
  [NOTICE](NOTICE)). What it's built with and the data it uses keep their
  own licences ([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md); the
  built dictionaries' in `build/dictionaries/CREDITS.md`) - among them
  PySide6 (Qt) under the LGPL-3.0, and `anki`, a tool the tests use, under
  the AGPL-3.0; both come from PyPI, neither is in this repository.

## Try it

The app from source against a server on this PC - polyglotic-server with
its stand-in models, so no GPU (every caption reads "Stand-in caption, N
seconds of audio"). Both checkouts side by side (`polyglotic-server` and
`polyglotic-desktop`), [uv](https://docs.astral.sh/uv/) installed, two
PowerShell windows.

1. **The server** - in `polyglotic-server`; leave it running:

   ```
   uv sync
   New-Item -ItemType Directory -Force data
   $env:POLYGLOTIC_DATABASE_URL = "sqlite+aiosqlite:///data/try.sqlite3"
   uv run python -m polyglotic_server.adapters.sql.migrate
   uv run polyglotic-admin invite create --cohort alpha   # prints a code once: copy it
   uv run polyglotic-server                               # http://127.0.0.1:8080
   ```

2. **The app** - in `polyglotic-desktop`:

   ```
   uv sync
   uv run python -m tools.dictionaries.build   # once: fetches the dictionary sources
   uv run python -m tools.i18n build           # the interface's translations (the tests do it too)
   uv run python -m polyglotic_desktop.main --server http://127.0.0.1:8080
   ```

   The first run asks for the language you're learning, your level, what
   to share and the invite code. It then captions what you pick on Home
   (up to 3 apps, or everything the PC plays), each app in a caption
   window of its own. Ctrl+Alt+L, P and H lock, pause and hide the caption
   windows; closing the main window keeps it in the tray (Quit is there).

To keep the try-out apart from your own copy, add `--data <a folder>
--credentials Polyglotic/try` to the app's command (its settings,
learning data and sign-in then live there). To see the first run again,
quit, delete that folder (or `%APPDATA%\Polyglotic`) and sign out on the
Account page first - an invite code works once, so make another.

Real captions need the model servers, on the GPU: polyglotic-server's
test copy with `compose.use-models.yaml` (its README, "Running it"), then
`--server http://127.0.0.1:8081`.

## Development

Needs [uv](https://docs.astral.sh/uv/) (on Windows without admin rights:
`py -3.12 -m pip install --user uv`). Then:

```
uv sync                     # dev environment in .venv, from uv.lock
uv run pre-commit install   # once per clone: checks on every commit
uv run ruff check           # lint
uv run ruff format --check  # formatting
uv run mypy                 # types
uv run python -m tools.mypy_platforms  # types as macOS and Linux see them
uv run lint-imports         # the import rules (ARCHITECTURE.md)
uv run pytest               # tests
```

To check listening without a server or the UI (Windows), the developer
harness lists the apps with sound and prints what would be sent - live
updates, finished captions, joins - with nothing written to disk:

```
uv run python -m polyglotic_desktop.harness list
uv run python -m polyglotic_desktop.harness capture --app <process id> --mic
uv run python -m polyglotic_desktop.harness capture --play <public clip.wav> --play <another.wav>
```

To try it end to end against a server - polyglotic-server's stand-in copy
on this PC, say (its README: `uv run polyglotic-server`, and
`polyglotic-admin invite create` for a code) - sign the harness in once
(the token goes to Windows Credential Manager under `Polyglotic/harness`),
then listen; captions print as they come back:

```
uv run python -m polyglotic_desktop.harness sign-in --server http://127.0.0.1:8080
uv run python -m polyglotic_desktop.harness listen --server http://127.0.0.1:8080 --play <clip.wav> --targets zh
uv run python -m polyglotic_desktop.harness listen --server http://127.0.0.1:8080 --replay <clip.wav>   # no audio device
uv run python -m polyglotic_desktop.harness sign-out
```

Run from source, the app tells the server it is the newest release
`RELEASE-NOTES.md` names (decision 0224; a release build carries its tag's
version, decision 0015), so a server whose minimum that release meets
takes it. Settings > Updates still says `0.0.0`: from source it isn't a
release. Without `--server` the app connects to the live server,
`https://api.polyglotic.io`.

The app itself - main window, tray, caption windows, transcripts, the
app picker on Home - runs the same way. At first run it asks what to
share and the yes (the consent screen), then an invite code; the
Account page signs in and out later. It captures what Home's picker
says - for a new learner, everything the PC plays from the first launch,
in one caption window that sets itself up, until they pick one app on
Home (decision 0225) - and keeps its settings, learning data
and the outbox of what waits
for the server in `%APPDATA%\Polyglotic` - outside the folder the
installer replaces (decision 0014):

```
uv run python -m polyglotic_desktop.main --server http://127.0.0.1:8080
```

The connection's own data - consent choices, learning data and the
outbox of what waits for the server - can be tried the same way. The
harness keeps its own copy in `%APPDATA%\Polyglotic\harness` (or
`--data`); `learn` works offline and `sync` sends what waited and applies
what came back. A second install of the same account ("a second PC") is
another `--credentials` entry with another `--data` folder, signed in
with an invite code made by `polyglotic-admin invite create --account
<id>`:

```
uv run python -m polyglotic_desktop.harness consent --usage --exposures   # default: every choice off
uv run python -m polyglotic_desktop.harness learn --save 榴莲 --known 今天     # needs the dictionaries, below
uv run python -m polyglotic_desktop.harness sync --server http://127.0.0.1:8080
uv run python -m polyglotic_desktop.harness words
uv run python -m polyglotic_desktop.harness delete-learning --server http://127.0.0.1:8080 --on-this-pc
```

(Set `PYTHONIOENCODING=utf-8` if the console can't print Chinese.)

To see the interface without the server - every window and page in its
states, on a recorded, made-up conversation ([recorded captions](tools/recorded_captions.py)),
as PNGs with their timings - run the UI lab (`tools/ui_lab`, offscreen;
set `QT_QPA_FONTDIR=C:/Windows/Fonts` for Windows' fonts):

```
uv run python -m tools.ui_lab --out build/ui-lab
```

For real windows without anyone's screen - on a Windows desktop of their
own, which Windows never shows - see [docs/real-windows.md](docs/real-windows.md)
(`tools/private_desktop.py`).

The dictionaries are built, not committed (decision 0009):

```
uv run python -m tools.dictionaries.build   # fetches pinned sources, writes build/dictionaries/
```

## Packing the app

Workflow triggers below apply to the development repository. In the
macOS snapshot use [manual Mac checks](.github/workflows/macos.yml) and
[distribution instructions](docs/decisions/0313-mac-distribution-signing.md).

PyInstaller builds the app as one folder from the locked environment
(decision 0016). [Release](.github/workflows/release.yml) builds Windows
packages automatically on `v*` tags. For a rehearsal on any branch, use
**Actions > [Windows package](.github/workflows/package.yml) > Run workflow**.
It checks the packed app and tries publishing to a local folder.

Before tagging, run full CI on `main`. Run Windows package there too if
there is no successful rehearsal on that commit or an ancestor with
unchanged packaging inputs.
[`tools.release_check`](tools/release_check.py) verifies this before the tag
([decision 0309](docs/decisions/0309-windows-packaging-on-tags.md)).

To build the folder locally, run the following commands.

```
uv sync --locked --no-default-groups --group package
uv run --no-sync python -m tools.dictionaries.build
uv run --no-sync python -m tools.package.build v0.1.0   # the release's tag
```

`dist/Polyglotic/` then holds `Polyglotic.exe`, the dictionaries, the
notices and licences. The build checks it (nothing missing, no `.env` or
token, no tests) and runs `Polyglotic.exe --check-install`, which builds
everything offscreen - no window, no capture, no connection - and writes
what it found; `build/package/summary.json` has the sizes and times. `uv
sync` (without the flags) puts the dev tools back.

Installed Velopack copies check at startup and hourly. A downloaded
update [installs on a clean quit](docs/decisions/0316-clean-quit-updates.md).
**Restart now** also reopens the app. A server `update_required` response
triggers an immediate update attempt. Source checkouts do not self-update.
To rehearse with an installed copy, use `--updates <folder>`.

## Releasing

The Windows [Release workflow](.github/workflows/release.yml) follows the
[release plan](tools/package/release_plan.py) (decision 0044).

- Pushing a version tag such as `vX.Y.Z` on `main` builds the app and
  publishes it to `win-x64-alpha`.
- A hotfix tag on its `release/vX.Y` branch records the build on a GitHub
  Release. Promote it separately to each affected channel.
- Running Release by hand on a tag checks the recorded package against its
  SHA-256 and repacks the same build for the selected channel.
- Running Release by hand on a branch rehearses the build and promotion
  without publishing.

The [release identity](src/polyglotic_desktop/core/releases/identity.py)
defines the server, update host and trusted feed keys. Publishing uses the
`release` environment's R2 credentials and `FEED_SIGNING_KEY`. Without the R2
secret, a tag build stays on a draft Release. [The publisher](tools/package/publish.sh)
checks the merged feed as served before signing it. The manual
[Feed check](.github/workflows/feed-check.yml) uses `UPDATE_FEED` to
compare each channel with the checksums on its latest Release.

**Dictionary packs** (decision 0122) are published apart from the app, to
the same storage under `packs/`, with a list signed by the feed's key:

```
uv run python -m tools.package.publish_packs ru --build           # dry run
uv run python -m tools.package.publish_packs ru --upload          # at a release
```

A dry run builds the packs (or takes `build/dictionaries/packs/`), stamps
each file's version, merges the list with the one published (keeping the
last pack every older app reads), signs it with `$FEED_SIGNING_KEY`, lays
out `build/packs-publish/` exactly as the bucket holds it, and prints what
would go where - files first, the list last. `--upload` puts them in the
bucket with wrangler (`npx wrangler login` first), then fetches the list
back from `updates.polyglotic.io` and checks its signature.

## Checks

[CI](.github/workflows/ci.yml) runs Linux checks on ready, non-stacked pull
requests from this repository and on pushes to `main`.
Pull requests targeting `sandbox/**` and most Markdown-only changes
skip these checks. The path filters include Markdown read by tests.
Pushing a `v*` tag runs Linux checks including timing tests regardless
of changed paths. Pushes to `release/*` branches skip CI.
[Secrets](.github/workflows/secrets.yml) scans
ready pull requests and pushes to `main` even for prose-only changes.

Each reviewed pull request lands directly on `main`
([decision 0311](docs/decisions/0311-run-extra-checks-on-demand.md)).
Agents dispatch additional checks as needed. No workflows run on a schedule.

- Manual CI and `v*` tags include Linux timing tests and the full Windows
  suite and UI lab. Linux timings also run on pull requests targeting
  `release/*`. For Linux timings alone, dispatch
  [Performance](.github/workflows/timing.yml).
- [Windows CI](.github/workflows/windows.yml) runs on eligible pull
  requests changing `windows.yml`, `tools/ci_lock.py`, `tools/start_record.py`
  or `tools/timing_record.py`. Linux tests check the Windows call in `ci.yml`.
  Dispatch Windows CI to check native imports after dependency changes.
  Dispatch full CI to exercise the caller.
- The [Dictionary packs](.github/workflows/dictionary-packs.yml) workflow runs on
  eligible pull requests changing a listed input or `uv.lock`. It can reuse
  successful coverage from the same pull request when all inputs match.
  Manual runs always build and check the packs.
- [Dependency audit](.github/workflows/audit.yml) runs on internal pull
  requests outside `sandbox/**` changing the lockfile or the audit workflow.
  You can also run the audit on demand.
- [Linux desktop integration](.github/workflows/linux.yml) offers `desktop`
  (default, audio, keyring and window tours), `fonts`, `manners` (tray and
  launcher), `typing` (Chinese and Japanese input) and `all`.
- In the development repository, [macOS desktop integration](.github/workflows/macos-deep-qa.yml)
  runs [one scenario](docs/macos-qa.md) on a hosted Mac. The default
  `windows` scenario checks window movement, resizing and focus.

Both desktop integration workflows run on demand on metered GitHub-hosted
runners. Use [Linux release check](.github/workflows/linux-release.yml) or
[macOS](.github/workflows/macos.yml) separately for qualification.

See [local checks](AGENTS.md#checks) before opening a pull request and
[test guidance](AGENTS.md#tests) for choosing between in-memory fixtures
and real files.

On Linux, `uv run python -m tools.linux_ci functional` schedules up to 32
parallel whole-file pytest batches, then runs the stalled-scan quit test alone.
Shell tests get smaller groups because they start
fresh app processes. The [worker pool](tools/ci_workers.py) checks CPU affinity,
available memory and cgroup limits. Desktop and Server jobs under the same
Linux account share slots. Set `POLYGLOTIC_TEST_WORKERS=1` to reproduce a
run serially or use a larger positive integer to cap this job. The last
successful run's file times help start longer batches first.

CI and Performance both run `uv run python -m tools.linux_ci timing --quiet`.
The [timing lock](tools/ci_quiet.py) waits for other workers in the shared
pool to finish and holds the pool for one pytest process. The step fails
if it cannot reserve the pool, finds no timing tests or gets a failing verdict.
When all functional batches in the same Actions job finish with ordinary
test verdicts, the timing step collects only files where pytest found
timing cases, even after an assertion failure. A standalone run or an
incomplete or stale selection scans all batches. Both paths let pytest
select individual cases, including marked parameters.

## Licence

Apache-2.0: see [LICENSE](LICENSE) and [NOTICE](NOTICE). What the app is built
with, and the dictionaries and samples it uses, keep their own licences:
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
