# 0133 Extend dictionaries with optional recordings and meanings

- **Status:** The rider design is implemented. [0192](0192-a-packs-recorded-words-are-a-rider-with-its-own-min-app.md)
  defines recording delivery and per-rider compatibility.
  [0234](0234-a-dictionarys-meanings-in-the-learners-language-come-as-riders.md)
  narrows which translations the app shows. The original proposal
  left language order, privacy wording and uploads for separate approval.
- **Date:** 2026-11-15

## Situation

Copying a whole dictionary for every interface language multiplies
storage and update costs. Forty source languages and forty interfaces
would need 1,600 combinations. A device may also lack a voice for the
language being learned.

## Decision

Keep the dictionary usable on its own. Attach optional, versioned files
called riders to its entry in the [signed list](0122-dictionary-packs-arrive-by-a-signed-list.md).
[Built-in dictionaries](0197-a-built-in-dictionarys-recorded-words-have-a-list-entry-of-their-own.md)
have their own entries. [Select](../../src/polyglotic_desktop/core/lexicon/packs.py)
only the kinds, formats and languages this copy needs and understands.
A failed optional download leaves the dictionary usable. Adding a rider
does not promote a language to the full learning tier.

[Pre-recorded words](../../src/polyglotic_desktop/adapters/audio_file.py)
keep playback offline. The original design sent a slower second press
to the operating system because slowing a recording lowered its pitch.
[0241](0241-a-word-plays-at-its-own-pace-and-a-basic-voice-says-a-better-one-can-be-added.md)
keeps the same pace on every press and uses the system voice as fallback.

## Why and alternatives

- A meanings file was only a few megabytes in the original estimates.
  A recording took about 2 to 2.5 kB per word. Keeping audio separate
  avoids copying it for every translation.
- A translation trial confused avocado with eggplant in Vietnamese.
  The original proposal to label automatic translations did not by
  itself establish which language pairs were suitable.
- Live synthesis on a server would send each word off the device and
  compete with captions for GPU time. Choosing an offline recording
  also avoids per-lookup charges. The original evaluation ruled out
  MMS-TTS for its non-commercial licence and shipping espeak-ng in the app.

## When to revisit

Revisit recordings if an offline model can ship under suitable terms
and cover more words. Recheck pronunciation per language, installer
size, playback on older devices and compatibility with published packs.
