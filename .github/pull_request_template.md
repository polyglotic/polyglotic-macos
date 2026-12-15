## Intent

<!-- Give the single intended outcome and why it matters. Cite the brief,
issue or polyglotic-docs/product/mvp.md. Fix small issues in the files
you touch and note larger ones here. Use absolute dates (YYYY-MM-DD). -->

## What changed

<!-- For changes to structure or boundaries, name the caller, explain
where failures are handled and say how to reverse the change. -->

## Release notes

<!-- Would people using the app notice this? Then add one plain-language
line to RELEASE-NOTES.md's Unreleased, under New, Better or Fixed, in this
pull request, and copy it here. Otherwise write "none". -->

## What was tested

<!-- Say what you ran, what it showed and what you left untested.
For a bug fix, include a test that fails without the fix. -->

## Performance budgets

<!-- Report measurements for affected budgets in
src/polyglotic_desktop/perf/budgets.py, or write "none". -->

## Rules that never relax

<!-- Mention only the rules affected. Automated checks, independent review
and maintainer acceptance follow polyglotic-docs/engineering/working-with-agents.md.
Explain how older apps stay compatible with any protocol change.
Keep audio, caption text and personal data out of usage tracking.
If collection, retention or access changes, update polyglotic-docs/privacy.md,
the site's privacy notice and the record of processing (project 040).
For date logic, name the day used (Melbourne or UTC) and test at 13:30 UTC. -->
