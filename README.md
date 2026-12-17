# Polyglotic desktop

This repository is a source snapshot of the desktop app for Windows,
macOS and Linux. It captures app, system or microphone audio and detects
speech locally. The server returns captions, translations and word links.
The client adds dictionary lookup and saved words.

Start with the [architecture](ARCHITECTURE.md), [engineering decisions](docs/decisions/)
and [Mac checks](docs/macos.md). Older project numbers record where a
choice came from. You can work from this checkout alone.

## Build it yourself

Start in the root of this checkout with Git and [uv](https://docs.astral.sh/uv/)
installed. uv fetches Python 3.12. You can build and test the desktop app
without checking out the server. Live speech recognition, translation and
word links use the server.

Use 64-bit Windows 10 or 11, an Apple silicon Mac running macOS 14.2 or
later (preview), or Linux. The [Linux desktop workflow](.github/workflows/linux.yml)
shows how to set up a desktop session for capture and keyring tests.

```
uv sync --locked                            # install the versions in uv.lock
uv run python -m tools.i18n build           # the interface's translations
uv run python -m tools.dictionaries.build   # the built-in dictionaries, from their public sources
uv run pytest                               # no server, account, sound device or GPU needed
```

- **Without an account:** `uv run python -m tools.app_tour build/tour`
  runs the app signed in to a stand-in server on your own machine
  (`tests/fake_server.py`) and captions the app's own sample recording
  (FLEURS, CC BY 4.0). Its captions are made up - no speech recognition -
  and it saves a picture of each window in `build/tour`.
- **With the live server** (the default), launch a separate copy with
  `uv run python -m polyglotic_desktop.main --data build/try --credentials Polyglotic/source`
  and sign in with an account.
  The app can capture all system audio by default
  ([project 484, decision 0225](docs/decisions/0225-a-new-learner-captions-everything-from-the-start.md)).
  Use the local tour above for a replay without live capture.
  `--data` and `--credentials` keep settings and sign-in separate from
  an installed copy. A source build reports the newest version in its
  [release notes](RELEASE-NOTES.md) to the server. If the server requires
  a newer version, update the checkout ([decision 0224](docs/decisions/0224-a-copy-from-source-tells-the-server-its-newest-release.md)).
- [Protocol examples](tests/protocol_examples/) and the [tracking plan](tests/tracking_plan/tracking-plan.yaml)
  ship with the tests. The [dictionary sources](tools/dictionaries/sources.py)
  are public.

## Development

See [local checks](AGENTS.md#checks) and the [offscreen UI review](tools/ui_lab/JUDGE.md).
The [desktop harness](tools/desktop_harness.py) documents the Windows
commands for replay, offline learning and sync. For a local server,
maintainers with its separate checkout can start it with stand-in models,
then pass `--server http://127.0.0.1:8080` to the app or harness. Use
separate test data and credentials and public sample audio.

To check listening without a server or the UI (Windows), the developer
harness lists the apps with sound and prints what would be sent - live
updates, finished captions, joins - with nothing written to disk:

```
uv run python -m polyglotic_desktop.harness list
uv run python -m polyglotic_desktop.harness capture --app <process id> --mic
uv run python -m polyglotic_desktop.harness capture --play <public clip.wav> --play <another.wav>
```

For real windows without anyone's screen - on a Windows desktop of their
own, which Windows never shows - see [docs/real-windows.md](docs/real-windows.md)
(`tools/private_desktop.py`).

## Packing the app

[PyInstaller](tools/package/build.py) makes a folder on Windows and an
app bundle on macOS. Use the following commands on Windows to build
a local folder. Replace the sample tag with the version to check.

```
uv sync --locked --no-default-groups --group package
uv run --no-sync python -m tools.dictionaries.build
uv run --no-sync python -m tools.package.build v0.1.0
```

`dist/Polyglotic/` then holds `Polyglotic.exe`, the dictionaries, the
notices and licences. The build checks it (nothing missing, no `.env` or
token, no tests) and runs `Polyglotic.exe --check-install`, which builds
everything offscreen - no window, no capture, no connection - and writes
what it found; `build/package/summary.json` has the sizes and times. `uv
sync` (without the flags) puts the dev tools back.

Installed copies update themselves (decision 0017): Velopack's start-up
hooks run first, the app looks for an update at start and every 6 hours,
and a downloaded update applies at the next start - or at once when the
server answers `update_required`. From source nothing updates. To try it
against a feed in a folder on this PC: `--updates <folder>`.

## Checks

Run the [local checks](AGENTS.md#checks) before review. This snapshot
doesn't run automatic pull request CI. Maintainers can dispatch the
[macOS workflow](.github/workflows/macos.yml) on a hosted Mac. Its
ordinary package check needs no distribution credentials. See
[Mac signing](docs/decisions/0311-mac-distribution.md) for the separate
preview and release paths.

The other workflow files describe the development repository. Its
[pull request checks](docs/decisions/0310-trunk-based-ci.md) and
[Windows package rehearsals](docs/decisions/0309-windows-packaging-on-tags.md)
run there. Publishing builds, signing feeds and uploading dictionary
packs are maintainer tasks outside this checkout.

## Running Linux tests

On Linux, `uv run python -m tools.linux_ci functional` schedules up to 24
whole-file pytest batches. Shell tests get smaller groups because they start
fresh app processes. The [worker pool](tools/ci_workers.py) checks CPU affinity,
available memory and cgroup limits. Desktop and Server jobs under the same
Linux account share slots. Set `POLYGLOTIC_TEST_WORKERS=1` to reproduce a
run serially or use a larger positive integer to cap this job. The last
successful run's file times help start longer batches first.

`uv run python -m tools.linux_ci timing` runs one pytest process at a time.
When all functional batches in the same Actions job finish with ordinary
test verdicts, it collects only files where pytest found timing cases, even
after an assertion failure. A standalone run or an incomplete or stale
selection scans all batches. Both paths let pytest select individual cases,
including marked parameters.

## Licence

Apache-2.0 ([LICENSE](LICENSE), [NOTICE](NOTICE)). Dependencies, samples
and dictionaries retain their own licences, including PySide6 (LGPL-3.0)
and the Anki test dependency (AGPL-3.0). See the dictionary credits in
`build/dictionaries/CREDITS.md` and
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
