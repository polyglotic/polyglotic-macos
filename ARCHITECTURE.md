# Architecture

This map shows how the desktop packages work together and where their
boundaries are checked. The shared engineering standards and domain
glossary live in `polyglotic-docs` (`engineering/standards.md` and
`glossary.md`; older work-item IDs referenced below originate in the
private historical archive `polyglotic-hq`). Desktop records
[structural decisions](docs/decisions/) here. The server owns the wire
protocol in `polyglotic-server/docs/protocol.md`.

## Module map

Start in the [main package](src/polyglotic_desktop/main/).
[The module entry point](src/polyglotic_desktop/main/__main__.py) dispatches
`python -m polyglotic_desktop.main` to the same
[composition root](src/polyglotic_desktop/main/__init__.py) used by the
[packaged app](tools/package/entry.py). It chooses the operating system's
adapters and connects each service to its ports. The
[developer harness](tools/desktop_harness.py) runs without the interface.

### From sound to captions

- [Platform](src/polyglotic_desktop/platform/) supplies audio from
  [Windows](src/polyglotic_desktop/platform/windows/),
  [macOS](src/polyglotic_desktop/platform/macos/) or
  [Linux](src/polyglotic_desktop/platform/linux/). The
  [speech pipeline](src/polyglotic_desktop/platform/speech_pipeline.py)
  detects speech, feeds frames to the [timing rules](src/polyglotic_desktop/core/listening/timing.py)
  and encodes the requested audio as Opus.
- [Connection](src/polyglotic_desktop/connection/) sends speech and
  delivers caption updates over the [listening session](src/polyglotic_desktop/connection/session.py).
  A short sync session can drain the outbox while captioning is off.
- The [caption feed](src/polyglotic_desktop/app/listening/caption_feed.py)
  applies updates to the session. [DesktopApp](src/polyglotic_desktop/ui/app.py)
  holds the state shared by the windows. [Qt widgets](src/polyglotic_desktop/ui_next/)
  draw [plain Python views](src/polyglotic_desktop/ui_next/views/) and
  share [caption rendering](src/polyglotic_desktop/ui_next/caption/).
- The [session recorder](src/polyglotic_desktop/app/sessions.py) queues
  finished captions for local History. Its worker owns the store so the
  interface thread can keep accepting updates.

### Domain and infrastructure

The [core](src/polyglotic_desktop/core/) contexts exchange
[events, IDs and immutable facts](src/polyglotic_desktop/core/shared/).
The [import contracts](pyproject.toml) keep them independent.

- [Listening](src/polyglotic_desktop/core/listening/) owns sources,
  timing, caption history within a session, display and dictation rules.
- [History](src/polyglotic_desktop/core/history/) decides what to keep in
  the local session archive.
- [Lexicon](src/polyglotic_desktop/core/lexicon/) splits text into words
  and resolves dictionary entries, readings and meanings.
- [Learning](src/polyglotic_desktop/core/learning/) uses entry facts to
  estimate word knowledge and tracks lookups, exposures, saved words
  and sentences.
- [Releases](src/polyglotic_desktop/core/releases/) owns version,
  channel, updates, release notes and feature flags.

[Application services](src/polyglotic_desktop/app/) coordinate these
rules using [ports](src/polyglotic_desktop/ports/). The
[adapters](src/polyglotic_desktop/adapters/) provide storage, credentials
and updates. [Performance instrumentation](src/polyglotic_desktop/perf/)
records timings and counts without recording speech or caption content.

### Build and verification

- [Dictionary tools](tools/dictionaries/) build packs from pinned data.
  [Translation tools](tools/i18n/) extract and compile the interface
  strings described in the [translation guide](translations/README.md).
  [Packaging](tools/package/) builds the installers, updates and feeds.
- [Protocol examples](tools/protocol_examples.py) and the
  [tracking plan](tools/tracking_plan.py) copy the server's contracts into
  [tests](tests/). Desktop publishes its own
  [shared rule cases](docs/rule-cases/README.md).
- [Linux CI](tools/linux_ci.py) uses [pytest batches and JUnit reports](tools/ci_batches.py)
  on the private `sola-linux-lg` pool. The [container memory probe](tools/ci_memory.py)
  is a separate manual diagnostic.
- The [UI lab](tools/ui_lab/) checks appearance and performance offscreen.
  The [app tour](tools/app_tour.py) exercises real windows with a stand-in
  server. The [trace viewer](tools/trace/) breaks down caption latency.

## What each module owns

<!-- prettier-ignore -->
| Module | Owns | Never |
|---|---|---|
| `core` | The domain rules of each context the app runs, in the glossary's words | I/O; Qt; imports of `ui`, `platform`, `connection`, `adapters`, `main` or infrastructure libraries |
| `core.shared` | Events contexts publish ("caption finished", "word looked up") and shared IDs (caption id, entry ID). Small immutable types - including what Lexicon tells Learning about the words in a line (`WordInLine`, `EntryFacts`). | Logic; imports of any context |
| `core.<context>` | That context's model and rules (`polyglotic-docs/architecture/desktop.md`) | Imports of another context; it reacts to others' events instead |
| `app` | Application services for sessions, History, learning and settings | Qt, direct SQLite access or imports of `adapters` |
| `platform` | Turning one app's audio, the whole system's or the mic into speech segments | Caption rules; imports of `ui` or `connection` |
| `connection` | The WebSocket per listening session, the handshake, protocol messages <-> core, reconnecting, the offline event buffer; usage events only with consent; the server's address checked (TLS to anything but this PC, `addresses.py`) | Caption rules; imports of `ui` or `platform` |
| `ui` | Showing core's state in Qt and passing the user's actions to core | Domain rules; imports of `platform` or `connection` |
| `ui_next` | The new interface (decision 0031): what `ui` owns, rebuilt; `views` is plain Python | Domain rules; imports of `ui`, `platform` or `connection`; Qt in `views` |
| `perf` | The interface's budgets, and measuring its time - names and durations only; each caption update's timeline (times, counts, fixed words) | Caption text or words; imports of the interface |
| `ports` | Every interface core needs from outside (`typing.Protocol`s: `AppList`, `AudioCapture`, `MicBleedCheck`, `DictionaryFile`, `LearningStore`, `CredentialStore`, `SettingsStore`, `Outbox`, `ConsentStore`, `Updater`) and the plain value types that cross them (`SourceCategory`, `EntryRecord`, `DeviceCredentials`, `Waiting`, `ConsentChoice`, `Update`) | Imports of anything else in the package; infrastructure libraries |
| `adapters` | Storage and other infrastructure behind the ports: the dictionary files, the learner's learning data and the outbox (SQLite), the device token (Windows Credential Manager), the user's settings (JSON), updates (Velopack) | Domain rules; imports of `ui`, `connection` or `platform` |
| `main` | Update check first, then building platform, connection and UI, handing core its implementations, connecting them | Logic of its own |

The desktop's tunable defaults are declared beside their readers. The
`core.shared.tunables` registry validates typed layers and publishes one
snapshot. `tunable_config` wires the TOML adapter and the card reading rules
into startup and the developer CLI. See [decision 0289](docs/decisions/0289-tunables-beside-their-readers.md).

## The rules between them

<!-- prettier-ignore -->
| Rule | Checked by |
|---|---|
| Layers: `main` (and the developer's `harness`) → `ui` \| `ui_next` \| `connection` \| `platform` \| `adapters` → `app` → `perf` → `core` → `ports`; nothing imports upwards | import-linter `layers` |
| `ui`, `ui_next`, `connection`, `platform` and `adapters` don't import each other | import-linter `layers` (the `\|`) |
| The new interface's views use no Qt | import-linter `views-no-qt` |
| The new caption surfaces keep to their budgets at 1,000 captions | `tests/ui_next/test_budgets.py`, `test_transcript_budgets.py`; CI's UI lab job (`tools/ui_lab`, every new part's state) |
| An hour of captions, once the windows and transcripts are full, grows the app's private memory by at most 3 MB (`perf.budgets.MEMORY_HOUR`) | `tests/ui/test_memory_over_an_evening.py`, a synthetic evening on the interface as `main` wires it (Windows; decision 0049) |
| Words opens, and its first search answers, within budget (50 ms) for a learner with 10,000 words met | CI's UI lab job: the `words_met_*` states (`tools/ui_lab/pages.py`; 30,000 recorded, not held; polyglotic-hq 212, 220); `tests/ui/test_words_read_ahead.py` (the first search reads nothing) |
| Every string the interface shows reaches the translation files; English's counts read as English; translations keep their placeholders, counts, tags and forms; every language offered has its file, and every file is offered | `tests/ui/test_translations.py` (`tools/i18n`, decision 0034) |
| `perf` records names and durations only: span names are constants; the watchdog names code, never its data | `tests/test_perf.py` |
| `core` and `ports` import no Qt, audio, Windows API, network, storage or vendor library | import-linter `core-no-infrastructure` (the list is in `pyproject.toml`) |
| Contexts inside `core` don't import each other; they meet in `core.shared` | import-linter `contexts-independent` and `shared-imports-no-context`; `tests/test_layout.py` keeps the lists in step with the folders |
| `core` and the protocol (`connection`) are fully typed | mypy, strict for `core` and `connection` (normal elsewhere) |
| Only Windows' own modules (`platform/windows`, the Windows credential store), the Mac's (`platform/macos`) and Linux's (`platform/linux`) are imported by `main` alone; only Windows' may fail to type-check as macOS and Linux see them (the Mac's type-check on every OS) | import-linter `os-in-one-place`; `tools/mypy_platforms.py` in CI (decision 0038) |
| Tests that need Windows (or macOS) itself say so, and are skipped elsewhere; the rest pass on Linux | the `windows_only` and `macos_only` markers (`tests/conftest.py`); CI's Linux job (`Checks (Linux)`, Qt's libraries from `tools/linux_qt_libs.sh`) |
| The app's messages match the server's protocol examples | `tests/test_protocol.py`, against a copy kept by `tools/protocol_examples.py` (decision 0011) |
| The current shared cases reproduce Desktop’s rules and the historical snapshot stays intact | `tests/test_rule_cases.py` and `tools/rule_cases.py` (decision 0022) |
| Usage events only from the server's tracking plan, only with consent | `connection.exchange` keeps usage events and exposure counts only with their consent (`tests/test_exchange.py`); every property and value the app can send, from its own enums and builders, against a copy of the plan kept by `tools/tracking_plan.py` (`tests/test_usage_events_fit_the_plan.py`, decision 0271) |
| Feature flags have an owner and expiry in `core.releases.flags` | `tests/releases/test_flags.py` (decision 0263) |
| Never log audio or captions. App names and window titles stay on the device. Even with usage consent, only the app category is reported, with call apps sent as `other` (decisions #304 and #279). | Review (checklist item 9), [speech and summaries](tests/test_session_summary.py), [usage events](tests/test_usage_events_fit_the_plan.py) and [problem reports](tests/test_report_facts_any_os.py) |

Loosen a contract only with a decision record saying why.

## The interface's rebuild (decisions 0031 and 0032)

Since the switch-over (decision 0032, 2026-11-07), `main` wires the
[shared interface state](src/polyglotic_desktop/ui/) to the windows in
[`ui_next`](src/polyglotic_desktop/ui_next/). Each window owns its Qt
stylesheet.

- **`ui_next/` sits in `ui/`'s layer;** neither imports the other.
- **`ui_next/views/` is plain Python, no Qt:** what each surface shows,
  tested without Qt. Qt widgets draw a view and hand actions back to it.
- **One caption layout engine** for caption windows and transcripts:
  newest first, only what shows, cached per caption x width x text size
  for the lines each surface can show again (a caption window's 150, a
  transcript's last 300 shown; polyglotic-hq 239); text painted directly;
  marks drawn at paint time.
- **`perf`** (spans, the interface-thread watchdog, timings as JSON) sits
  between the interface and core, so `ui`, `ui_next` and `main` can use
  it; the budgets live in `perf.budgets` and are tests.
- **The UI lab** (`tools/ui_lab/`) drives states offscreen and writes a
  PNG and a timing JSON per state, and runs the code checks on every
  window a state shows (`checks.py`: clipped text, text under 12 px,
  contrast, accessible names, keyboard reach, horizontal scrollbars,
  squashed layouts), and compares each new part's picture with its
  approved golden (`goldens.py`; `goldens/` holds the PNGs, made on the
  user's PC where CI runs); CI gates the new parts' budgets, checks and
  goldens and records today's interface's numbers and findings. A
  timing over budget is retried once, and up to twice more while the PC
  measures saturated (`tools/busy_pc.py`, decision 0040). On a pull
  request, a timing still over but not 1.5x slower than main's record on
  this PC is "over its budget as main is": a warning, not a failure; main's
  own runs keep the record and are held to the budget alone (the lab and
  the pytest budget tests; `tools/timing_record.py`, decision 0136). In the
  lab, main's record is first scaled to the pull request's load: a fixed
  reference step is timed before each gated state, and main's timings are
  multiplied by the steps now over main's (`tools/ui_lab/reference.py`,
  decision 0169).
- **The start's budget** is held twice: `--check-install` with an empty
  learner, and the UI lab job's start gate with a made-up learner of
  30,000 words met on the real CC-CEDICT (`tools/learner_start.py`,
  decision 0046), its tries taken on a calm PC where it can be and a
  failure while the PC was busy named "over on a busy PC" (decision 0103).
  That gate is offscreen. **The start a learner sees** - real windows on a
  private desktop, on to the first answered click - is timed beside it and
  recorded against main's, not gated yet (decision 0111).

## Decisions

- [0001 Ports and adapters on the desktop, checked by import-linter](docs/decisions/0001-ports-and-adapters.md)
- [0002 One package per bounded context; contexts meet in core.shared](docs/decisions/0002-bounded-contexts.md)
- [0003 The speech-detection model is committed, pinned by its checksum](docs/decisions/0003-speech-detection-model-committed.md)
- [0004 Mic bleed is checked against the whole system's audio](docs/decisions/0004-mic-bleed-reference-is-system-audio.md)
- [0005 Speech is sent as Ogg Opus at 24 kbit/s, encoded by libsndfile](docs/decisions/0005-speech-as-ogg-opus-24k.md)
- [0006 Windows capture is our own WASAPI code through ctypes](docs/decisions/0006-windows-capture-with-own-ctypes-wasapi.md)
- [0007 Stable entry IDs: a hash of the entry's first key, plus a registry of exceptions](docs/decisions/0007-stable-entry-ids.md)
- [0008 Every interface core needs in `ports/`; storage in `adapters/`, as on the server](docs/decisions/0008-ports-and-adapters-packages.md)
- [0009 Dictionary files: SQLite, built from pinned sources, not committed](docs/decisions/0009-dictionary-files.md)
- [0010 The learner's own learning data on the PC: one SQLite file, behind a port](docs/decisions/0010-learning-data-in-sqlite.md)
- [0011 Protocol messages as pydantic models, tested against a checked copy of the server's examples](docs/decisions/0011-protocol-models-and-a-checked-copy-of-the-examples.md)
- [0012 The server connection is `websockets` on asyncio, in a thread of its own](docs/decisions/0012-websockets-on-asyncio-in-a-thread.md)
- [0013 What waits for the server is kept in an outbox on disk; sync sessions open on threads of their own](docs/decisions/0013-outbox-and-sync-sessions.md)
- [0014 The user's data lives in `%APPDATA%\Polyglotic`, outside the installer's folder](docs/decisions/0014-user-data-in-roaming-app-data.md)
- [0015 A release's version comes from its git tag; the server and update addresses are constants in code](docs/decisions/0015-version-from-the-tag-addresses-in-code.md)
- [0016 The app is packed by PyInstaller as one folder, built and checked by `tools/package/build.py`](docs/decisions/0016-pyinstaller-one-folder-build.md)
- [0017 Updates: Velopack behind a port; core decides when; applied at the next start](docs/decisions/0017-updates-through-velopack.md)
- [0018 Releases are built, packed and published by a tag-only workflow, and the public feed is checked daily](docs/decisions/0018-release-workflow.md)
- [0019 The signed update feed: Ed25519, checked by the app before Velopack reads it - built, switched off](docs/decisions/0019-signed-update-feed.md)
- [0020 The update feed is signed and recorded as the storage serves it, with its channel inside the signature](docs/decisions/0020-feed-signed-as-served.md)
- [0021 The installer is built and tried on main, not on every pull request](docs/decisions/0021-installer-built-on-main-not-pull-requests.md)
- [0022 The app's rules are written down as shared test cases, in JSON, for any later port to pass](docs/decisions/0022-rules-as-shared-test-cases.md)
- [0023 Learning done after a deletion counts as after it, whatever the PC's clock](docs/decisions/0023-learning-after-a-deletion-whatever-the-clock.md)
- [0030 "Looks wrong?": a line checked with the best model, over the listening session, nothing kept](docs/decisions/0030-looks-wrong-checked-with-the-best-model.md) - its interface taken out by 0131
- [0031 The interface is rebuilt in Qt Widgets, beside today's, on plain-Python views](docs/decisions/0031-interface-rebuilt-in-qt-widgets-beside-today.md)
- [0032 The switch-over: the new interface is the app; today's main window and overlays go](docs/decisions/0032-switch-over-new-interface-is-the-app.md)
- [0034 The interface is translated through Qt's .ts files, read from our own wrappers, with English's counts in a file too](docs/decisions/0034-interface-translations-qt-ts-files.md)
- [0038 The OS's adapters are picked in one place, at start, and nothing else imports them](docs/decisions/0038-the-os-picked-in-one-place.md)
- [0039 Speech detection hears quiet audio raised to -20 dBFS; the audio sent is unchanged](docs/decisions/0039-speech-detection-hears-quiet-audio-raised.md)
- [0044 One build per tag: promoted to another channel by repacking it, not rebuilt; a hotfix tag publishes only where it's sent](docs/decisions/0044-one-build-per-tag-promoted-not-rebuilt.md)
- [0045 The install-and-update test runs by hand in the PC runner's own Windows account, then uninstalls](docs/decisions/0045-install-test-in-the-runners-own-account.md)
- [0046 CI holds the start to its budget with a made-up learner of 30,000 words met](docs/decisions/0046-the-start-gated-with-a-big-learner.md)
- [0048 The learner's level is kept beside the learning store as well as in it](docs/decisions/0048-the-level-kept-beside-the-learning-store.md)
- [0049 An hour of captions may leave at most 3 MB behind: a memory budget CI holds](docs/decisions/0049-an-hour-of-captions-leaves-little-behind.md)
- [0051 Windows knows the app by one taskbar ID: the installer's when installed, `Polyglotic.Desktop` from source](docs/decisions/0051-one-taskbar-id-the-installers-or-polyglotic-desktop.md)
- [0056 The Microsoft Store gets the same build, packed again as an MSIX; the Store updates that copy](docs/decisions/0056-the-store-gets-the-same-build-as-an-msix.md)
- [0057 The installer gives the app and its shortcuts one taskbar ID: the pack ID's `.Desktop`](docs/decisions/0057-the-installer-names-the-app-polyglotic-desktop.md)
- [0066 A change settles before it leaves the interface: shown at once, saved and sent 300 ms after the last](docs/decisions/0066-a-change-settles-before-it-leaves-the-interface.md)
- [0073 Dictation: a source of its own on the listening session, one piece per hold, typed into the program with the keyboard](docs/decisions/0073-dictation-rides-the-listening-session-and-is-typed.md)
- [0081 Dictation's key is the learner's choice; Right Ctrl alone is read, never hooked](docs/decisions/0081-dictations-key-is-the-learners-choice-right-ctrl-is-read-not-hooked.md)
- [0077 A looked-up word is said in Windows' own voices, behind a `Speaker` port, and kept out of the captions](docs/decisions/0077-a-word-said-in-windows-own-voices-behind-a-speaker-port.md)
- [0080 The install id outlives signing out, and each server keeps its own sign-in](docs/decisions/0080-the-install-id-outlives-signing-out.md)
- [0090 A downloaded update is offered on Home and in the tray, with Restart now](docs/decisions/0090-a-downloaded-update-is-offered-with-restart-now.md)
- [0091 Two hearings are lined up by the fewest words passed over](docs/decisions/0091-two-hearings-are-lined-up-by-the-fewest-words-passed-over.md)
- [0095 Every full language learned is open at once, each line in its own; each keeps its own learning data and categories](docs/decisions/0095-every-full-language-learned-is-open-at-once.md)
- [0097 Live updates wait their turn under the server's speech ceiling](docs/decisions/0097-live-updates-wait-their-turn-under-the-speech-ceiling.md)
- [0099 How long shown text may still change is the learner's choice, 0 to 3 seconds](docs/decisions/0099-how-long-shown-text-may-change-is-the-learners-choice.md)
- [0101 One copy per user and data folder: a named mutex holds it, a local socket asks it to show](docs/decisions/0101-one-copy-per-data-folder-a-named-mutex-and-a-local-socket.md)
- [0102 A consent choice is dated after the one it replaces, and goes again at most once a day](docs/decisions/0102-a-consent-choice-is-dated-after-the-one-it-replaces.md)
- [0100 A poured caption keeps a layout per row: the pour only says where each row's lines go](docs/decisions/0100-a-poured-caption-keeps-a-layout-per-row.md)
- [0122 Dictionary packs arrive by a signed list on the update storage, downloaded when a language is added](docs/decisions/0122-dictionary-packs-arrive-by-a-signed-list.md)
- [0123 The installed app splits a pack's words without simplemma; Sudachi stays out](docs/decisions/0123-the-installed-app-splits-pack-words-without-simplemma.md)
- [0124 Chosen dictionary packs can ride in the installer, by a build switch, off by default](docs/decisions/0124-chosen-packs-can-ride-in-the-installer.md)
- [0126 Captions are copied as the transcript copies them, to the clipboard only](docs/decisions/0126-captions-are-copied-as-the-transcript-copies-them.md)
- [0131 "Looks wrong?" leaves the interface; the protocol and the server keep the recheck](docs/decisions/0131-looks-wrong-leaves-the-interface.md)
- [0133 A full dictionary for every language pair is a pack plus riders: meanings in the learner's language, and words recorded ahead of time](docs/decisions/0133-a-full-dictionary-for-every-pair-is-a-pack-plus-riders.md)
- [0164 Mandarin is shown in Traditional by converting each caption on the PC as it arrives, one character for one](docs/decisions/0164-mandarin-in-traditional-is-converted-as-captions-arrive.md)
- [0168 Languages paired with English: one Wiktionary reader, and word splits named by what they need](docs/decisions/0168-languages-paired-with-english-one-reader-and-splits-by-what-they-need.md)
- [0171 The second batch paired with English: Persian's joiners, the affixes guessed, and a pack's own sentences in its ranks](docs/decisions/0171-the-second-batch-paired-with-english-joiners-and-affixes.md)
- [0174 A word a pack hasn't got is looked up by its parts](docs/decisions/0174-a-word-the-pack-hasnt-got-is-looked-up-by-its-parts.md)
- [0175 A pack language learned keeps its own learning data, in its own file](docs/decisions/0175-a-pack-language-learned-keeps-its-own-learning-data.md)
- [0204 Translations into Chinese are written in the script chosen for Mandarin, as a second language too](docs/decisions/0204-translations-into-chinese-follow-the-mandarin-script.md)
- [0217 The first caption window sets itself up; new windows start like the last, its spoken language only when asked](docs/decisions/0217-the-first-caption-window-sets-itself-up.md)
- [0229 A selection is read aloud a sentence at a time, behind a `Reader` port, in its spoken form](docs/decisions/0229-a-selection-read-aloud-a-sentence-at-a-time-behind-a-reader-port.md)
- [0231 A translation line is in the language the server says it is written in](docs/decisions/0231-a-translation-line-is-in-the-language-the-server-says.md)
- [0240 Korean words open on what a caption most likely means, and its compounds show their parts](docs/decisions/0240-korean-words-open-on-what-a-caption-means.md)
- [0263 Feature flags live in core.releases, read at the edges](docs/decisions/0263-feature-flags-live-in-core-releases-read-at-the-edges.md)
- [0275 A music player is heard on Detect, whatever new windows start with](docs/decisions/0275-a-music-player-is-heard-on-detect.md)
- [0287 Songs mode: a Lyrics switch has a music player on Detect sent while no speech is heard](docs/decisions/0287-songs-mode-a-lyrics-switch-for-music-players.md)
- Protocol version 1, with the app deciding live-update timing:
  polyglotic-server's decision 0003 (the server owns the protocol).
