"""Connect hold-to-dictate to the microphone, caption feed and listening session."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from polyglotic_desktop.core.listening.caption_hold import CaptionResults
from polyglotic_desktop.core.listening.dictation import Said, dictated_text
from polyglotic_desktop.core.listening.dictation_keys import DictationKey
from polyglotic_desktop.core.listening.hotkeys import HotkeyScope, default_scope
from polyglotic_desktop.core.listening.sources import MIC
from polyglotic_desktop.main.hotkeys import (
    DictationKeyHeld,
    LocalDictationKey,
    type_in_app,
)
from polyglotic_desktop.platform.dictation_mic import DictationMic
from polyglotic_desktop.ui.dictation import Dictating, HeldCaptions
from polyglotic_desktop.ui_next.dictation_key import key_words
from polyglotic_desktop.ui_next.dictation_sign import DictationSign

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication

    from polyglotic_desktop.core.listening.captions import CaptionUpdate
    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.main.host import OsAdapters
    from polyglotic_desktop.main.hub import Hub
    from polyglotic_desktop.main.qt_listener import QtListener
    from polyglotic_desktop.main.sources import Sources
    from polyglotic_desktop.main.speech_queue import SpeechQueue
    from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
    from polyglotic_desktop.ports.system import HoldKey
    from polyglotic_desktop.ui.app import DesktopApp


@dataclass(frozen=True)
class Dictation:
    controller: Dictating
    mic: DictationMic
    key: DictationKeyHeld
    key_box: Callable[[bool], None]
    follow: Callable[[], None]


def start_dictation(
    sources: Sources,
    *,
    app: QApplication,
    desktop: DesktopApp,
    hub: Hub,
    system: OsAdapters,
    pipeline: SpeechPipeline,
    listener: QtListener,
    speech_queue: SpeechQueue,
    mic_held: Callable[[bool, float], None],
    signed_in: Callable[[], bool],
    follow_demand: Callable[[bool, bool], None],
) -> Dictation:
    settings_page = hub.settings

    def dictation_session(wanted: bool) -> bool:
        if wanted and not signed_in():
            return False
        follow_demand(sources.sample_on, wanted or dictating.session_wanted)
        return True

    def captions_for_hold(
        source: SourceId,
        start: float,
        text: Callable[[tuple[CaptionUpdate, ...]], str],
    ) -> HeldCaptions | None:
        span = pipeline.watch_captions(source, start)
        if span is None:
            return None
        return HeldCaptions(
            CaptionResults(source),
            lambda end: pipeline.finished_captions(span, end),
            lambda: pipeline.unwatch_captions(span),
            lambda: pipeline.caption_level(source),
            text,
        )

    def mic_captions(start: float) -> HeldCaptions | None:
        if not desktop.settings.value.caption_mic:
            return None

        def text(updates: tuple[CaptionUpdate, ...]) -> str:
            return dictated_text(
                [
                    dictated_text(
                        [clause.original for clause in update.clauses],
                        update.language,
                    )
                    for update in updates
                ],
                None,
            )

        return captions_for_hold(MIC, start, text)

    dictation_mic = DictationMic(
        lambda: system.mic_capture(desktop.settings.value.mic_device)
    )

    def type_dictated_text(text: str, target: int) -> bool:
        key = DictationKey.parse(desktop.settings.value.dictation_key)
        if key is not None and key.types:
            return system.window_is_ours(target) and type_in_app(text)
        return system.type_text(text)

    dictating = Dictating(
        desktop.settings,
        dictation_mic,
        speech_queue.dictation_send,
        system.type_text,
        system.keyboard_window,
        system.keys,
        dictation_session,
        clock=time.perf_counter,
        parent=desktop,
        mic_held=mic_held,
        forget_unsent=speech_queue.dictation_forget,
        share_captions=mic_captions,
        type_text_for=type_dictated_text,
        typing_allowed=(
            permission.allowed
            if (permission := system.typing_permission) is not None
            else lambda: True
        ),
    )
    desktop.connection_changed.connect(
        lambda state, _retry_in: dictating.connection_changed(state)
    )
    dictating.connection_changed(desktop.connection)
    listener.dictated = dictating.answered
    dictation_sign = DictationSign()
    dictating.sign_changed.connect(dictation_sign.show_state)
    desktop.feed.received.connect(dictating.caption_received)
    desktop.feed.applied.connect(dictating.caption_applied)
    desktop.feed.dropped.connect(dictating.caption_dropped)
    if system.typing_permission is not None:
        settings_page.typing_allowed = system.typing_permission.allowed
        settings_page.typing_settings_wanted.connect(
            system.typing_permission.open_settings
        )

        def typing_not_allowed(state: str, _level: float) -> None:
            if state == Said.NOT_ALLOWED.value:  # Settings > Dictation says where
                settings_page.show_typing_permission()

        dictating.sign_changed.connect(typing_not_allowed)

    def dictation_binding(key: str) -> HoldKey:
        parsed = DictationKey.parse(key)
        if parsed is not None and default_scope(parsed) is HotkeyScope.APP:
            return LocalDictationKey(
                app, parsed, dictating.key_down, dictating.key_up, dictating.key_other
            )
        return system.hold_key(
            key, dictating.key_down, dictating.key_up, dictating.key_other
        )

    dictation_key = DictationKeyHeld(dictation_binding)
    dictation_was_on = desktop.settings.value.dictation

    def follow_dictation() -> None:
        """Follow ordinary microphone dictation's enabled state and key."""
        nonlocal dictation_was_on
        value = desktop.settings.value
        changed = dictation_key.follow(
            system.dictation and value.dictation, value.dictation_key
        )
        if changed and not value.dictation:
            dictating.stop()
        words = key_words(value.dictation_key)
        desktop.show_dictation_key(words)
        dictation_sign.key = words
        if system.dictation and value.dictation and not dictation_was_on:
            dictation_sign.show_hint()
        dictation_was_on = value.dictation
        settings_page.show_dictation(
            value.dictation, value.dictation_key, dictation_key.taken
        )
        settings_page.show_typing_permission()

    def dictation_key_box(listening: bool) -> None:
        dictation_key.box_listening = listening
        follow_dictation()

    def dictation_key_wanted(wanted: str) -> None:
        """A key pressed in Settings: kept if another program doesn't have
        it - else the one before is, and Settings says so."""
        value = desktop.settings.value
        if dictation_key.try_key(wanted, value.dictation):
            desktop.settings.update(dictation_key=wanted)
        else:
            settings_page.dictation_key_not_taken(wanted)
            follow_dictation()  # the key before, again

    settings_page.dictation_changes.connect(
        lambda changes: desktop.settings.update(**changes)
    )
    settings_page.dictation_key_wanted.connect(dictation_key_wanted)
    desktop.hotkeys_settings_wanted.connect(hub.open_hotkeys_settings)
    follow_dictation()
    if not system.dictation:
        desktop.offer_dictation(False)

    return Dictation(
        dictating, dictation_mic, dictation_key, dictation_key_box, follow_dictation
    )
