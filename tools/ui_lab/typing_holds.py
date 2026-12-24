"""The caption window as fresh captions arrive during mic and F8 holds."""

from tests.ui.test_dictating import StandInMic

from polyglotic_desktop.core.listening.caption_hold import CaptionResults
from polyglotic_desktop.core.listening.sources import MIC
from polyglotic_desktop.ui.dictation import Dictating, HeldCaptions
from polyglotic_desktop.ui.settings import Settings
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.dictation_sign import DictationSign
from tools.recorded_captions import APP, ZH, clause, finished
from tools.ui_lab.caption_window import window
from tools.ui_lab.lab import Lab, State

METER_LEVEL = 0.64
"""Fraction of the meter lit in the held, speaking fixture."""


def _during_hold(lab: Lab) -> CaptionWindow:
    source = APP
    shown = window(lab, captions=0, source=source, show_mic=True)
    sign = DictationSign()
    sign.setParent(shown, sign.windowFlags())
    share = HeldCaptions(
        CaptionResults(MIC),
        lambda _end: None,
        lambda: None,
        lambda: METER_LEVEL,
        lambda updates: (
            " ".join(clause.original for update in updates for clause in update.clauses)
            + " "
        ),
    )
    recorder = StandInMic()
    typing = Dictating(
        Settings(None, parent=shown),
        recorder,
        lambda _request, _audio: None,
        lambda _text: True,
        lambda: 1,
        lambda _key: False,
        lambda _wanted: True,
        parent=shown,
        share_captions=lambda _start: share,
    )
    typing.sign_changed.connect(lambda state, level: sign.show_state(state, level))
    lab.closing.append(typing.stop)
    typing.key_down()
    assert sign.listening and recorder.hold == 0

    answers = [
        finished(
            "first-line",
            clause("下一站就是市中心。", "The next stop is the city centre."),
            source=source,
        ),
        finished(
            "last-line",
            clause(
                "请从左边的车门下车。", "Please exit through the doors on the left."
            ),
            source=source,
        ),
    ]
    answers.append(
        finished(
            "own-speech",
            clause("我在下一站下车。", "I’m getting off at the next stop."),
            source=MIC,
            language=ZH,
        )
    )
    for update in answers:
        typing.caption_received(update)
        shown.view.apply(update)
        typing.caption_applied(update)
    shown.apply_changed(new_caption=True)
    lab.pump()
    if lab.save_passing_images:
        assert sign.grab().save(str(lab.out / f"{lab.result.state}.sign.png"))
    return shown


STATES = [
    State(
        "ui_next.w1_mic_dictation_hold",
        _during_hold,
        gated=True,
        scene=True,
    ),
]
