# Product

<!-- impeccable:product-schema 1 -->

Lines marked _(inferred)_ describe assumptions about the product.
The visual system is in [DESIGN.md](DESIGN.md).

## Platform

Desktop app (Qt Widgets, PySide6) on Windows, macOS, and Linux. Not one of
Impeccable's platforms: its web detector doesn't apply. The UI lab's design
detector (`tools/ui_lab/design.py`, decision 0140) asks its questions of our
windows instead.

## Users

Language learners who already listen a lot on their computer - games, videos,
streams, calls, lessons - and want to learn from it. They use Polyglotic while
doing something else: the captions sit over a game or a call, and every second
of attention the app takes is taken from what they came for.

## Product Purpose

Live captions and translations of what the computer plays (one app, everything,
or the mic), with words you can click for their meaning, the words you keep
hearing gathered for review, a transcript, and Anki export. The server does
the speech and translation; the app captures, detects speech, shows and
keeps the learner's words. Success: a learner listens for ten minutes or
more and looks a word up within their first week, then comes back weekly.

## Positioning

Operating systems already caption speech for free. Polyglotic's difference is
the learning on top of live audio from any app: the word under your cursor,
the words you keep meeting, straight into Anki with the sentence you heard.

## Operating Context

- **Over something else:** caption windows float over full-screen games,
  videos and calls; a click on one must never take the keyboard from the
  game (they never take the focus).
- **At a glance:** the newest caption is read in a second, then the eye goes
  back to the game.
- **The main window** (sidebar: Home, Library, Progress, Languages; footer:
  Settings, Help, Account, plus Quit; History opens from Home) is visited
  between sessions: choosing what to caption, languages and levels, saved
  words, progress, account, and settings.
- Text sizes from system scaling and the app's own Smaller to Largest; dark
  by default, light by choice; three themes (Margin, Glaze, Signal); the
  interface in English, Chinese (Simplified and Traditional), and 19 other languages.

## Capabilities and Constraints

- **Every action is instant** (the UI lab enforces performance budgets).
- Captions are the learner's: their size, font, colours and position are
  settings, not the design's.
- Privacy: audio and caption text never logged or written; the lab never
  writes caption text.

## Brand Commitments

091's Margin (agreed): ink on paper, a pink marker, Literata for headings;
the caption windows stay neutral in every theme (098), the brand colours
the main window, the transcripts and the lookup card. Voice: plain-spoken,
fair, open, attentive; the glossary's words (`polyglotic-docs/glossary.md`:
caption, finished caption, live update, lookup card, transcript, deck, saved
word...).

## Evidence on Hand

The lab's made-up recorded conversation; no testimonials, user counts or
reviews exist and none may be invented.

## Product Principles

Priorities in order

1. The captions are readable and never in the way.
2. Every action is instant.
3. One obvious place for everything.
4. Honest and quiet: a state is one line where the learner is looking,
   never a modal, never over a game.

## Accessibility & Inclusion

WCAG 2.2 AA where it applies to a desktop app: contrast measured from the
pixels (4.5:1, 3:1 large text and icons), text never under 12 px at any
text size, every control named and reachable by keyboard in windows that
take the keyboard, targets at least 24 px or spaced (2.5.8), reduced motion
honoured _(inferred from the lab's checks)_.
