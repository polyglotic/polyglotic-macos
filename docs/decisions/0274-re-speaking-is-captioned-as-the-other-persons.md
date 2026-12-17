# 0274 Re-speaking is sent and shown as the other person's, on dictation's key by default

- **Status:** Historical captions and exports. Re-speaking controls are retired.
- **Date:** 2026-11-20
- **Decided by:** the user asked for it (polyglotic-hq 567's brief, 2026-11-20 ~12:38: "Dictation for other user input ... arguably better than self-dictate", "a separate hotkey, or one hotkey for both by default, configurable"); Claude chose the design (567's report), for the user to try in the preview

## Situation

An older version let the learner repeat a missed line into their own
microphone. Treating this as ordinary mic speech would have sent the
line to the learner's window in the wrong language. The server's mic
bleed filter could also drop a line repeated within eight seconds.

## Decision

Re-speaking used the other source's ID and category. This kept the
spoken language, translation targets and window consistent and avoided
the mic bleed filter. The original shortcut shared the dictation key.
A later F8 hold targeted the watched window because an utterance missed
by recognition would never appear in caption history.

0.2.0 no longer offers re-speaking or a prompt after missed recognition.
[The old settings](../../src/polyglotic_desktop/ui/settings.py) keep the
key choices for rollback. [Dictation](0300-typing-shares-the-active-caption-source.md) uses the learner's mic.

[Historical captions](../../tests/test_respeaking.py) still carry
`respoken` with the other source's ID. The label names the source even
when ordinary labels are hidden. Text exports mark the line “re-spoken”
and CSV keeps the `respoken` column separate from `you`.
