"""W1, the caption window: one app's captions over that app (polyglotic-hq
project 109's structure, section 2; the interaction specs 10.1-10.4).

A frameless, always-on-top, translucent window that is shown without taking
focus, but takes focus when the learner clicks its text so its in-window
hotkeys work. Its parts:
- **the canvas** (`Canvas`): the captions, newest at the bottom, painted
  from the caption layout engine; the panel behind them; the listening
  mark; the empty text;
- **the hover strip**: 28 px over the top of the canvas, shown 80 ms after
  the mouse comes over an unlocked window and gone 300 ms after it leaves.
  It overlays the captions, clipping the rows underneath. As space runs
  out, the language chip shortens to a code, then the source name elides.
  At the narrowest widths only the source dot and language icon remain
  beside the controls. If the icon cannot fit, the gear menu offers the
  same language choices. The mic switch has its own level meter.
- **the first window's set-up** (`caption_set_up`, 465): the first
  caption window on a PC asks its three language choices in it, once,
  never blocking - its first caption closes it; as a joined window's
  column too, and joining or separating doesn't end it (554);
- **the settings popover** (`settings_popover`) beside the settings
  button: the app, text sizes, panel opacity and actions for the window
  (`settings_popover.ROWS` or `COLUMN_ROWS` for a joined window);
- **copying** (polyglotic-hq 333): the settings' Copy all captions (its
  Copy the newest caption went in polyglotic-hq 339), and a right-click on a caption copies that one - finished captions, as the
  transcript's Copy writes them (time, "You" on the learner's own, what
  was said, its translation), to the clipboard and nowhere else; the
  notice line says it was copied. The window never has the keyboard, so
  there's no key for it; and **selecting** (polyglotic-hq 358, decision
  0150; `caption_selection`): a drag from a word out of its clause and
  side selects across lines, clauses and captions, kept until a click
  elsewhere or Esc, copied by a right-click on it or Ctrl+C while one of
  the app's windows has the keyboard;
- **the notice line** over the top band (under the header if both show);
  **Back to live · N new** over the bottom band while scrolled back;
- **the lookup** (`lookup_card`, one card every window shares): the word
  under the mouse - by the word split - is drawn softly behind, with its
  word links (links "On hover"); resting on it shows its lookup; a press
  on it looks it up (pinned), and a drag from it within its clause and
  side selects text for copying - a press on a
  word never moves the window (109's
  10.3).

Every edge and corner resizes, anchored to the opposite one (centred
presets symmetric); a drag anywhere else moves it, snapping to the
presets; both are clamped to the work area, and every step lays out again
in the same frame (`views.placement`). Text size changes live and the
window keeps its size; Ctrl+wheel steps it too.

A window is a stack of captions the size the learner set (the Strip, a
window whose height followed the newest caption, went in polyglotic-hq
272: "The strip toggle feels bad, probably remove that").

**Nothing moves under the mouse** (109's rule): while the mouse is on a
caption's words in an unlocked window, the view holds - so a click a
moment late still lands on the word that was under it (polyglotic-hq
145). Captions are never held for it (583, the user, 2026-11-21: "The
mouse shouldn't hold up delivery"): they come in past the view, Back to
live counts them, and the view goes live in one glide `VIEW_GRACE_SEC`
after the mouse comes off the words or leaves. Over the panel around the
text, the hover band or an edge nothing holds (polyglotic-hq 554).

After `fade_after` seconds of quiet it fades out, and comes back with the
next caption - or when the mouse rests on it (109's "fades to 0 except in
hover"). A faded window is invisible to the mouse too: Windows passes the
mouse through to what's underneath, so it hears nothing (polyglotic-hq
141). While it's faded and unlocked it looks where the mouse is instead,
every `POINT_POLL_MS`; resting on it for `POINT_REST` looks brings it back
(a mouse passing over doesn't). Locked, it stays click-through and faded.

In a joined window (`joined_window`, 109's 2a) the same window is a
column: a child widget of the joined window, with its own captions,
scroll-back, label, language, text size, my speech and strip (without
lock, which is the window's), while the place, the drags,
the notice line and the fade are the joined window's (`host`).

The window says what the learner did through its signals; `CaptionWindows`
saves its choices and passes on what concerns the session. Holds caption
text: never log it.
"""
