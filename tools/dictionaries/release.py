"""Mirror pinned dictionary sources and fetch or publish dictionary Releases.

    uv run python -m tools.dictionaries.release fetch --manifest ... --out ...
    uv run python -m tools.dictionaries.release mirror-sources --tag dict-sources-v1
    uv run python -m tools.dictionaries.release publish --tag dicts-2026-12-26

Uses only the standard library plus `tools.dictionaries.sources`;
`tools.dictionaries.build` and `tools.dictionaries.treebanks` are imported
lazily only when mirroring sources or building. Prerelease tags must never
start with `v` so they stay disjoint from app release tags consumed by
`tools/package/feed_check.py`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from urllib.error import HTTPError

from tools.dictionaries import sources

REPO = Path(__file__).resolve().parents[2]
ENGLISH_MEANINGS = "ecdict-en.sqlite"
DEFAULT_REPO = "polyglotic/polyglotic-desktop"
DEFAULT_MIRROR_TAG = "dict-sources-v1"
DEFAULT_MANIFEST = REPO / "tools" / "dictionaries" / "published.json"
DEFAULT_SOURCES = REPO / "build" / "dictionary-sources"
DEFAULT_OUT = REPO / "build" / "dictionaries"
PUBLISHED_FILES = ("cedict.sqlite", "ecdict.sqlite", ENGLISH_MEANINGS, "CREDITS.md")
SUMS_NAME = "SHA256SUMS"
MANIFEST_NAME = "published.json"

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_BLOCK_BYTES = 1 << 20
_TIMEOUT_SECONDS = 60
_UPLOAD_TIMEOUT_SECONDS = 600


def _require_token() -> str:
    token = sources._github_token()
    if not token:
        raise RuntimeError(
            "GitHub token required: set GITHUB_TOKEN or GH_TOKEN in the environment"
        )
    return token


def _validate_non_app_tag(tag: str) -> None:
    if not tag or tag.startswith("v"):
        raise ValueError(
            f"Dictionary release tag must be non-empty and must not start with 'v': {tag!r}"
        )
    if any(ch in tag for ch in ("/", "\\", " ", "\t", "\n")) or ".." in tag:
        raise ValueError(f"Invalid dictionary release tag: {tag!r}")


def _validate_asset_name(name: str) -> None:
    if (
        not name
        or name in {".", ".."}
        or Path(name).name != name
        or "/" in name
        or "\\" in name
        or ".." in name
    ):
        raise ValueError(f"Unsafe release asset filename: {name!r}")


def validate_sha256(digest: str, label: str) -> str:
    normalized = digest.lower()
    if not _HEX64.fullmatch(normalized):
        raise ValueError(f"Invalid SHA-256 for {label}: {digest!r}")
    return normalized


def _validate_repo(repo: str) -> None:
    owner, sep, name = repo.partition("/")
    if not sep or not owner or not name or "/" in name:
        raise ValueError(f"Invalid repository (expected owner/repo): {repo!r}")


def _validate_upload_origin(upload_url: str) -> None:
    """Ensure authenticated uploads target uploads.github.com (or the test GITHUB_API origin)."""
    parsed = urllib.parse.urlsplit(upload_url)
    expected_api = urllib.parse.urlsplit(sources.GITHUB_API)
    if (
        expected_api.scheme.lower() == "https"
        and expected_api.netloc.lower() == "api.github.com"
    ):
        ok = (
            parsed.scheme.lower() == "https"
            and parsed.netloc.lower() == "uploads.github.com"
        )
    else:
        ok = (
            parsed.scheme.lower() == expected_api.scheme.lower()
            and parsed.netloc.lower() == expected_api.netloc.lower()
        )
    if not ok:
        raise ValueError(
            "Unexpected upload origin for authenticated request: "
            f"{parsed.scheme}://{parsed.netloc}"
        )


def _api_json(
    url: str,
    token: str,
    *,
    method: str = "GET",
    payload: Mapping[str, object] | None = None,
) -> object:
    sources._validate_api_origin(url)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = sources._github_headers(token, "application/vnd.github+json")
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    # Refuse redirects so Authorization is never forwarded to another host.
    opener = urllib.request.build_opener(sources._NoRedirect)
    with opener.open(request, timeout=_TIMEOUT_SECONDS) as response:
        raw = response.read()
    return json.loads(raw.decode("utf-8")) if raw else None


def download_release_asset(
    url: str, dest: Path, token: str, expected_sha256: str
) -> Path:
    """Download a release asset via redirect without forwarding `Authorization`."""
    expected = validate_sha256(expected_sha256, dest.name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    location = sources._resolve_asset_redirect(url, token, timeout=_TIMEOUT_SECONDS)
    request = urllib.request.Request(
        location, headers={"User-Agent": sources.GITHUB_USER_AGENT}
    )
    digest = hashlib.sha256()
    try:
        with (
            urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response,
            part.open("wb") as out,
        ):
            while block := response.read(_BLOCK_BYTES):
                digest.update(block)
                out.write(block)
        actual = digest.hexdigest()
        if actual != expected:
            raise sources.ChecksumError(
                f"{dest.name}: checksum {actual} does not match expected {expected}"
            )
        part.replace(dest)
    except Exception:
        part.unlink(missing_ok=True)
        raise
    return dest


def ensure_prerelease(
    repo: str, tag: str, name: str, body: str, token: str
) -> dict[str, object]:
    """Return the prerelease for `tag`, creating it with `make_latest='false'` if absent."""
    _validate_repo(repo)
    _validate_non_app_tag(tag)
    encoded_tag = urllib.parse.quote(tag, safe="")
    tag_url = f"{sources.GITHUB_API}/repos/{repo}/releases/tags/{encoded_tag}"
    try:
        existing = _api_json(tag_url, token)
    except HTTPError as error:
        try:
            if error.code != 404:
                raise
        finally:
            error.close()
        created = _api_json(
            f"{sources.GITHUB_API}/repos/{repo}/releases",
            token,
            method="POST",
            payload={
                "tag_name": tag,
                "name": name,
                "body": body,
                "draft": False,
                "prerelease": True,
                "make_latest": "false",
            },
        )
        if not isinstance(created, dict):
            raise OSError("Unexpected create-release response") from None
        return created

    if not isinstance(existing, dict):
        raise OSError("Unexpected get-release response")
    if existing.get("prerelease") is not True:
        raise ValueError(f"Existing release for tag {tag!r} is not a prerelease")
    assets = existing.get("assets")
    release_id = existing.get("id")
    if isinstance(assets, list) and len(assets) >= 100 and isinstance(release_id, int):
        existing = dict(existing)
        existing["assets"] = sources._list_release_assets_raw(repo, release_id, token)
    return existing


def _asset_delete_url(asset: Mapping[str, object], repo: str | None) -> str:
    url = asset.get("url")
    if isinstance(url, str):
        sources._validate_api_origin(url)
        return url
    asset_id = asset.get("id")
    if repo and isinstance(asset_id, int):
        return f"{sources.GITHUB_API}/repos/{repo}/releases/assets/{asset_id}"
    raise ValueError(f"Cannot determine delete URL for existing asset: {asset!r}")


def _repo_from_upload_url(upload_url: str) -> str | None:
    match = re.search(r"/repos/([^/]+/[^/]+)/releases/", upload_url)
    return match.group(1) if match else None


def upload_asset(
    upload_url: str,
    path: Path,
    name: str,
    token: str,
    existing_assets: Sequence[Mapping[str, object]],
    *,
    repo: str | None = None,
) -> dict[str, object]:
    """Upload `path` as `name`, deleting any existing asset with the same name first."""
    _validate_asset_name(name)
    resolved_repo = repo or _repo_from_upload_url(upload_url)
    for asset in existing_assets:
        if str(asset.get("name", "")) == name:
            delete_url = _asset_delete_url(asset, resolved_repo)
            _api_json(delete_url, token, method="DELETE")

    base_url = upload_url.split("{", 1)[0]
    _validate_upload_origin(base_url)
    target = f"{base_url}?name={urllib.parse.quote(name, safe='')}"
    size = path.stat().st_size
    headers = sources._github_headers(token, "application/vnd.github+json")
    headers["Content-Type"] = "application/octet-stream"
    headers["Content-Length"] = str(size)
    with path.open("rb") as stream:
        request = urllib.request.Request(
            target, data=stream, headers=headers, method="POST"
        )
        # Refuse redirects so Authorization is never forwarded to another host.
        opener = urllib.request.build_opener(sources._NoRedirect)
        with opener.open(request, timeout=_UPLOAD_TIMEOUT_SECONDS) as response:
            uploaded = json.loads(response.read().decode("utf-8"))
    if not isinstance(uploaded, dict):
        raise OSError(f"Unexpected upload response for {name}")
    return uploaded


def collect_sources(scope: str = "all") -> tuple[list[sources.Source], set[str]]:
    """Return deduplicated pinned sources and the set of shipped filenames."""
    from tools.dictionaries import build, treebanks

    shipped_names = set(build.NEEDS["cedict"]) | set(build.NEEDS["ecdict"])
    shipped = [
        source
        for source in (*sources.SOURCES, *build.TREEBANKS)
        if source.name in shipped_names
    ]
    shipped_by_file: dict[str, sources.Source] = {}
    for source in shipped:
        if _HEX64.fullmatch(source.sha256):
            shipped_by_file.setdefault(source.filename, source)

    if scope == "shipped":
        return list(shipped_by_file.values()), set(shipped_by_file)
    if scope != "all":
        raise ValueError(f"Unknown scope: {scope!r}")

    collected: dict[str, sources.Source] = dict(shipped_by_file)
    for value in vars(sources).values():
        if isinstance(value, sources.Source):
            candidates: Sequence[sources.Source] = (value,)
        elif isinstance(value, tuple | list):
            candidates = [item for item in value if isinstance(item, sources.Source)]
        elif isinstance(value, dict):
            candidates = [
                item for item in value.values() if isinstance(item, sources.Source)
            ]
        else:
            continue
        for source in candidates:
            if _HEX64.fullmatch(source.sha256):
                collected.setdefault(source.filename, source)
    for row in treebanks.FILES:
        source = treebanks.source(*row)
        if _HEX64.fullmatch(source.sha256):
            collected.setdefault(source.filename, source)
    return list(collected.values()), set(shipped_by_file)


def _selected_manifest_files(
    files: Mapping[str, object], only: str | None
) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for name, digest in files.items():
        if not isinstance(name, str) or not isinstance(digest, str):
            raise TypeError(f"Manifest entry must map filename to sha256: {name!r}")
        _validate_asset_name(name)
        parsed[name] = validate_sha256(digest, name)

    if only is None:
        return parsed
    required: tuple[str, ...]
    wanted: tuple[str, ...]
    if only == "cedict":
        required = ("cedict.sqlite",)
        wanted = ("cedict.sqlite", "CREDITS.md")
    elif only == "ecdict":
        required = ("ecdict.sqlite",)
        wanted = ("ecdict.sqlite", ENGLISH_MEANINGS, "CREDITS.md")
    else:
        raise ValueError(f"Unknown --only target: {only!r}")
    for req in required:
        if req not in parsed:
            raise KeyError(f"Manifest missing required file {req!r} for --only {only}")
    return {name: parsed[name] for name in wanted if name in parsed}


def _append_summary(lines: Sequence[str]) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    with Path(summary_path).open("a", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")


def fetch_published(
    manifest_path: Path, out: Path, *, only: str | None = None
) -> dict[str, Path]:
    """Fetch verified dictionary files described by `manifest_path` into `out`."""
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError("Manifest must be a JSON object")
    repo = payload.get("repo")
    tag = payload.get("tag")
    raw_files = payload.get("files")
    if (
        not isinstance(repo, str)
        or not isinstance(tag, str)
        or not isinstance(raw_files, dict)
    ):
        raise TypeError(
            "Manifest must contain string 'repo', string 'tag', and object 'files'"
        )
    _validate_repo(repo)
    _validate_non_app_tag(tag)
    files = _selected_manifest_files(raw_files, only)

    out.mkdir(parents=True, exist_ok=True)
    result: dict[str, Path] = {}
    to_download: list[tuple[str, str]] = []
    for name, expected in files.items():
        dest = out / name
        if dest.exists() and sources.sha256_of(dest) == expected:
            print(f"{name}: up to date ({expected[:12]})", flush=True)
            result[name] = dest
        else:
            to_download.append((name, expected))

    if not to_download:
        return result

    token = _require_token()
    assets = sources._release_assets_map(repo, tag, token)
    for name, expected in to_download:
        asset_url = assets.get(name)
        if not asset_url:
            raise FileNotFoundError(f"Asset {name!r} not found in release {repo}@{tag}")
        dest = out / name
        download_release_asset(asset_url, dest, token, expected)
        print(f"{name}: downloaded and verified ({expected[:12]})", flush=True)
        result[name] = dest
    return result


def mirror_sources(
    *,
    repo: str,
    tag: str,
    sources_dir: Path,
    scope: str = "all",
    best_effort: bool = False,
) -> int:
    """Mirror pinned sources to prerelease `repo@tag`, skipping assets already present."""
    _validate_repo(repo)
    _validate_non_app_tag(tag)
    token = _require_token()
    selected, shipped_files = collect_sources(scope)
    release = ensure_prerelease(
        repo,
        tag,
        name=f"Dictionary source mirror ({tag})",
        body=(
            "Pinned upstream source files mirrored for deterministic dictionary builds. "
            "Every file is verified against its pinned SHA-256 in tools/dictionaries/sources.py."
        ),
        token=token,
    )
    upload_url = str(release["upload_url"])
    raw_assets = release.get("assets") or []
    existing_assets: list[Mapping[str, object]] = (
        [item for item in raw_assets if isinstance(item, Mapping)]
        if isinstance(raw_assets, list)
        else []
    )
    existing_names = {str(asset.get("name", "")) for asset in existing_assets}

    mirrored: list[str] = []
    skipped: list[str] = []
    failures: list[tuple[str, bool, str]] = []
    for source in selected:
        if source.filename in existing_names:
            skipped.append(source.filename)
            continue
        is_shipped = source.filename in shipped_files
        try:
            path = sources.fetch(source, sources_dir)
            uploaded = upload_asset(
                upload_url,
                path,
                source.filename,
                token,
                existing_assets,
                repo=repo,
            )
            existing_assets.append(uploaded)
            existing_names.add(source.filename)
            mirrored.append(source.filename)
            print(f"{source.filename}: mirrored to {repo}@{tag}", flush=True)
        except Exception as error:  # noqa: BLE001 - continue mirroring reachable sources
            reason = f"{type(error).__name__}: {error}"
            failures.append((source.filename, is_shipped, reason))
            kind = "shipped" if is_shipped else "non-shipped"
            print(f"{source.filename}: FAILED ({kind}): {reason}", flush=True)

    summary = [
        f"## Dictionary source mirror (`{repo}@{tag}`)",
        "",
        f"- Scope: `{scope}` ({len(selected)} sources)",
        f"- Mirrored: {len(mirrored)}",
        f"- Skipped (already present): {len(skipped)}",
        f"- Failed: {len(failures)}",
    ]
    if failures:
        summary.append("")
        for filename, is_shipped, reason in failures:
            kind = "shipped" if is_shipped else "non-shipped"
            summary.append(f"- `{filename}` ({kind}): {reason}")
    _append_summary(summary)
    print(
        f"mirror-sources complete: {len(mirrored)} mirrored, "
        f"{len(skipped)} skipped, {len(failures)} failed",
        flush=True,
    )
    shipped_failed = any(is_shipped for _, is_shipped, _ in failures)
    if failures and (not best_effort or shipped_failed):
        return 1
    return 0


def _write_manifest(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n"
    )


def publish(
    *,
    repo: str,
    tag: str,
    sources_dir: Path,
    out: Path,
    write_manifest: Path | None = None,
    skip_build: bool = False,
) -> dict[str, object]:
    """Build (unless `skip_build`) and publish shipped dictionaries to prerelease `repo@tag`."""
    _validate_repo(repo)
    _validate_non_app_tag(tag)
    token = _require_token()

    if not skip_build:
        from tools.dictionaries import build

        code = build.main(["--sources", str(sources_dir), "--out", str(out)])
        if code != 0:
            raise RuntimeError(f"tools.dictionaries.build failed with exit code {code}")

    digests: dict[str, str] = {}
    for name in sorted(PUBLISHED_FILES):
        artifact = out / name
        if not artifact.is_file() or artifact.stat().st_size == 0:
            raise FileNotFoundError(f"Expected non-empty build artifact: {artifact}")
        digests[name] = sources.sha256_of(artifact)

    sums_path = out / SUMS_NAME
    sums_text = "".join(f"{digests[name]}  {name}\n" for name in sorted(digests))
    sums_path.write_text(sums_text, encoding="utf-8", newline="\n")

    manifest: dict[str, object] = {
        "repo": repo,
        "tag": tag,
        "files": digests,
    }
    manifest_path = out / MANIFEST_NAME
    _write_manifest(manifest_path, manifest)

    release = ensure_prerelease(
        repo,
        tag,
        name=f"Dictionaries {tag}",
        body="Published compacted dictionary artifacts built from pinned sources.",
        token=token,
    )
    upload_url = str(release["upload_url"])
    raw_assets = release.get("assets") or []
    existing_assets: list[Mapping[str, object]] = (
        [item for item in raw_assets if isinstance(item, Mapping)]
        if isinstance(raw_assets, list)
        else []
    )
    for name in (*sorted(PUBLISHED_FILES), SUMS_NAME, MANIFEST_NAME):
        uploaded = upload_asset(
            upload_url, out / name, name, token, existing_assets, repo=repo
        )
        existing_assets = [
            asset for asset in existing_assets if str(asset.get("name", "")) != name
        ]
        existing_assets.append(uploaded)

    if write_manifest is not None:
        _write_manifest(write_manifest, manifest)

    summary = [
        f"## Published dictionaries (`{repo}@{tag}`)",
        "",
        "| File | Size | SHA-256 |",
        "| --- | ---: | --- |",
    ]
    for name in sorted(digests):
        size_mb = (out / name).stat().st_size / 1e6
        summary.append(f"| `{name}` | {size_mb:.1f} MB | `{digests[name]}` |")
    _append_summary(summary)
    return manifest


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser(
        "fetch", help="Download verified dictionary artifacts from a manifest"
    )
    p_fetch.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    p_fetch.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p_fetch.add_argument("--only", choices=("cedict", "ecdict"), default=None)

    p_mirror = sub.add_parser(
        "mirror-sources", help="Mirror pinned sources to a GitHub prerelease"
    )
    p_mirror.add_argument(
        "--repo", default=os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO)
    )
    p_mirror.add_argument("--tag", default=DEFAULT_MIRROR_TAG)
    p_mirror.add_argument("--sources", type=Path, default=DEFAULT_SOURCES)
    p_mirror.add_argument("--scope", choices=("shipped", "all"), default="all")
    p_mirror.add_argument("--best-effort", action="store_true")

    p_publish = sub.add_parser(
        "publish", help="Build compacted dictionaries and upload to a GitHub prerelease"
    )
    p_publish.add_argument("--tag", required=True)
    p_publish.add_argument(
        "--repo", default=os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO)
    )
    p_publish.add_argument("--sources", type=Path, default=DEFAULT_SOURCES)
    p_publish.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p_publish.add_argument("--write-manifest", type=Path, default=None)
    p_publish.add_argument(
        "--skip-build",
        action="store_true",
        help="Validate and upload already-built artifacts in --out without rebuilding",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "fetch":
        fetch_published(args.manifest, args.out, only=args.only)
        return 0
    if args.command == "mirror-sources":
        return mirror_sources(
            repo=args.repo,
            tag=args.tag,
            sources_dir=args.sources,
            scope=args.scope,
            best_effort=args.best_effort,
        )
    if args.command == "publish":
        manifest = publish(
            repo=args.repo,
            tag=args.tag,
            sources_dir=args.sources,
            out=args.out,
            write_manifest=args.write_manifest,
            skip_build=args.skip_build,
        )
        print(json.dumps(manifest, indent=2))
        return 0
    raise AssertionError(f"Unhandled command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
