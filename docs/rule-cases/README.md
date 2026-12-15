# The desktop's rules as shared test cases

The four current files cover timing, levels, Chinese word splitting and
caption display. A port can replay the same inputs and compare its answers
with Desktop's. The [historical playout cases](#historical-playoutjson)
remain available for older clients.

Run `uv run python -m tools.rule_cases check` to compare the current files
with regenerated answers, verify the historical snapshot and catch any
unclassified JSON files.

- **Where the cases come from:** every input is one this repo's tests of
  the rule use (`tests/test_timing.py`, `tests/learning/test_levels.py`,
  `tests/lexicon/test_chinese.py`,
  `tests/test_caption_display.py`); every expected answer is what the
  rule gives today. `tools/rule_cases.py` writes the four current files;
  `tests/test_rule_cases.py` reads only the files and checks this app's
  rules against them.
- **Changing a rule on purpose:** change the code and its tests, then
  `uv run python -m tools.rule_cases write`; the diff of these files shows
  every answer that changed - a port has to follow it. Never edit them by
  hand (`tests/test_rule_cases.py` fails if they aren't what the tool
  writes).
- **Numbers:** times and chances are rounded to 6 decimals; compare
  within 1e-6. Text is UTF-8; spans are `[start, end)` in code points.
- Made-up words and sentences only; the Chinese sample is CC-CEDICT's own
  lines (CC BY-SA 4.0), as the tests use them.

## `timing.json` - the live-update timing rules

`core/listening/timing.py`: when to send live updates and finished
speech, long-speech splits, breath cuts, turn cuts, joins, the lead-in.

- `t0`, `frame_seconds` (0.032: 512 samples at 16 kHz).
- Each case specifies `rules`, `live_update_interval` (null for finished
  captions only), the server's `pace_hint` or null, and one or more
  `sources`. The rules include `silence_hangover`, `turn_cut`, `join_gap`,
  `join_only_under`, `lead_in` and `breath_cut` (`{after, pause, limit}`
  or null). Each source has an `id`, a `category` and a `pattern` of
  `[seconds, speaking]` stretches from the start.
- Frame `i` (from 0) ends at `t0 + (i + 1) x frame_seconds`. Use
  `floor(total seconds / frame_seconds)` frames per source. A frame counts
  as speech if its middle falls in a speaking stretch `[from, to)`. Feed
  frames in order of their end time, then source ID.
- Assign caption IDs `c1`, `c2`, ... in the order the rules request them.
- Each entry in `decisions` is a transcription request or a withdrawal
  (`withdraw`, `source`, `reason`). Requests carry `caption`, `kind`
  (live or finished), `source`, `start`, `end`, `section` (null unless live),
  `replaces` and `at`. Measure `start`, `end` and the frame end `at` in
  seconds after `t0`.
- The last three cases retain the former Steady, Quick preview and Live
  updates labels. Each exercises the current timing code with its own
  `rules` and `live_update_interval`.

## `levels.json` - the known line and the learning window

`core/learning/levels.py`: whether a word is known, in the learning window
or rarer. A word's `place` is the smaller of its frequency `rank` and its
level's vocabulary (`level_words`); `null` when it has neither. On the
`words` scale a word is `known` up to place `known` and `reached` up to
`window_last` (`known` + `default_window`). On a level scale the window
extends one level past the known line. The cases use the default window.
`stored` keeps the scale and, for a level, the point half a level above it.

## `word-split.json` - the Chinese word split

`core/lexicon/chinese.py`, `ChineseDictionary.split`: the fewest, most
even words, ties to the commoner words; a headword without a rank that is
two words each among the 3,000 commonest (`COMMON_PARTS`) isn't a word,
unless it is kept whole (decision 0151). Each case is a dictionary - its
`headwords` (both scripts), `frequency_ranks` (by headword; missing:
unranked) and `kept_whole` (headwords that are a name, an idiom or a word a
syllabus lists) - and lines with the `words` they split into. Nothing else
of the dictionary is used.

## `display.json` - caption display rules

`core/listening/display.py`:

- `caption_rows`: a `caption` (clauses with `original`, `translations`
  and `links` by language; `live`; the spoken `language`), the overlay's
  `target` and `second` language and its `options` -> its `rows` (`text`,
  `kind` original / translation, `language`, `clause`, `starts_clause`,
  `links` as `[start, end, link number]` - numbered across the
  caption, each clause's after the ones before it: polyglotic-hq 340).
  A live caption's last row ends with `live_trail`.
- `numbered_links`: a clause's word links, `detail` (`key` / `most`),
  `cap`, the texts' lengths -> the linked words in the original and the
  translation, numbered.
- `first_rewritten`: old and new rows -> the first rewritten row (null:
  none).
- `following_top`: the one-way layout - captions' `height` and last `top`
  (null: arriving), the canvas, `gap`, `last_is_live`, `headroom`,
  `reanchor` -> the stack's `top`.

## Historical `playout.json`

Desktop revision `7fd01147e1997e7d0568f7a37ec7aa49788f596e` contains the
last change to [playout.json](playout.json) and both modules named in its
`code` field. At that revision, `core/listening/playout.py` paced the words
in Steady and Calm (decision 0245) and `ui_next/views/zones.py` handed
captions from the live lines to the settled transcript (decision 0251).

Desktop has since removed both rules. The file stays at its original path
for browser and phone clients (polyglotic-hq 535). The `write` command
leaves it untouched. The `check` command verifies its SHA-256 after
normalising line endings. The following describes that snapshot.

- `constants`: seconds (`delay`, `eager_delay`, `min_gap` between two
  words, `estimate_late`, `conversation_within`, `pause`) and line counts.
- **`tokens`** - boundaries as tokens. Each `text` is a clause's
  original; `tokens` are its words in order, whose `text`s end to end are
  the clause: a word carries the spaces and punctuation after it (and, for
  the first, before); unspaced writing (Chinese) is a character a word
  here (the app passes its dictionary's split instead). `key`: what two
  hearings of the word share; `units`: about its syllables, what the
  estimate shares a speech's time by; `start`: code points into `text`.
- **`cases`** - the playout. `rules`: `delay`; `hold_back` (how many of a
  live update's newest words wait for the next update); `ahead` (`none`,
  `waiting`, `all`: the karaoke option); `established_only` (Calm);
  `translation_after` (Acquisition, seconds; 0: with the clause's last
  word). `heard`: the server's caption updates in order, each `at` the
  time it came, with `start` and `end` of its speech (all on one clock,
  seconds), `kind` (`live` / `finished`), `established` (code points, 0
  if absent), `replaces`, and `clauses` (`original`, a `translation` or
  none, and `words` when the server sent word times: `[start, end,
said_from, said_to]`, the span in code points).
  - **Driving it:** for each `heard` entry in order - first, while the
    playout's next due time is at or before the entry's `at`, release at
    that due time; then give it the entry at `at`. After the last, release
    at each due time until nothing is due.
  - `shown`: every update the playout gave, in order: `at`, `caption`,
    `kind`, `text` (the clauses' originals joined), `established` (with
    words ahead, text past it is drawn faint), and `translated` (a flag a
    clause: whether its translation is shown yet).
- **`zones`** - the handoff. Each case's `steps` run on one new state;
  `answers` holds a step's answer (null where it has none):
  - `{heard: speaker, at}`: that speaker had new text.
  - `{live_lines: now}`: how many lines the live zone shows at `now`.
  - `{handoff: [[key, last_line, live], ...], lines, live_lines_shown}`:
    the live paragraph is `lines` long, each caption's last word on
    paragraph line `last_line` (from 0); the captions wholly above a zone
    of `live_lines_shown` lines, and finished, settle. Answer: `settled`,
    every key settled so far.
  - `{pause: [keys]}`: nothing new for `pause` seconds - every caption
    the window has settles, and the next starts a new paragraph
    (`ended`).
