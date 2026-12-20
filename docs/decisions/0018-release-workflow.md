# 0018 Publish Windows releases from version tags

- **Status:** accepted; what is recorded for the feed - the feed as
  served, not as built - replaced by [0020](0020-feed-signed-as-served.md);
  "one build per channel" replaced by
  [0044](0044-one-build-per-tag-promoted-not-rebuilt.md) (one build per
  tag, repacked for each channel; one GitHub Release per tag); the
  release calling package.yml, and a publish job of its own, replaced by
  [0050](0050-one-job-builds-and-publishes-a-release.md) (one job builds
  and publishes; nothing through GitHub's artifact storage).
  [0309](0309-windows-packaging-on-tags.md) covers packaging triggers
  and [0311](0311-run-extra-checks-on-demand.md) replaces the daily feed check.
- **Date:** 2026-11-05

## Situation

The initial design predated the update host and feed signatures.
Separate rehearsal from publication so an unreviewed branch cannot
use release credentials. [Feed verification](0019-signed-update-feed.md)
now protects installed releases.

## Decision

- **`package.yml`** builds and packs: PyInstaller (decision 0016), then
  `vpk pack` (Velopack 1.2.161, pinned in `.config/dotnet-tools.json` and
  kept equal to the `velopack` library by a test). With
  [installation enabled](0045-install-test-in-the-runners-own-account.md),
  it also installs the build on the runner
  (`Setup.exe --silent`, whose first run is the self-check), and has the
  installed copy find and download a next version from a feed packed on
  the spot. Package and Release share the build action.
- **`release.yml`**, started only by a `v*` tag or by hand (a run by hand
  on a branch is a dry run; only a tag publishes):
  - the tag must be `v` plus `MAJOR.MINOR.PATCH`; once
    `.github/allowed_signers` exists, it must be signed by a key there
    (`git verify-tag`; until then a warning);
  - `permissions: contents: read` everywhere but the release job, which
    may write only this repo's Releases;
  - everything pinned (actions by commit, vpk by version, Python by
    `uv.lock`), the checkout without credentials, no caches on the release
    path;
  - the upload (`vpk upload s3` to R2) uses the `release` environment's
    secrets `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_ENDPOINT`,
    `R2_BUCKET`. Without R2 credentials the upload is skipped and the
    Release is a draft.
  - what was made is recorded: every file's SHA-256 in the job summary
    and on a GitHub Release for the tag, with the installer and the feed;
    after an upload, the public feed must equal what was uploaded;
  - the last release is fetched from the public feed for delta packages
    on a release from main when `UPDATE_FEED` is set.
- **`feed-check.yml`** runs on demand. Each channel's public feed, signature, installer and
  full package must match the SHA-256s on that channel's latest
  (non-draft) Release (`tools/package/feed_check.py`); any difference
  fails the run, which emails the owner. It runs only once `UPDATE_FEED`
  is set. (Check each channel separately because
  the latest Release overall would leave the alpha's feed unchecked once a
  beta release is newest.)
- **One build per channel** originally kept the release stamp's channel
  (decision 0015) in sync with the installer. [0044](0044-one-build-per-tag-promoted-not-rebuilt.md)
  keeps them in sync when repacking a single build.

## Why

- **Only reviewed code with the release's secrets:** pull requests never
  start it, so a dependency update or a branch can't reach the secrets.
- **Checking the feed** against the Release can reveal changes to the
  published files. The Release also holds the originals to republish.
- **A rehearsal with installation enabled** exercises the installer,
  the first run and the updater before publishing.
- **Alternatives not taken:** GitHub Releases as the feed (a private repo
  would need a token in the app); publishing from the PC
  (the PC holds everything else).

## What would make us reverse it

- Code signing (paid launch): `vpk pack --signParams` or Artifact Signing
  in the same job.
- Percentage rollouts: the feed comes from our server; the upload stays.

## How we'd reverse it

Three workflow files. Moving the upload elsewhere is one step; the build
and the checks don't change.
