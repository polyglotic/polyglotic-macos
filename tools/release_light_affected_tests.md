# Release-light affected-test mapping

`release_light_affected_tests.py` compares a separately verified base and head.
It only selects tests; it never invokes pytest. Its JSON output records the
resolved head SHA, explicit route type, and sorted test paths.

Every changed non-doc, non-workflow path outside `tests/` should have an exact
key in `release_light_affected_tests.json`. Unmapped paths fail closed onto the
explicit `full-checks` route instead of borrowing an unrelated changed test.
Policy changes therefore require full checks unless the trusted base already
maps them. Deleted tests also select `full-checks` rather than disappearing.

A changed `test_*.py` selects itself. A changed `conftest.py` selects every test
below its directory, while helpers, goldens and approval files require an exact
consumer mapping (or full checks). Workflow-plus-test changes use the runnable
changed-tests route. Shipped `RELEASE-NOTES.md` and `THIRD_PARTY_NOTICES.md` are
policy inputs, not docs-only changes.

Renames are deliberately inspected as a deletion plus an addition, independent
of local Git rename settings. A production-to-production rename therefore needs
reviewed mapping entries for both paths; a production-to-docs rename still needs
an entry for the removed production path.

Paths below `docs/`, Markdown files, and `.github/workflows/` are classified
explicitly, subject to the shipped-file exceptions above. Product and
full-check changes take precedence in a mixed comparison. The worker recomputes
the complete receipt with selector and mapping blobs read from the comparison
base before it starts pytest.
