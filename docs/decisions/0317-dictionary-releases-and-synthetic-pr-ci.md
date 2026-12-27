# 0317 Dictionary releases and synthetic-only PR CI

- **Status:** Accepted
- **Date:** 2026-12-26
- **Affected repository:** polyglotic-desktop
- **Extends:** [0009](0009-dictionary-files.md), [0035](0035-basic-dictionary-packs.md), [0311](0311-run-extra-checks-on-demand.md)

## Situation

Ordinary Desktop pull requests rebuilt `cedict.sqlite` on every Linux run,
and packaging and qualification workflows rebuilt the shipped SQLite files
from upstream URLs whenever the `build/dictionary-sources` cache missed.
Upstream `kaikki.org` TLS EOFs and `ud-*` HTTP 503 responses combined with
cross-branch GitHub cache misses blocked unrelated pull requests, even when
no dictionary inputs changed.

## Decision

- **Mirrored sources and pinned dictionary releases.** Publish raw pinned
  upstream sources under the `dict-sources-v1` GitHub prerelease and
  compacted shipped SQLite builds (`cedict.sqlite`, `ecdict.sqlite`,
  `ecdict-en.sqlite`, and `CREDITS.md`) under dated `dicts-YYYY-MM-DD`
  prereleases in this repository. Pin the active release tag and SHA-256
  digests in [published.json](../../tools/dictionaries/published.json).
  Non-`v*` tags keep dictionary prereleases disjoint from app release tags.
- **Manual build and pack workflows.** Run
  [dictionaries-release.yml](../../.github/workflows/dictionaries-release.yml)
  and [dictionary-packs.yml](../../.github/workflows/dictionary-packs.yml)
  only on `workflow_dispatch`.
- **Synthetic-only Desktop Linux CI.** Run all pull requests, `main`
  pushes, tags, and manual runs in [ci.yml](../../.github/workflows/ci.yml)
  against synthetic dictionaries with no dictionary downloads or rebuilds.
- **Release-only real-dictionary and Windows startup checks.** Gate
  `cedict.sqlite` fetch and both real-dictionary startup measurements in
  [windows.yml](../../.github/workflows/windows.yml) on release tags
  (`refs/tags/v*`) and PRs targeting `release/*`. Run full
  real-dictionary accuracy suites (`test_links_measured.py`,
  `test_reading_order.py`, `test_chinese_readings.py`) and the packed
  completeness smoke check (`tools.dictionaries.smoke`) in
  [dictionaries-release.yml](../../.github/workflows/dictionaries-release.yml)
  before publishing (`release publish --skip-build`).
- **Pinned release assets with packed smoke checks.** Fetch verified
  assets from `published.json` with `GITHUB_TOKEN` in
  [windows.yml](../../.github/workflows/windows.yml),
  [linux.yml](../../.github/workflows/linux.yml),
  [linux-release.yml](../../.github/workflows/linux-release.yml), and
  [build-and-pack](../../.github/actions/build-and-pack/action.yml),
  replacing `build/dictionary-sources` caches and rebuild steps. Run
  `tools.dictionaries.smoke --dir build/dictionaries --manifest tools/dictionaries/published.json`
  immediately after fetching in `build-and-pack` and `linux-release.yml`
  so truncated, corrupted, or mis-labeled SQLite files fail before
  packaging.
- **Self-contained macOS snapshot workflow.** Keep
  [macos.yml](../../.github/workflows/macos.yml) building from pinned
  sources because the public `polyglotic-macos` snapshot cannot read
  private Desktop releases without additional authentication.
- **Pure Python runtime.** Keep dictionary lookup and release tooling in
  pure Python with no PyO3 dependency added to `uv.lock`.

## Why

- Decouples everyday PR, `main`, and manual Linux CI runs from upstream
  host outages, GitHub Release downloads, TLS resets, and cache eviction.
- Keeps full real-dictionary accuracy checks at the dictionary-publish
  boundary (before upload), real CC-CEDICT startup measurements on release
  branches and tags, and stdlib-plus-runtime completeness smoke checks at
  every app packaging boundary.
- Removes redundant SQLite builds and `build/dictionary-sources` caches
  from packaging and Linux integration workflows while preserving SHA-256
  verification of every downloaded asset.
- Keeps the public macOS snapshot workflow runnable without distributing
  read tokens for this private repository.

## Alternatives considered

- **Keep rebuilding `cedict.sqlite` on every PR from the mirror:** still
  adds GitHub Release downloads and SQLite rebuild time to unrelated PRs.
- **Switch `macos.yml` to Desktop prereleases:** requires provisioning
  cross-repository read credentials in the public `polyglotic-macos` repo.
- **Commit built SQLite files to Git:** violates the 500 KB check and
  bloats history (see [0009](0009-dictionary-files.md)).

## Condition for revisiting

A dictionary or word-link regression escapes synthetic tests and the
dictionary-release accuracy gate into `main`, or `polyglotic-macos` stops
needing self-contained builds from upstream sources.

## Cost of changing course

Re-enabling real `cedict.sqlite` checks in
[ci.yml](../../.github/workflows/ci.yml) or widening the `cedict` step
condition in [windows.yml](../../.github/workflows/windows.yml) is a
localized workflow edit and test update in
[test_dictionary_workflows.py](../../tests/test_dictionary_workflows.py).
Switching packaging back to source builds replaces the `release fetch`
and `smoke` steps with `tools.dictionaries.build`.
