"""Plan and switch audio sources and track per-app capture trials."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.listening.sources import (
    EVERYTHING_ELSE,
    MIC,
    SAMPLE,
    WHOLE_SYSTEM,
    Capture,
    Source,
    SourceId,
    capture_of,
)
from polyglotic_desktop.main.hub_pickers import capturing_apps
from polyglotic_desktop.ports.capture import (
    AppCaptureSupport,
    AppCaptureTrial,
    AppList,
    AudioCapture,
    PlayingApp,
    SourceCategory,
    TrialOutcome,
)
from polyglotic_desktop.ui.settings import AppSettings, Settings
from polyglotic_desktop.ui_next.os_words import pc_mac_or_linux
from polyglotic_desktop.ui_next.views.caption_window import LIMIT

if TYPE_CHECKING:
    from polyglotic_desktop.platform.audio_buffer import AudioBuffer
    from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline

log = logging.getLogger("polyglotic_desktop.main")


def _tr_app(text: str) -> str:
    """A source's own name, as today's interface translates it."""
    return QApplication.translate("DesktopApp", text)


@dataclass(frozen=True)
class SourcePlan:
    """What to capture: the apps picked that are open (each by process id -
    its name stays on this PC), everything the PC plays (`whole_system`),
    or neither (nothing picked yet, or no app picked is open); everything
    else the PC plays beside the one app picked (`everything_else`): that
    app left out while it's open, else the whole system's audio; and the
    mic."""

    apps: tuple[tuple[int, str, SourceCategory], ...]
    whole_system: bool
    mic: bool
    everything_else: bool = False


def plan_sources(
    value: AppSettings, apps: list[PlayingApp], per_app: bool
) -> SourcePlan:
    """The sources the settings ask for. Nothing while nothing is chosen
    to caption (a new learner's is everything the PC plays: polyglotic-hq
    484). Everything the PC plays when it's chosen, or
    picked apps Windows can't capture on their own (Windows 10); otherwise
    each app picked that's open - one that isn't joins when it opens -
    and everything else beside the one app, if it's on. The mic follows
    its own switch.

    Of several processes of one app, the same one each time, whatever
    order Windows lists them in: one playing before one that isn't, then
    the lowest process id - a different one would restart the source."""
    if not value.source_chosen:
        return SourcePlan((), False, value.caption_mic)
    if value.whole_system or not per_app:
        return SourcePlan((), True, value.caption_mic)
    found = []
    # Home adds no fourth app. An older saved list may be longer, but only
    # the first LIMIT have windows and can be captured.
    for name in value.apps[:LIMIT]:
        app = min(
            (a for a in apps if a.name == name),
            key=lambda a: (not a.playing, a.process_id),
            default=None,
        )
        if app is not None:
            found.append((app.process_id, app.name, app.category))
    return SourcePlan(
        tuple(found), False, value.caption_mic, value.captions_everything_else
    )


TRIAL_CHECK_MS = 1000
"""How often a trial of capturing apps one by one is asked how it went."""


def apps_one_by_one(
    support: AppCaptureSupport, fell_back: Mapping[str, str], here: Mapping[str, str]
) -> bool:
    """Whether apps are captioned one by one on this PC (decision 0076):
    where Windows promises it; where it may (Windows 10 version 2004 and
    later) unless it failed here before (`fell_back`: the Windows build and
    the app's version it failed with, and why) and both are as they were
    (`here`) - a Windows update or an app update tries again; never where
    it can't (everything the PC plays)."""
    if support is AppCaptureSupport.YES:
        return True
    if support is AppCaptureSupport.NO:
        return False
    return not fell_back or any(fell_back.get(k) != v for k, v in here.items())


def app_capture_line(
    support: AppCaptureSupport,
    build: str,
    on: bool,
    outcome: TrialOutcome | None = None,
    fell_back: Mapping[str, str] | None = None,
) -> str:
    """The log's line on capturing apps one by one (decision 0076):
    Windows' build, whether it was tried, and whether it worked or why not
    - Windows' code, never an app's name. Content-free: it says what the
    first Windows 10 tester's PC did. Without a Windows build (a Mac,
    Linux) it names none: on Linux one app alone isn't there yet (550)."""
    if not build:
        start = "capturing apps one by one: "
        if support is AppCaptureSupport.NO:
            return start + "not on this OS yet"
    else:
        start = f"capturing apps one by one: Windows build {build}, "
    if support is AppCaptureSupport.YES:
        return start + "promised"
    if support is AppCaptureSupport.NO:
        return start + "not tried (Windows before version 2004)"
    if outcome is not None:
        if outcome.worked:
            return start + "tried: it worked"
        return start + f"tried: it failed ({outcome.why}), everything the PC plays now"
    if on:
        return start + "trying"
    why = (fell_back or {}).get("why", "")
    return start + f"not tried: it failed here before ({why})"


class AppsOneByOne(QObject):
    """Whether apps are captioned one by one on this PC (`on`) - and,
    where Windows doesn't promise it (Windows 10 version 2004 to 22H2:
    decision 0076), trying it: the captures tell `trial` what they find.
    If it fails, it's everything the PC plays from then on, remembered in
    the settings for this Windows update and this version of the app (an
    update of either tries again, as does `try_again`); `changed` says so.
    `line` is the log's line on it, the latest."""

    changed = Signal()

    def __init__(
        self,
        support: AppCaptureSupport,
        settings: Settings,
        build: str,
        app_version: str,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.support, self._settings = support, settings
        self._build = build
        self._here = {"windows": build, "app": app_version}
        fell_back = settings.value.app_capture_fell_back
        self.on = apps_one_by_one(support, fell_back, self._here)
        self.trial: AppCaptureTrial | None = None
        self._watch = QTimer(self, interval=TRIAL_CHECK_MS)
        self._watch.timeout.connect(self.check)
        if self.on and support is AppCaptureSupport.TRY:
            self._start_trial()
        self._say(app_capture_line(support, build, self.on, None, fell_back))

    @property
    def fell_back(self) -> bool:
        """Tried here, and Windows couldn't capture one app alone."""
        return self.support is AppCaptureSupport.TRY and not self.on

    def _start_trial(self) -> None:
        from polyglotic_desktop.platform.capture_restarts import Trial

        self.trial = Trial()
        self._watch.start()

    def _say(self, line: str) -> None:
        self.line = line
        log.info("%s", line)

    def check(self) -> None:
        """How the trial went, once a capture has shown: it worked (said
        in the log), or everything the PC plays from now on."""
        outcome = self.trial.outcome if self.trial is not None else None
        if outcome is None:
            return
        self._watch.stop()
        self._say(app_capture_line(self.support, self._build, True, outcome))
        if outcome.worked:
            return
        self.on, self.trial = False, None
        self.changed.emit()
        self._settings.update(app_capture_fell_back={**self._here, "why": outcome.why})

    def try_again(self) -> None:
        """Apps one by one again, after it failed here: tried afresh."""
        if not self.fell_back:
            return
        self.on = True
        self._start_trial()
        self._say(app_capture_line(self.support, self._build, True))
        self.changed.emit()
        self._settings.update(app_capture_fell_back={})


def fell_back_text() -> str:
    """What the learner is told, once, when capturing apps one by one
    failed on this PC (decision 0076)."""
    return pc_mac_or_linux(
        _tr_app(
            "Windows on this PC couldn't caption one app alone, so Polyglotic"
            " captions everything the PC plays. You can try apps again on Home."
        ),
        _tr_app(
            "This Mac couldn't caption one app alone, so Polyglotic captions "
            "everything the Mac plays. You can try apps again on Home."
        ),
        _tr_app(  # Linux: the sound server, not Windows (571)
            "This PC couldn't caption one app alone, so Polyglotic captions "
            "everything the PC plays. You can try apps again on Home."
        ),
    )


class Sources:
    """The pipeline's sources, following the settings: each app picked
    (with everything else the PC plays beside one), or everything the PC
    plays, and the mic - each a source of its own, with its own speech
    detection and timing.

    A change starts and stops only what changed: an app picked closing, or
    opening again, leaves the other sources as they were (speech in
    progress included). Each app keeps one source id while the app runs -
    `app-1`, `app-2`, ... in the order they were first captured, never its
    name (protocol.md, `source.id`); `ids` maps the app's name to it, on
    this PC only. `on_change` is told, after each change, each app's
    source id, name and what it's called on screen (its public name if
    it's a known app) - for its captions' labels; `on_capture`, what is
    captured now - the mode, how many apps, the mic - for the listening
    session's usage statistics (polyglotic-hq project 134).

    **Everything else** (polyglotic-hq DECISIONS.md #59) is captured
    leaving its one app out (`everything_else_capture`, by the app's
    process id), so nothing is heard twice; while that app isn't open, it
    is everything the PC plays - and it restarts, leaving the app out,
    when the app opens (or closes again).

    **The app's own sound** (a looked-up word said aloud, polyglotic-hq
    286): everything the PC plays, everything else and the mic can hear it,
    so they're added as hearing the app (`hears_the_app`) and are silent
    while it plays (`SpeechPipeline.hush`); an app on its own never hears
    it, nor does the sample.

    **Nothing is captured while signed out** (`signed_in`): audio is taken
    only to serve the learner, and a signed-out app serves nothing - it
    starts on signing in (polyglotic-hq 137; before, an app added on a
    first run left at "Not signed in" was captured and run through speech
    detection, 133).

    **The sample** (polyglotic-hq 176): while it's on (`play_sample`) -
    and nothing else is chosen - the recording `sample_capture` makes is a
    source of its own (SAMPLE), started again each time it's turned on.
    Played to its end (`sample_done`), `end_sample` turns it off and keeps
    its window for lookups (`sample_kept`) until an app is chosen, or it's
    tried again or closed (polyglotic-hq 208)."""

    def __init__(
        self,
        pipeline: SpeechPipeline,
        apps: AppList,
        per_app: bool | AppsOneByOne,
        app_capture: Callable[[int, str], AudioCapture],
        system_capture: Callable[[str | None], AudioCapture],
        mic_capture: Callable[[str | None], AudioCapture],
        on_change: Callable[[dict[SourceId, tuple[str, str]]], None] | None = None,
        on_capture: Callable[[Capture], None] | None = None,
        signed_in: bool = True,
        *,
        everything_else_capture: Callable[[int], AudioCapture],
        sample_capture: Callable[[], AudioCapture | None] | None = None,
    ) -> None:
        self.pipeline = pipeline
        self.signed_in = signed_in
        self._value: AppSettings | None = None  # the settings last followed
        self.on_change = on_change
        self.on_capture = on_capture
        self.apps = apps
        self._capture_mode = per_app
        self._app_capture = app_capture
        self._system_capture = system_capture
        self._mic_capture = mic_capture
        self._everything_else_capture = everything_else_capture
        self._sample_capture = sample_capture
        self.sample_on = False
        self.sample_kept = False  # ended, its window kept for lookups (208)
        self._sample: AudioCapture | None = None  # the one playing, if any
        self._samples = 0  # times turned on: each is a capture of its own
        self.plan: SourcePlan | None = None
        self.ids: dict[str, SourceId] = {}
        self._titles: dict[str, str] = {}  # an app's name -> on screen
        self._captured_apps: dict[str, PlayingApp] = {}
        self._running: dict[SourceId, tuple[tuple[object, ...], AudioBuffer]] = {}
        self._categories: dict[SourceId, SourceCategory] = {}
        self._reference: AudioBuffer | None = None  # what the PC played, for the mic
        self._devices: tuple[str | None, str | None] = (None, None)
        """The speakers and mic chosen when last followed (372)."""

    @property
    def per_app(self) -> bool:
        return capturing_apps(self._capture_mode)

    def mic_peak(self) -> float | None:
        """The mic's loudest sample over the last tenth of a second, while
        it's captured (Home's level meter, polyglotic-hq 372); else None."""
        running = self._running.get(MIC)
        return running[1].peak() if running is not None else None

    def category_of(self, name: str) -> SourceCategory | None:
        """The category of the app called `name`, if it is captured now."""
        apps = self.plan.apps if self.plan is not None else ()
        return next((c for _, n, c in apps if n == name), None)

    def category_of_source(self, source_id: SourceId) -> SourceCategory:
        """The category of the source captured as `source_id` (the last it
        was captured as), else `other`."""
        return self._categories.get(source_id, SourceCategory.OTHER)

    def app_of(self, source_id: str) -> PlayingApp | None:
        """The last identity recorded for this source, for local History."""
        for name, sid in self.ids.items():
            if sid == source_id:
                return self._captured_apps.get(name) or PlayingApp(
                    0, name, False, self.category_of_source(sid)
                )
        return None

    def app_id(self, name: str) -> SourceId:
        """The source id of the app called `name`: the same each time it's
        captured while Polyglotic runs."""
        if name not in self.ids:
            self.ids[name] = SourceId(f"app-{len(self.ids) + 1}")
        return self.ids[name]

    def captured_now(self) -> tuple[SourceId, ...]:
        """The sources captured now, in the order they started (the mic's
        too): whom re-speaking can be for (polyglotic-hq 567)."""
        return tuple(self._running)

    def shown(self) -> dict[SourceId, tuple[str, str]]:
        """Each app captured since Polyglotic started: its source id ->
        (its name, what it's called on screen)."""
        return {
            source_id: (name, self._titles.get(name, name))
            for name, source_id in self.ids.items()
        }

    @property
    def sample_shown(self) -> bool:
        """The sample's window shows: while it plays, and after its end."""
        return self.sample_on or self.sample_kept

    @property
    def sample_done(self) -> bool:
        """The sample has played to its end and the speech detector has
        nothing of it under way: its last sentence is finished (each sample
        ends in silence - tests/test_sample.py). Time to end it."""
        capture = self._sample
        return (
            self.sample_on
            and capture is not None
            and capture.capturing is None
            and SAMPLE not in self.pipeline.hearing()
        )

    def play_sample(self, on: bool) -> None:
        """The sample on - from its start - or off (its window too)."""
        changed = self.sample_kept or on != self.sample_on
        self.sample_kept = False
        if not changed:
            return
        self.sample_on = on
        self._samples += on
        if self._value is not None:
            self.follow(self._value, again=True)

    def end_sample(self) -> None:
        """The sample has played to its end: off, its window kept for
        lookups (polyglotic-hq 208, 203's option B)."""
        if self.sample_on:
            self.play_sample(False)
            self.sample_kept = True

    def set_signed_in(self, signed_in: bool) -> None:
        """Signed in (capture follows the settings) or out (nothing is
        captured). Signed out, the sample stops and its window goes, as an
        app's does: it isn't in the plan, so an unchanged plan left it
        playing aloud, captioned by nothing (polyglotic-hq 223)."""
        if signed_in != self.signed_in:
            self.signed_in = signed_in
            gone = not signed_in and self.sample_shown
            if gone:
                self.sample_on = self.sample_kept = False
            if self._value is not None:
                self.follow(self._value, again=gone)

    def follow(self, value: AppSettings, again: bool = False) -> None:
        """Capture as `value` says - `again`: even if its plan is the same
        (the sample turned on or off)."""
        self._value = value
        if value.source_chosen and self.sample_shown:
            self.sample_on = False  # an app (or the PC) chosen: the sample's done
            self.sample_kept = False
            again = True
        per_app = self.per_app
        wants_apps = per_app and not value.whole_system and value.apps
        apps = self.apps.playing_apps() if wants_apps and self.signed_in else []
        plan = (
            plan_sources(value, apps, per_app)
            if self.signed_in
            else SourcePlan((), False, False)
        )
        for app in apps:
            self._titles[app.name] = app.title
        by_process = {(app.process_id, app.name): app for app in apps}
        for process_id, name, _ in plan.apps:
            self._captured_apps[name] = by_process[process_id, name]
        # another speaker or mic chosen (372): the same plan, captured anew
        devices = (value.speaker_device, value.mic_device)
        if plan == self.plan and devices == self._devices and not again:
            return
        self.plan, self._devices = plan, devices
        if self.on_capture is not None:
            self.on_capture(
                capture_of(
                    value.source_chosen,
                    plan.whole_system,
                    len(plan.apps),
                    plan.mic,
                    plan.everything_else,
                )
            )
        # what each source captures: a change of it restarts the source
        wanted: dict[SourceId, tuple[object, ...]] = {}
        apps_wanted: dict[SourceId, tuple[int, str, SourceCategory]] = {}
        for process_id, name, category in plan.apps:
            source_id = self.app_id(name)
            wanted[source_id] = ("app", process_id, name)
            apps_wanted[source_id] = (process_id, name, category)
        # a device chosen (polyglotic-hq 372) is part of what a source
        # captures: choosing another restarts it on that one
        if plan.whole_system:
            wanted[WHOLE_SYSTEM] = ("system", value.speaker_device)
        # everything else leaves its one app out while it's open (by process id)
        left_out = plan.apps[0][0] if plan.everything_else and plan.apps else None
        if plan.everything_else:
            wanted[EVERYTHING_ELSE] = (
                "everything_else",
                left_out,
                value.speaker_device if left_out is None else None,
            )
        if self.sample_on and self.signed_in and self._sample_capture is not None:
            wanted[SAMPLE] = ("sample", self._samples)
        if plan.mic:
            # the mic is checked for bleed against what the PC played
            # (decision 0004): the whole system's own audio, or a reference
            wanted[MIC] = (
                "mic",
                plan.whole_system,
                value.mic_device,
                value.speaker_device,
            )
        for source_id, (what, _) in tuple(self._running.items()):
            if wanted.get(source_id) == what:
                continue
            self.pipeline.remove_source(source_id)
            del self._running[source_id]
            if source_id == SAMPLE:
                self._sample = None
        if MIC not in self._running and self._reference is not None:
            self.pipeline.remove_reference(self._reference)
            self._reference = None
        for source_id, what in wanted.items():
            if source_id in self._running:
                continue
            if source_id in apps_wanted:
                process_id, name, category = apps_wanted[source_id]
                source = Source(source_id, category)
                capture = self._app_capture(process_id, name)
                buffer = self.pipeline.add_source(source, capture)
                self._categories[source_id] = category
            elif source_id == SAMPLE:
                assert self._sample_capture is not None
                sample = self._sample_capture()
                if sample is None:  # none in the language learned
                    continue
                self._sample = sample
                source = Source(SAMPLE, SourceCategory.OTHER)
                self._categories[SAMPLE] = SourceCategory.OTHER
                buffer = self.pipeline.add_source(source, sample)
            elif source_id in (WHOLE_SYSTEM, EVERYTHING_ELSE):
                source = Source(source_id, SourceCategory.SYSTEM)
                self._categories[source_id] = SourceCategory.SYSTEM
                capture = (
                    self._system_capture(value.speaker_device)
                    if source_id == WHOLE_SYSTEM or left_out is None
                    else self._everything_else_capture(left_out)
                )
                buffer = self.pipeline.add_source(source, capture, hears_the_app=True)
            else:
                system = self._running.get(WHOLE_SYSTEM)
                if system is None:
                    self._reference = self.pipeline.add_reference(
                        self._system_capture(value.speaker_device)
                    )
                    reference = self._reference
                else:
                    reference = system[1]
                mic = Source(MIC, SourceCategory.MIC)
                buffer = self.pipeline.add_source(
                    mic,
                    self._mic_capture(value.mic_device),
                    reference,
                    hears_the_app=True,
                )
            self._running[source_id] = what, buffer
        if self.on_change is not None:
            self.on_change(self.shown())
        log.info(
            "capturing %s%s%s",
            f"{len(plan.apps)} app(s)" if not plan.whole_system else "everything",
            " and everything else" if plan.everything_else else "",
            " and the mic" if plan.mic else "",
        )
