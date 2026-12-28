# 0289 Declare tunables beside their readers and resolve them at startup

- **Status:** accepted
- **Date:** 2026-11-21

Tune caption motion without rebuilding the app. Each
declaration carries the shipped value, unit, bounds, source and when it applies.
Use `.value` when making the decision. Derived sizes and counts follow the same
snapshot. The normal launch reads `tunables.toml` in the selected data folder
or the file named by `--tunables`. The file can contain just the differences.

```toml
[cards]
glide_fastest = 280.0
```

Precedence increases from shipped to cohort, local file and the learner's
changed settings. The cohort input is empty until a server delivers it.
Registration, ranges and layer resolution are plain Python. Reading rules
check a candidate before the registry publishes it. Unknown and individually
invalid fields are skipped with a warning. A cross-value refusal discards
the whole candidate layer. No file loads on the common path besides the
probe for the override. The TOML parser is imported only when the file opens.

Run `python -m tools.tunables list` for names and units, `check FILE` before
a trial and `promote FILE` to edit shipped declarations in a checkout for
review. The latter two reject files with warnings. The old [dwell values](../../src/polyglotic_desktop/ui_next/views/dwell.py)
remain valid inputs. They no longer schedule caption delivery. An invalid
combination can still reject the layer, as can the
[depth rules](0260-steadys-captions-are-dealt-onto-cards-that-never-change-shape.md) for old card settings.

If reviewers find declarations harder to maintain than one versioned defaults
file, generate that file from the registry, read it at startup and retain
typed handles at the call sites. Removing the override file restores shipped
defaults on the next launch wherever the learner has no choice of their own.
