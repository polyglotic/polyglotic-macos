# Size raises, one file per raise

`python -m tools.size_ratchet --raise FILE --reason ...` and
`--raise-total DIMENSION --reason ...` write a new JSON file here; nothing
else writes this folder. Two pull requests that both raise add two files,
so they merge without a conflict (2062).

The total ceilings are measured, not stored: the source at a base revision
plus the `by` of each file here that the base doesn't have. The base is HEAD
while `src/` or this folder has uncommitted changes, and HEAD's first parent
otherwise - in CI, the pull request's base. Git has merged the source by
then, so a line two branches both add counts once, and each branch's raise
covers its own growth. A raise's `by` is the growth it explains over that
same base. Outside a git checkout, or at its first commit, the ceilings are
`tools/size_total.json` (the anchor, frozen at the last raise in the older
`tools/size_raises.json`) plus every file's `by`.

`tools/size_raises.json` is the history before 2026-12-05: read, never
appended to while this folder exists.
