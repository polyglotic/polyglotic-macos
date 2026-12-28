# The Mac: what's done, where it's proven, and what isn't

What the Mac build has of the Windows app's OS pieces, and how far each is
proven. One section per piece: **done** (what the code does), **proven
where**, **not proven**, and **why**. Proven on GitHub's Mac means the
[macOS workflow](../.github/workflows/macos.yml) on an Apple silicon
`macos-26` machine with a
desktop session, no speakers or mic of its own (BlackHole only), and no
person at it.

See `src/polyglotic_desktop/platform/macos/not_yet.py` for gaps in Mac support.

## Hotkeys: ⌃⌘L, ⌃⌘P, ⌃⌘H

- **Done:** `platform/macos/hotkeys.py`. Lock, pause and hide are
  Control+Command and the letter (⌥⌘H is "Hide Others" in every Mac app, ⌥⌘L and ⌥⌘P are
  Finder's). Registered with Carbon's `RegisterEventHotKey` (exclusive),
  which needs no Accessibility or Input Monitoring permission; macOS calls
  the handler on the main thread from Qt's event loop. A combination
  another app holds is reported taken, the rest still work, and the log
  names it, as on Windows; the menus, Home, Help and the caption windows
  then stop naming it (`hotkeys_not_working`, `hotkey_works`). The menus
  write "⌃⌘L" (Qt's Meta is the Control key, its Ctrl Command); the
  translated texts that say "Ctrl+Alt+L" (German "Strg+Alt+L") are
  rewritten "⌃⌘L" on a Mac (`polyglotic_desktop.os_words.hotkeys_here`) - the
  symbols are the same in every language.
- **Proven where:** the logic on any OS (`tests/test_macos_parity.py`,
  Carbon faked); on GitHub's Mac, the job's `parity` part
  (`tools/macos_parity_checks.py`): the three taken and each pressed by
  AppleScript (System Events, which the runner lets osascript drive) runs
  its action; a second process asking for them is told they're taken; given
  back, they're free again. Passed in runs 43879574434 and 43884975285
  (2026-11-17, `macos-26`), as did the menus' "⌃⌘L"; the suite's texts
  read ⌃⌘ on the Mac (9 tests that expected Ctrl+Alt now read the keys as
  the OS writes them).
- **Not proven:** a real keyboard and a person; a game in full screen in
  front; another app that holds ⌃⌘L for real.
- **Limits:** keys are by position (Carbon takes key codes): L, P and H are
  where a US keyboard has them. That is the same key on QWERTY, AZERTY and
  QWERTZ; on Dvorak and other layouts the hotkeys are the keys in those
  places, not the letters printed on them. Reading the layout
  (`UCKeyTranslate`) would fix it.

## The card's voice

- **Done:** `platform/macos/voices.py`, under the same `SpeakerThread` as
  Windows' voices (decision 0077). The voices are AVFoundation's
  `AVSpeechSynthesisVoice.speechVoices` - every voice in System Settings >
  Accessibility > Spoken Content, the enhanced and premium ones a learner
  downloaded included - less the novelty voices and the learner's
  Personal Voice; within a language the best quality first, then the one
  macOS uses for it, since the card says a word in the first voice of its
  language. A word is made by `AVSpeechSynthesizer`'s
  `writeUtterance:toBufferCallback:` (the samples, so the captions' hush
  and the silence trimmed work as on Windows) and played by an
  `AVAudioPlayer` on the default output as it is when the word starts. The
  card's "No voice" line and its button say how macOS adds a voice and
  open Spoken Content. Objective-C is called through ctypes
  (`platform/macos/objc.py`; no new dependency, decision 0006).
- **Recorded words first:** desktop #788 puts a
  language's recorded words before the OS's voices
  (`platform/recorded_voices.RecordedVoices`, wrapping a `Voices`). The
  Mac's `speaker` in `main.macos_adapters` takes `recordings` and wraps
  `MacVoices` the way Windows wraps `WindowsVoices`.
- **Proven where:** the order, the pace and the buffers' reading on any OS;
  on GitHub's Mac (`parity`): 165 voices in 49 languages listed (first
  English: Samantha), and the card's whole path - `SpeakerThread`,
  `MacVoices`, `AudioPlayer` - saying "Polyglotic" on BlackHole (0.82 s of
  sound, `sounding` and `ended` told) while the mic on BlackHole heard it
  (peak 0.52; run 43884975285, 2026-11-17). "hello" made at each pace the
  card uses, one word after another (`voice_made`), crashed twice: each
  word's block was freed after its last buffer and macOS released it
  later. One block now serves every word (`MacVoices._block`); the third
  run's result is in the pull request.
- **Not proven:** that it sounds right to a listener; a learner's
  downloaded premium voices (the runner has the stock ones); the Spoken
  Content link (`x-apple.systempreferences:` with the Accessibility
  extension and `SpokenContent`) - nothing on the runner can show which
  page System Settings opened; the slower pace's feel (0.35 on macOS's
  scale for the card's 0.7: the measured lengths are in `parity.json`).

## The menu-bar icon

- **Done:** `ui/icons.menu_bar_icon` and three template masters
  (`ui/assets/icons/tray-template-*.svg`): black and its opacity only, so
  macOS draws them in the menu bar's own colour, light or dark, and
  highlighted. A template has no pink: listening has the dots cut out,
  idle the bar alone, paused the pause mark. `DesktopApp` uses them on a
  Mac (`tray_icons`).
- **Proven where:** on any OS, that each is a template and the states read
  apart at 16 px (`tests/ui/test_icons.py`); on GitHub's Mac (run
  43884975285), the icon shown in the menu bar as a template (Qt gave it
  38 x 30 at the right of the bar), and `light_menu_bar` following dark
  mode switched on and off by AppleScript. `menu-bar.png` shows the icons drawn as
  macOS draws a template on a light and a dark menu bar - made from the
  icon, not captured from the screen (the project never captures screens).
- **Not proven:** the menu bar itself, seen. Nothing here pictures the
  screen; a person's look at it on a Mac is the proof that's left.

## Starting at sign-in

- **Done:** `platform/macos/startup.py`: the app as a login item through
  `SMAppService.mainAppService` (macOS 13+; the app needs 14.2) -
  register, unregister, status. Home's offer after a good session shows on
  a Mac again, in the Mac's words ("Open Polyglotic when you log in?",
  "Open at login"; Login Items in System Settings can turn it off), only
  in the packed app, as on Windows.
- **Proven where:** the port's rules on any OS (`LoginItem` over a faked
  service: on only while macOS says enabled, a refusal quiet and logged);
  on GitHub's Mac, the packed app's `--check-parity` (run 43884975285):
  ServiceManagement, Carbon and AVFoundation load in the ad hoc signed
  bundle; macOS said "not found" (3) before, "enabled" (1) once added -
  no approval asked - and "not registered" (0) once taken off. An app never
  added answers "not found": the app reads both as off.
- **Not proven:** a log-in after it - the runner can't log out and in. A
  status of "requires approval" (2) means macOS wants the learner's yes in
  Login Items first; the app then counts it as off.
- **Limits:** macOS opens a login item without arguments, so the app can't
  be told `--in-tray` as Windows' Run value tells it: on a Mac it opens
  with its window at log-in, and the offer's text says "It opens when you
  log in". Opening in the menu bar alone needs the app to see it was
  opened as a login item (the open event's `keyAELaunchedAsLogInItem`, if
  `SMAppService` sets it) - a project of its own.

## Updates by themselves (decision 0202)

[Velopack](decisions/0202-the-mac-updates-itself-through-velopack.md)
packs the portable zip for installation, the full package for updates
and the channel feed. [Distribution signing](decisions/0313-mac-distribution-signing.md)
adds a disk image with an Applications shortcut and requires Developer ID,
notarisation and Gatekeeper acceptance. The [identity check](decisions/0196-the-mac-release-is-signed-with-our-own-certificate.md)
compares designated requirements. Check permission prompts on a tester’s Mac.

**Historical evidence with the self-signed certificate.** These runs
on macOS 26 predate Developer ID.

- The release part (run 43872700892, version 0.1.6, nothing published):
  the full package (88.0 MB), the portable zip (85.6 MB) and the feed,
  with the version's notes; the zip's app verifies and has the built
  app's designated requirement (`identifier "io.polyglotic.desktop" and
certificate root = H"3517db95..."`); SHA256SUMS checked there and again
  on the PC, where `publish-mac.sh publish` (dry run) signed the feed with
  the feed's key and checked the signature.
- An update rehearsed (`tools/package/macos_update_rehearsal.sh`): the
  build packed as 0.0.1 and 0.0.2 into a feed in a folder, 0.0.1 unzipped
  into `~/Applications` and seen as installed by Velopack, 0.0.2 found and
  downloaded by the app, and applied by Velopack's UpdateMac at the next
  start ("Package version 0.0.2 applied successfully", run 43872700892),
  which then restarts the app through `open` with the same arguments.
  Run 43882120900 (2026-11-17) went through to the end: the restarted
  0.0.2 wrote its check, the updated app verifies (`codesign --verify
--deep --strict`), is still `Polyglotic Mac Signing` with the built
  app's designated requirement, has no quarantine attribute, and starts
  again as installed. The app's own stamp still says 0.0.1 there: the
  rehearsal packs one build twice, as Windows' does; Velopack's
  `sq.version` says 0.0.2. The self-signed copy failed `spctl` assessment
  but started without a quarantine attribute.

**Limits of the rehearsal**

- An update from a local folder skips the HTTPS feed signature check.
- In run 43907575317 macOS refused to create a translocated copy directly
  for a test. The [download check](#the-mac-as-a-learners-mac-decision-0243)
  now opens the quarantined app and checks the
  [move to Applications](decisions/0205-a-translocated-mac-app-moves-itself-to-applications.md).
  The rehearsal in the runner's home folder does not exercise an
  administrator prompt to replace an app owned by another user.
- Compare actual permissions and Keychain prompts across an upgrade on
  a tester's Mac. Finding a Keychain entry after an update does not
  demonstrate prompt-free access.

## The build's Python

**Done:** the macOS job pins its Python: `UV_PYTHON` (an exact version,
3.12.15 from 2026-11-20) with `UV_PYTHON_PREFERENCE=only-managed`, so uv
builds the venv - and PyInstaller packs - uv's own CPython
(python-build-standalone). `tools/package/macos_python.py` checks the pin
holds at the start of every run.

**Why:** 0.1.7 was packed with the runner image's python.org 3.12.10,
whatever version the image had that week. Its OpenSSL read roots only from
python.org's own folder, which GitHub's Mac has and a learner's Mac doesn't:
every learner's sign-in failed (decision 0236).

**Moving the pin:** by hand, with the lockfile's next refresh; the pack
part's `--check-tls` (no python.org folder) and `--check-install` prove the
new one.

## Intel Macs

**Not built.** What it takes, found 2026-11-17:

- **onnxruntime** is the only one of the app's packages with no Intel-Mac
  wheel: 1.23.2 (2025-10-27) was the last; 1.24 onwards are Apple silicon
  only. 1.23.2 gives exactly 1.31.1's speech probabilities on the app's
  own samples (every frame of `en.flac` and `zh.flac`, checked on Windows
  x64). Everything else has an x86_64 or universal2 wheel (PySide6,
  catap, sounddevice and PyNaCl universal2; numpy, soundfile and velopack
  x86_64).
- **A runner:** `macos-13` is gone (December 2025); `macos-15-intel` is
  GitHub's last Intel image, until fall 2027.
- **A channel:** protocol.md has only `macos-arm64-*`; an Intel build
  needs `macos-x64-alpha` added on the server first.
- **The build:** the layout's `libsndfile_arm64.dylib` per architecture,
  `pack.sh`'s `--runtime osx-x64`, and the Mac job on the Intel image.

## Caption windows over full-screen apps and every Space (decision 0201)

**Done.**

- The caption windows, the joined window, the lookup card, the settings
  popover and the dictation sign (Qt's tool windows, already `NSPanel`s)
  are set at the screen saver's level (1000),
  on every Space and every app's full-screen Space as an auxiliary, left
  in place by Mission Control, out of Command-`'s cycle, as non-activating
panels that don't hide when the app isn't active
(`platform/macos/on_top.py`, `MacOnTop`).
- Qt puts a window back at its own level when its flags change (locking
  hides and shows it), so the interface's `keep_on_top` sets them again
  each time it runs: when macOS says another app is active, the Space
  changed or one of the app's windows was shown or hidden (`FrontWatch`),
  and when a caption comes (at most once a second).
- The app is an accessory for its whole run: no Dock icon, no menu bar of
  its own, not in Command-Tab; the menu-bar icon opens Home, Settings and
  Quit (`LSUIElement` in the packed app's Info.plist; `MacOnTop` sets it
  when run from source). GitHub's Mac showed why it must be from the
  start: a window first shown while the app was in the Dock never joins a
  full-screen app's Space, even once the app is an accessory.
- Each of them shows although the app isn't the active one (Qt's
  `WA_MacAlwaysShowToolWindow`): Qt hides an inactive app's tool windows,
  and Polyglotic is never the active app while the learner is in a game
  or a video - the dictation sign never showed over TextEdit without it.
- Locked windows let clicks through (Qt's `WindowTransparentForInput` is
  `ignoresMouseEvents`).

**Proven on GitHub's Mac** (macOS 26.7, Apple silicon), by
`tools/macos_full_screen_checks.py` (the macOS job's `parity` part) against full-screen TextEdit,
reading macOS's window list (levels and order, never pictures):

- a caption window shown before TextEdit went full-screen, and one shown
  after, are on its Space above it (level 1000), and TextEdit stays in
  front and full-screen;
- with Qt's flags alone (the baseline) the window isn't there;
- locked (Qt hides and shows it again at its own level) it is set again
  and lets clicks through; unlocked, a click on it (System Events) leaves
  TextEdit in front and full-screen;
- a window first shown while the app was in the Dock never joins the
  full-screen Space, even after the app becomes an accessory; one first
  shown while it's an accessory does (why the app has no Dock icon);
- the packed app with `LSUIElement` packs, signs and passes
  `--check-install`.

**Not proven, and why:**

- **Games.** A game in its own full-screen Space is what TextEdit's
  full-screen proves; a game that captures the display
  (`CGDisplayCapture`, older or ported games in "exclusive" full-screen)
  draws above every window, and macOS gives no way over it. The runner has
  no games. Game Mode (macOS 14+) wasn't tried.
- **Several displays, Stage Manager, the notch.** The runner has one
  display.
- **A tooltip over a caption window** on a full-screen Space: Qt gives
  tooltips the screen saver's level itself, but not every Space.

## Esc and clicks elsewhere

**Done.** The `KeyState` port, as Windows has it (`platform/macos/keys.py`):
dictation's Esc cancels what isn't typed yet; a settings popover and the
pinned lookup card close on Esc or a click elsewhere, and the card goes
back on Backspace.

- Pressed since last asked: AppKit's global monitor
  (`addGlobalMonitorForEventsMatchingMask:handler:`), for presses that go
  to other apps. Only Esc, Backspace and "a mouse button" are kept; every
  other key is dropped as it arrives, nothing is logged, and nothing is
  consumed.
- Held now: a mouse button, from `CGEventSourceButtonState` (a press in
  the app's own windows, which the monitor doesn't hear).
- Only while asked about: the monitor comes with the first ask (dictation
  listening, a popover open, the card pinned - every 40-50 ms) and goes
  2 s after the last, at the next press it hears.

**Permissions:** none new.

- Mouse-downs need none.
- Key-downs reach the monitor only with **Accessibility**, which
  dictation's typing already asks for. Apple's `NSEvent` documentation:
  "Key-related events may only be monitored if accessibility is enabled
  or if your application is trusted for accessibility access".
- Without Accessibility, Esc and Backspace read as never pressed; clicks
  elsewhere still work.
- No **Input Monitoring**: no event tap, and the app never calls
  `CGEventSourceKeyState`.

**Proven on GitHub's Mac** (macOS 26.7.2 with Accessibility and Input Monitoring)

- `escape_cancels`: dictation listening (`ui.dictation.Dictating` on
  stand-ins for the mic and the server, the real `MacKeys`), TextEdit in
  front; System Events pressed Esc (key code 53) and the hold was
  cancelled ("cancelled" on the sign).
- `click_elsewhere`: a caption window's settings popover open with the
  real `MacKeys`; a click in TextEdit's window closed it. The monitor
  heard a left mouse-down. The click is cliclick's (from Homebrew), a
  real mouse event. System Events' `click at` isn't one: it moved no
  cursor and the monitor heard nothing (run 2), so the `click` check,
  which clicks the caption window that way, proves less than it seems.
- Quartz's key state (`CGEventSourceKeyState`) never saw System Events'
  Esc, whose down and up come back to back: polling can't catch it, and
  the monitor can.

**Not proven, and why:**

- **Esc without Accessibility, and without Input Monitoring, with a
  person.** The runner's processes have both, so it can't show which one
  macOS asks of a key monitor today. Apple's documentation names
  Accessibility, the one dictation already asks for.
- **Clicks on another display, or in a full-screen game.** The runner has
  one display and no games. The monitor hears mouse-downs on any display,
  per Apple's documentation, but that's untried.

## Dictation typing into other apps

**Done.**

- The words are typed into the app in front as Unicode key events
  (`CGEventKeyboardSetUnicodeString`, one character per key down and up,
  no modifiers on them so a Command still held isn't a shortcut), never
  through the clipboard (`platform/macos/text_input.py`). Only into the
  window that had the keyboard when the speech was cut: the front app's
  frontmost ordinary window, from macOS's window list (numbers, levels and
  owners only).
- macOS's Accessibility permission: asked by macOS's own box the first
  time dictation's key is taken during a run without it
  (`AXIsProcessTrustedWithOptions`). Until it's given nothing is typed,
  and the app says why (the `TypingPermission` port,
  `text_input.Permission`, None on Windows):
  - the sign says "Not allowed to type - see Settings > Dictation", for 5
    seconds rather than 2: it's something to do, not a passing word. The
    sign itself can't offer a button: it lets clicks through, so that the
    app being typed into keeps the keyboard and a full-screen game doesn't
    lose its Space;
  - Settings > Shortcuts & Dictation says Polyglotic isn't allowed to type into other
    apps and where to allow it (System Settings > Privacy & Security >
    Accessibility), with **Open System Settings**, which opens that pane
    (`x-apple.systempreferences:...?Privacy_Accessibility`). It asks
    macOS again (without its box) each time the page shows and whenever
    the sign says it, so the note goes once the permission is given.
- Dictation's key (`platform/macos/hold_key.py`): a key with modifiers
  through Carbon's `RegisterEventHotKey` (no permission, taken from other
  apps while held, down and up said by Carbon); a modifier alone - Right
  Command, the default ("right_ctrl": Qt's Ctrl is Command on a Mac) - from
  the modifiers' state, with another key pressed meanwhile read as a
  shortcut. No event tap: no Input Monitoring permission, nothing else
  typed passes through the app.
- Settings' key box reads a Mac's keys and writes them as a Mac does
  ("Right ⌘", "⌃⌘D") - its own pull request (#808).

**Proven on GitHub's Mac** (macOS 26.7 with Accessibility)

- "héllo 你好 😀 ok" typed into TextEdit, read back through Accessibility
  (TextEdit capitalised the first letter itself); `keyboard_window` is
  TextEdit's window;
- Control+Command+D registered through Carbon, pressed by System Events:
  down then up, and TextEdit got no "d"; a second taker of the same
  combination is refused (so "another app has it" is said);
- Left Command held alone (System Events): down then up, from the
  modifiers' state (its side's bit, 0x8, seen).
- Settings' "Open System Settings" (`text_input.Permission`): System
  Settings opened. Which pane it opened at
  wasn't read: asking System Settings timed out.

**Not proven, and why:**

- **The permission's box and a learner granting it.** The runner's
  processes already have Accessibility; no one can click the box there.
  Whether typing works at once after granting, or only after the app is
  started again, is unknown.
- **The permission across updates.** Check Accessibility after an
  update on a Mac where the user granted it. Comparing designated
  requirements alone does not exercise the permission dialog.
- **Right Command held by a person.** System Events can't press one side
  of a modifier; Left Command alone was pressed instead. That macOS's
  modifier state has each side's bit is Apple's documented `NX_DEVICE*`
  masks.
- **A shortcut begun before the key** (C held, then Right Command):
  Windows sees C still down; a Mac without Input Monitoring can't read
  other keys' state, so it starts dictation and the hold is dropped if
  short.
- **The app's own hotkeys as dictation's key.** Settings refused Ctrl+Alt+
  L, P and H as on Windows; a Mac's hotkeys are Control+Command, and
  Carbon refuses a second taker, so such a key was said to be "another
  program's". Fixed in its own pull request (#815):
  on a Mac, ⌃⌘L, P and H are refused as the app's own.
- **Apps that ignore Unicode key events** (some games, remote desktops,
  terminals in raw mode) - as on Windows, they get nothing.

## The Mac as a learner's Mac (decision 0243)

After explicit approval for [macOS qualification](../.github/workflows/macos.yml),
select the checks needed. Record the inputs alongside the results. A
failure in the checks below fails the job. An unknown result identifies
a measurement the runner could not make.

- `learner` changes and restores settings from source. Check the
  [sweep evidence](../tools/macos_sweep_evidence.py) for errors or
  controls that failed to return to their original state.
- With `pack` or `release` and `keep_app` off, `learner` also runs
  [bundle checks](../tools/macos_learner_checks.py) with developer tools
  hidden. Check linkage, the quarantined download, the signature and
  Gatekeeper verdict. A Developer ID build must open normally. Look for
  the translocated launch, the move offer, the move to Applications and
  a restart free of quarantine. A fresh user runs `--check-install` and
  [`--check-tls`](decisions/0236-a-mac-trusts-the-roots-macos-ships.md).
- Under the same conditions, the [published-release check](../tools/package/macos_update_from_release.sh)
  starts with the published zip and updates through a local feed.
  Inspect the restarted version, settings, Keychain entry and designated
  requirement. The separate `updates` input rehearses two local versions.
- `parity` checks [sound playback](../tools/macos_parity_checks.py)
  for silence, clipping, level, length and pitch. Inspect the
  [full-screen checks](../tools/macos_full_screen_checks.py) for window
  levels, resizing, hover with another app in front and popover placement.

See [0243](decisions/0243-the-mac-is-checked-as-a-learners-mac.md) for
the release rationale. The development repository also offers
[individual desktop integration scenarios](macos-qa.md).

**Known timing issue.** On GitHub's Mac a word
of a reading is told 0.10-0.17 s late (`test_speaking.py`'s word-timing
test, xfail there): its waits oversleep on the runner.

**Outside these checks.** A live captioning session requires a validation
invite. The fresh account has no GUI session. Only a test build can
emulate Open Anyway after a refused launch.

## What still needs a person

What GitHub's Mac can't judge. Each is a two-minute item in a preview's
what-to-try, not a test of everything:

1. **The trackpad and the cursor:** drag a caption window's corner and each
   edge with the trackpad, with a video in front. Does a resize cursor
   show? Does the size stay after quitting and starting again?
2. **Retina:** look at a caption window and the lookup card side by side
   with another app's text. Is the text as sharp?
3. **Real speakers and your ear:** press "Say it" on a common Chinese word,
   then on a phrase, through the Mac's own speakers. Is it the word, at a
   natural pace, not clipped or tinny?
4. **A full-screen video app:** play a video full screen (Safari, YouTube
   or IINA), open the caption window's settings and the language chip over
   it. Do they stay in front, and does the video stay full screen?
