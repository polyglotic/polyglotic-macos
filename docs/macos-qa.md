# Run macOS desktop integration on GitHub's Macs

Both the development repository and the macOS snapshot can dispatch
[macOS](../.github/workflows/macos.yml) for [qualification](macos.md#the-mac-as-a-learners-mac-decision-0243).
The snapshot disables the separate desktop integration workflow.

## Individual scenarios

In the development repository, open [macOS desktop integration](../.github/workflows/macos-deep-qa.yml) in Actions
and select **Run workflow** on the branch under review. Choose
`macos-15` or `macos-26` (default) and one scenario. Each run gets its
own GitHub-hosted Apple silicon desktop.

| Scenario                 | What it checks                                   | Evidence under `out/`         |
| ------------------------ | ------------------------------------------------ | ----------------------------- |
| `windows` (default)      | Moving and resizing windows, focus and shortcuts | `windows/`                    |
| `audio-permission`       | Recording permission denial and recovery         | `permission/`                 |
| `capture-choice`         | Source changes while listening                   | `capture-choice/`             |
| `settings`               | Changing and restoring preferences               | `settings/`                   |
| `bundle`                 | Installation, login items and updates            | `bundle/`                     |
| `ui-lab-en`, `ui-lab-zh` | English or Chinese interface states              | `ui-lab/en/`, `ui-lab/zh_CN/` |

Download `desktop-<runner>-<scenario>-<run ID>` from the run summary
within one day. The workflow uploads the contents of `out/` even after
a scenario fails unless the job was cancelled. Keep the evidence with
the review and check the individual measurements.

The broader [macOS workflow](../.github/workflows/macos.yml) includes
full-screen checks under `parity` and BlackHole checks under `capture`.
For focused runs in a disposable hosted job, after installing dependencies
and building translations, these probes also have direct entry points.

```sh
uv run --no-sync python -m tools.macos_full_screen_checks out/full-screen.json
uv run --no-sync python -m tools.macos_audio_qa out/audio
bash tools/package/macos_preview_qa.sh preview
```

The capture-choice probe also runs in a disposable hosted Windows job
with `uv run --no-sync python -m tools.capture_choice_qa out/capture-choice`.

## Window checks

The real desktop entry point opens Cocoa windows, with a loopback server, sample dictionaries, a synthetic beta account and replay audio. The harness sends system mouse events. Programmatic geometry positions a window before each trial. Only the Quartz drag changes its geometry during the measurement. The main and transcript windows have native frames. Caption windows handle their own drags. Tests use logical screen points, record the screen size, and check all four frame coordinates to a tolerance of two points.

Open `windows/steps.json`. Each row names the app's widget grab and a JPEG of the hosted desktop, the expected behavior, and the observed geometry. A missing picture fails the check. Caption and joined window drags also check the geometry the app intends to save. Full-width inward drags cover the case where the minimum size leaves no room to shrink. The menu-bar journey checks AppKit visibility, minimization, focus, active Space and full-screen state with no click. Inspect the desktop picture for occlusion and clipping. Other steps verify the email challenge and code with a stand-in, inspect missing glyphs and selected faces for each caption script, and read the exact F8 and dictation text from a temporary TextEdit document. The permission scenarios feed denials to the interface. The native audio probe uses the runner's existing permissions.

For a shorter window run, pass `geometry`, `status`, or `anki` after the output directory. The cursor check samples the WindowServer cursor image while the app is active and checks a visible directional handle while Finder owns the pointer. The audio-permission scenario plays a generated clip, leaves the native recording permission denied, opens the recovery pane and saves content-free tap counters. The capture-choice scenario measures applied source plans and listening sessions during app enumeration and deliberate source changes.

A current TCC grant is required to establish positive system capture. Record the OS version, the denial or grant, and the actual measurements with the result.

The UI lab runs each state in a fresh Cocoa process. A state that throws, times out, or fails its visual checks is recorded in `ui-lab/<language>/states.json`. Each completed state has its own PNG and detailed JSON. On Cocoa the sign-out question uses a native alert. The runner photographs that alert, checks both localized AppKit buttons, activates Cancel and verifies the result. The two slide-animation states explicitly use the motion-enabled preference because the hosted Mac enables Reduce Motion. Compare an English picture with the corresponding Windows picture in [the Windows CI set](../tools/ui_lab/goldens/gpubox/). Timing budgets and pixel differences across operating systems are separate from missing controls or illegible text.

The bundle job uses the packaging build and a local two-version update feed on the disposable runner. It downloads the dictionaries from their pinned sources, signs the build ad hoc, runs the install and login-item checks, and rehearses an update. The evidence contains reports.

The separate `macos_preview_qa.sh` command returns an ad hoc signed `Polyglotic Preview.app` in a zip, its SHA-256, the preview bundle identity and window measurements from launching the extracted copy. Its Keychain service, data, cache and instance lock are separate. Application updates are disabled for the preview. The package script runs only in a disposable hosted checkout.

For a preview to distribute, follow [0313](decisions/0313-mac-distribution-signing.md)
in the macOS workflow. Its `keep_app` path produces a Developer ID
signed, notarised download.
