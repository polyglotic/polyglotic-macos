"""Tests for dictionary source mirroring and GitHub Release publishing."""

from __future__ import annotations

import hashlib
import json
import ssl
import urllib.parse
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError

import pytest
import yaml
from tests.http_server import LocalHTTPServer, QuietHandler
from tools.dictionaries import build, release, sources

pytestmark = pytest.mark.real_fs(
    reason="Tests atomic .part downloads, checksum quarantine, manifest files, and loopback HTTP release endpoints"
)

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _source(name: str, data: bytes, url: str) -> sources.Source:
    return sources.Source(
        name=name,
        title=f"Title {name}",
        version="1",
        url=url,
        sha256=_sha256(data),
        filename=f"{name}.dat",
        homepage="https://example.invalid",
        licence="MIT",
        notice="test",
        used_for="tests",
    )


def _no_proxy_urlopen(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    monkeypatch.setattr(urllib.request, "urlopen", opener.open)


@pytest.fixture(autouse=True)
def _clean_mirror_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    sources._MIRROR_ASSETS.clear()
    monkeypatch.delenv(sources.MIRROR_ENV, raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    for var in (
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
    ):
        monkeypatch.delenv(var, raising=False)


def test_transient_treats_ssl_errors_as_retryable() -> None:
    eof = ssl.SSLEOFError(8, "EOF occurred in violation of protocol")
    assert sources._transient(eof) is True
    assert sources._transient(URLError(eof)) is True
    assert sources._transient(ssl.SSLError("tls reset")) is True


def test_sources_fetch_uses_mirror_with_redirect_auth_strip_and_caches_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_proxy_urlopen(monkeypatch)
    first_bytes = b"alpha-content"
    second_bytes = b"beta-content"
    seen: list[tuple[str, str | None]] = []

    class Handler(QuietHandler):
        def do_GET(self) -> None:
            auth = self.headers.get("Authorization")
            seen.append((self.path, auth))
            if self.path == "/repos/org/repo/releases/tags/dict-sources-v1":
                payload = {
                    "id": 42,
                    "assets": [
                        {
                            "name": "a.dat",
                            "url": f"{server.url}/assets/1",
                        },
                        {
                            "name": "b.dat",
                            "url": f"{server.url}/assets/2",
                        },
                    ],
                }
                self._send_json(payload)
                return
            if self.path in ("/assets/1", "/assets/2"):
                self.send_response(302)
                self.send_header("Location", f"{server.url}/blob{self.path[-2:]}")
                self.end_headers()
                return
            if self.path == "/blob/1":
                self._send_bytes(first_bytes)
                return
            if self.path == "/blob/2":
                self._send_bytes(second_bytes)
                return
            self.send_error(404)

        def _send_json(self, payload: dict[str, object]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, body: bytes) -> None:
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with LocalHTTPServer(Handler, poll_interval=0.02, join_timeout=3) as server:
        monkeypatch.setattr(sources, "GITHUB_API", server.url)
        monkeypatch.setenv(sources.MIRROR_ENV, "org/repo@dict-sources-v1")
        monkeypatch.setenv("GITHUB_TOKEN", "secret-token")

        src_a = _source("a", first_bytes, f"{server.url}/upstream-unused-a")
        src_b = _source("b", second_bytes, f"{server.url}/upstream-unused-b")
        out_a = sources.fetch(src_a, tmp_path / "dl")
        out_b = sources.fetch(src_b, tmp_path / "dl")

    assert out_a.read_bytes() == first_bytes
    assert out_b.read_bytes() == second_bytes
    # Release listing requested once and cached across sources.
    listings = [p for p, _ in seen if p.endswith("/releases/tags/dict-sources-v1")]
    assert len(listings) == 1
    # API calls carry Bearer token; redirected blob downloads must not.
    assert ("/assets/1", "Bearer secret-token") in seen
    assert ("/assets/2", "Bearer secret-token") in seen
    assert ("/blob/1", None) in seen
    assert ("/blob/2", None) in seen


def test_sources_fetch_mirror_falls_back_on_missing_or_transport_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_proxy_urlopen(monkeypatch)
    data = b"upstream-bytes"

    class Handler(QuietHandler):
        def do_GET(self) -> None:
            if self.path == "/repos/org/repo/releases/tags/dict-sources-v1":
                body = json.dumps({"id": 1, "assets": []}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/upstream":
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_error(404)

    with LocalHTTPServer(Handler, poll_interval=0.02, join_timeout=3) as server:
        monkeypatch.setattr(sources, "GITHUB_API", server.url)
        monkeypatch.setenv(sources.MIRROR_ENV, "org/repo@dict-sources-v1")
        monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
        src = _source("missing", data, f"{server.url}/upstream")
        assert sources.fetch(src, tmp_path / "dl1").read_bytes() == data

        # Transport failure on listing is also cached and falls back cleanly.
        sources._MIRROR_ASSETS.clear()

        def fail_assets(_repo: str, _tag: str, _token: str) -> dict[str, str]:
            raise URLError("offline")

        monkeypatch.setattr(sources, "_release_assets_map", fail_assets)
        assert sources.fetch(src, tmp_path / "dl2").read_bytes() == data
        assert sources._MIRROR_ASSETS[("org/repo", "dict-sources-v1")] is None


def test_sources_fetch_mirror_checksum_mismatch_raises_and_removes_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_proxy_urlopen(monkeypatch)
    good = b"expected-bytes"
    corrupt = b"tampered-bytes"

    class Handler(QuietHandler):
        def do_GET(self) -> None:
            if self.path == "/repos/org/repo/releases/tags/dict-sources-v1":
                body = json.dumps(
                    {
                        "id": 1,
                        "assets": [
                            {"name": "corrupt.dat", "url": f"{server.url}/asset"}
                        ],
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/asset":
                self.send_response(302)
                self.send_header("Location", f"{server.url}/blob")
                self.end_headers()
                return
            if self.path == "/blob":
                self.send_response(200)
                self.send_header("Content-Length", str(len(corrupt)))
                self.end_headers()
                self.wfile.write(corrupt)
                return
            self.send_error(404)

    with LocalHTTPServer(Handler, poll_interval=0.02, join_timeout=3) as server:
        monkeypatch.setattr(sources, "GITHUB_API", server.url)
        monkeypatch.setenv(sources.MIRROR_ENV, "org/repo@dict-sources-v1")
        monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
        src = _source("corrupt", good, f"{server.url}/upstream-should-not-hit")
        dl = tmp_path / "dl"
        with pytest.raises(sources.ChecksumError):
            sources.fetch(src, dl)
        assert not (dl / "corrupt.dat").exists()
        assert not (dl / "corrupt.dat.part").exists()
        assert (dl / "corrupt.dat.bad").read_bytes() == corrupt


def test_release_fetch_skips_matching_downloads_missing_strips_auth_and_only_cedict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_proxy_urlopen(monkeypatch)
    cedict = b"cedict-sqlite"
    ecdict = b"ecdict-sqlite"
    credits = b"credits-md"
    seen: list[tuple[str, str | None]] = []

    class Handler(QuietHandler):
        def do_GET(self) -> None:
            auth = self.headers.get("Authorization")
            seen.append((self.path, auth))
            if self.path == "/repos/org/repo/releases/tags/dicts-2026-12-26":
                body = json.dumps(
                    {
                        "id": 9,
                        "assets": [
                            {"name": "cedict.sqlite", "url": f"{server.url}/a/cedict"},
                            {"name": "ecdict.sqlite", "url": f"{server.url}/a/ecdict"},
                            {"name": "CREDITS.md", "url": f"{server.url}/a/credits"},
                        ],
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path.startswith("/a/"):
                self.send_response(302)
                self.send_header("Location", f"{server.url}/b/{self.path[3:]}")
                self.end_headers()
                return
            blobs = {
                "/b/cedict": cedict,
                "/b/ecdict": ecdict,
                "/b/credits": credits,
            }
            if self.path in blobs:
                payload = blobs[self.path]
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_error(404)

    with LocalHTTPServer(Handler, poll_interval=0.02, join_timeout=3) as server:
        monkeypatch.setattr(sources, "GITHUB_API", server.url)
        monkeypatch.setenv("GITHUB_TOKEN", "tok")
        manifest = tmp_path / "published.json"
        manifest.write_text(
            json.dumps(
                {
                    "repo": "org/repo",
                    "tag": "dicts-2026-12-26",
                    "files": {
                        "cedict.sqlite": _sha256(cedict),
                        "ecdict.sqlite": _sha256(ecdict),
                        "CREDITS.md": _sha256(credits),
                    },
                }
            ),
            encoding="utf-8",
        )
        out = tmp_path / "out"
        # --only cedict fetches only cedict.sqlite and CREDITS.md
        result = release.fetch_published(manifest, out, only="cedict")
        assert sorted(result) == ["CREDITS.md", "cedict.sqlite"]
        assert (out / "cedict.sqlite").read_bytes() == cedict
        assert not (out / "ecdict.sqlite").exists()
        assert ("/a/cedict", "Bearer tok") in seen
        assert ("/b/cedict", None) in seen
        assert ("/b/credits", None) in seen

        # Re-running with matching files skips network entirely.
        seen.clear()
        release.fetch_published(manifest, out, only="cedict")
        assert seen == []

        # Corrupted local file is replaced by verified download.
        (out / "cedict.sqlite").write_bytes(b"stale")
        release.fetch_published(manifest, out, only="cedict")
        assert (out / "cedict.sqlite").read_bytes() == cedict
        assert [p for p, _ in seen if p == "/b/cedict"] == ["/b/cedict"]


@pytest.mark.parametrize(
    "bad_name", ["../escape.sqlite", "sub/file.sqlite", "a\\b.sqlite", "..", "."]
)
def test_release_fetch_rejects_path_traversal_filenames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_name: str
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    manifest = tmp_path / "published.json"
    manifest.write_text(
        json.dumps(
            {
                "repo": "org/repo",
                "tag": "dicts-2026-12-26",
                "files": {bad_name: "a" * 64},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Unsafe release asset filename"):
        release.fetch_published(manifest, tmp_path / "out")


def test_release_fetch_rejects_checksum_mismatch_and_removes_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_proxy_urlopen(monkeypatch)

    class Handler(QuietHandler):
        def do_GET(self) -> None:
            if self.path == "/asset":
                self.send_response(302)
                self.send_header("Location", f"{server.url}/blob")
                self.end_headers()
                return
            if self.path == "/blob":
                self.send_response(200)
                self.send_header("Content-Length", "5")
                self.end_headers()
                self.wfile.write(b"wrong")
                return
            self.send_error(404)

    with LocalHTTPServer(Handler, poll_interval=0.02, join_timeout=3) as server:
        monkeypatch.setattr(sources, "GITHUB_API", server.url)
        dest = tmp_path / "cedict.sqlite"
        with pytest.raises(sources.ChecksumError):
            release.download_release_asset(
                f"{server.url}/asset", dest, "tok", _sha256(b"right")
            )
        assert not dest.exists()
        assert not (tmp_path / "cedict.sqlite.part").exists()


def test_mirror_sources_skips_existing_and_best_effort_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    shipped = _source("ship", b"ship-data", "https://example.invalid/ship")
    existing = _source("have", b"have-data", "https://example.invalid/have")
    optional = _source("opt", b"opt-data", "https://example.invalid/opt")

    monkeypatch.setattr(
        release,
        "collect_sources",
        lambda _scope: ([shipped, existing, optional], {shipped.filename}),
    )
    monkeypatch.setattr(
        release,
        "ensure_prerelease",
        lambda *_args, **_kwargs: {
            "upload_url": "https://uploads.invalid/repos/org/repo/releases/1/assets{?name,label}",
            "assets": [{"id": 10, "name": existing.filename}],
        },
    )
    uploaded: list[str] = []

    def fake_upload(
        _upload_url: str,
        path: Path,
        name: str,
        _token: str,
        _existing: object,
        *,
        repo: str | None = None,
    ) -> dict[str, object]:
        assert repo == "org/repo"
        uploaded.append(name)
        return {"id": 99, "name": name, "url": f"https://api.invalid/{name}"}

    monkeypatch.setattr(release, "upload_asset", fake_upload)

    def fake_fetch(source: sources.Source, folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        if source.name == "opt":
            raise OSError("upstream 503")
        path = folder / source.filename
        path.write_bytes(b"ship-data")
        return path

    monkeypatch.setattr(sources, "fetch", fake_fetch)

    # --best-effort tolerates non-shipped failure while uploading shipped source.
    assert (
        release.mirror_sources(
            repo="org/repo",
            tag="dict-sources-v1",
            sources_dir=tmp_path / "src",
            best_effort=True,
        )
        == 0
    )
    assert uploaded == [shipped.filename]

    # Without --best-effort, non-shipped failure exits 1.
    uploaded.clear()
    assert (
        release.mirror_sources(
            repo="org/repo",
            tag="dict-sources-v1",
            sources_dir=tmp_path / "src",
            best_effort=False,
        )
        == 1
    )
    assert uploaded == [shipped.filename]

    # Shipped failure fails even with --best-effort.
    def fail_shipped(source: sources.Source, folder: Path) -> Path:
        raise OSError("shipped outage")

    monkeypatch.setattr(sources, "fetch", fail_shipped)
    assert (
        release.mirror_sources(
            repo="org/repo",
            tag="dict-sources-v1",
            sources_dir=tmp_path / "src",
            best_effort=True,
        )
        == 1
    )


def test_publish_refuses_v_tag_and_uploads_deterministic_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_proxy_urlopen(monkeypatch)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")

    with pytest.raises(ValueError, match="must not start with 'v'"):
        release.publish(
            repo="org/repo",
            tag="v1.0.0",
            sources_dir=tmp_path / "src",
            out=tmp_path / "out",
        )

    calls: list[tuple[str, str, dict[str, Any] | bytes | None]] = []

    class Handler(QuietHandler):
        def do_GET(self) -> None:
            calls.append(("GET", self.path, None))
            if self.path == "/repos/org/repo/releases/tags/dicts-2026-12-26":
                self.send_error(404)
                return
            self.send_error(404)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            if self.path == "/repos/org/repo/releases":
                payload = json.loads(raw.decode("utf-8"))
                calls.append(("POST", self.path, payload))
                resp = {
                    "id": 77,
                    "upload_url": f"{server.url}/upload/repos/org/repo/releases/77/assets{{?name,label}}",
                    "assets": [],
                }
                self._send_json(resp)
                return
            if self.path.startswith("/upload/repos/org/repo/releases/77/assets"):
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                name = query["name"][0]
                calls.append(("UPLOAD", name, raw))
                self._send_json(
                    {
                        "id": 100 + len(calls),
                        "name": name,
                        "url": f"{server.url}/repos/org/repo/releases/assets/{100 + len(calls)}",
                    }
                )
                return
            self.send_error(404)

        def do_DELETE(self) -> None:
            calls.append(("DELETE", self.path, None))
            self.send_response(204)
            self.end_headers()

        def _send_json(self, payload: dict[str, object]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    out = tmp_path / "out"

    def fake_build(argv: list[str]) -> int:
        assert "--no-vacuum" not in argv
        out.mkdir(parents=True, exist_ok=True)
        for name in release.PUBLISHED_FILES:
            (out / name).write_bytes(f"data-{name}".encode())
        return 0

    monkeypatch.setattr(build, "main", fake_build)
    manifest_copy = tmp_path / "manifest" / "published.json"
    summary_file = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))

    with LocalHTTPServer(Handler, poll_interval=0.02, join_timeout=3) as server:
        monkeypatch.setattr(sources, "GITHUB_API", server.url)
        manifest = release.publish(
            repo="org/repo",
            tag="dicts-2026-12-26",
            sources_dir=tmp_path / "src",
            out=out,
            write_manifest=manifest_copy,
        )

        # Re-uploading an existing asset deletes the old one first.
        uploaded = release.upload_asset(
            f"{server.url}/upload/repos/org/repo/releases/77/assets{{?name,label}}",
            out / "CREDITS.md",
            "CREDITS.md",
            "tok",
            [
                {
                    "id": 55,
                    "name": "CREDITS.md",
                    "url": f"{server.url}/repos/org/repo/releases/assets/55",
                }
            ],
            repo="org/repo",
        )
        assert uploaded["name"] == "CREDITS.md"

    create = next(payload for method, path, payload in calls if method == "POST")
    assert isinstance(create, dict)
    assert create["prerelease"] is True
    assert create["make_latest"] == "false"
    assert create["tag_name"] == "dicts-2026-12-26"

    uploaded_names = [path for method, path, _ in calls if method == "UPLOAD"]
    assert uploaded_names[:6] == [
        "CREDITS.md",
        "cedict.sqlite",
        "ecdict-en.sqlite",
        "ecdict.sqlite",
        "SHA256SUMS",
        "published.json",
    ]
    assert ("DELETE", "/repos/org/repo/releases/assets/55", None) in calls
    assert json.loads(manifest_copy.read_text(encoding="utf-8")) == manifest
    sums_lines = (out / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    assert sums_lines == [
        f"{_sha256(f'data-{name}'.encode())}  {name}"
        for name in sorted(release.PUBLISHED_FILES)
    ]
    assert "dicts-2026-12-26" in summary_file.read_text(encoding="utf-8")


def test_publish_skip_build_hashes_and_uploads_existing_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_proxy_urlopen(monkeypatch)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")

    out = tmp_path / "out"
    out.mkdir(parents=True, exist_ok=True)
    for name in release.PUBLISHED_FILES:
        (out / name).write_bytes(f"prebuilt-{name}".encode())

    def fail_build(_argv: list[str]) -> int:
        raise AssertionError("build.main must not be called when skip_build=True")

    monkeypatch.setattr(build, "main", fail_build)
    uploaded: list[str] = []

    class Handler(QuietHandler):
        def do_GET(self) -> None:
            self.send_error(404)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            if self.path == "/repos/org/repo/releases":
                self._send_json(
                    {
                        "id": 88,
                        "upload_url": f"{server.url}/upload/repos/org/repo/releases/88/assets{{?name,label}}",
                        "assets": [],
                    }
                )
                return
            if self.path.startswith("/upload/repos/org/repo/releases/88/assets"):
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                name = query["name"][0]
                uploaded.append(name)
                self._send_json(
                    {
                        "id": 200 + len(uploaded),
                        "name": name,
                        "url": f"{server.url}/repos/org/repo/releases/assets/{200 + len(uploaded)}",
                    }
                )
                return
            self.send_error(404)

        def _send_json(self, payload: dict[str, object]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with LocalHTTPServer(Handler, poll_interval=0.02, join_timeout=3) as server:
        monkeypatch.setattr(sources, "GITHUB_API", server.url)
        manifest = release.publish(
            repo="org/repo",
            tag="dicts-2026-12-26",
            sources_dir=tmp_path / "unused-src",
            out=out,
            skip_build=True,
        )

    assert uploaded == [
        "CREDITS.md",
        "cedict.sqlite",
        "ecdict-en.sqlite",
        "ecdict.sqlite",
        "SHA256SUMS",
        "published.json",
    ]
    assert manifest["files"] == {
        name: _sha256(f"prebuilt-{name}".encode())
        for name in sorted(release.PUBLISHED_FILES)
    }


def test_ensure_prerelease_rejects_v_tag() -> None:
    with pytest.raises(ValueError, match="must not start with 'v'"):
        release.ensure_prerelease("org/repo", "v0.1.0", "bad", "bad", "tok")


def test_collect_sources_excludes_placeholders_and_deduplicates() -> None:
    all_sources, shipped = release.collect_sources("all")
    filenames = [s.filename for s in all_sources]
    assert len(filenames) == len(set(filenames))
    assert sources.TATOEBA.filename not in filenames
    assert shipped.issubset(filenames)
    assert sources.CEDICT.filename in shipped
    assert sources.ECDICT.filename in shipped
    assert sources.OEWN.filename in shipped


def test_dictionaries_release_workflow_contract() -> None:
    wf = yaml.safe_load(
        (WORKFLOWS / "dictionaries-release.yml").read_text(encoding="utf-8")
    )
    assert wf["name"] == "Dictionary releases"
    assert set(wf[True]) == {"workflow_dispatch"}
    assert wf["permissions"] == {"contents": "write"}
    assert wf["concurrency"] == {
        "group": "dictionaries-release",
        "cancel-in-progress": False,
    }
    job = wf["jobs"]["release"]
    assert job["runs-on"] == ["sola-linux-lg"]
    assert job["timeout-minutes"] == 120
    checkout = job["steps"][0]
    assert checkout["with"]["persist-credentials"] is False
    # Action SHAs match ci.yml.
    ci = yaml.safe_load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))
    ci_steps = ci["jobs"]["linux"]["steps"]
    assert checkout["uses"] == ci_steps[0]["uses"]
    assert job["steps"][1]["uses"] == next(
        s["uses"] for s in ci_steps if str(s.get("uses", "")).startswith("astral-sh/")
    )
    mirror, build_step, qt_step, smoke_step, pub = job["steps"][-5:]
    assert mirror["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
    assert build_step["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
    assert (
        build_step["env"]["POLYGLOTIC_DICT_SOURCE_MIRROR"]
        == "${{ github.repository }}@dict-sources-v1"
    )
    assert "tools/linux_qt_libs.sh" in qt_step["run"]
    assert qt_step["if"] == build_step["if"] == smoke_step["if"] == pub["if"]
    assert pub["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
    assert "--skip-build" in pub["run"]
    # Keep workflow inputs out of shell interpolation.
    for step in (mirror, build_step, qt_step, smoke_step, pub):
        assert "${{" not in step["run"]


def test_upload_asset_rejects_bad_http_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_proxy_urlopen(monkeypatch)
    file = tmp_path / "f.dat"
    file.write_bytes(b"abc")

    class Handler(QuietHandler):
        def do_POST(self) -> None:
            self.send_error(500)

    with (
        LocalHTTPServer(Handler, poll_interval=0.02, join_timeout=3) as server,
        pytest.raises(HTTPError),
    ):
        monkeypatch.setattr(sources, "GITHUB_API", server.url)
        release.upload_asset(
            f"{server.url}/upload{{?name,label}}",
            file,
            "f.dat",
            "tok",
            [],
            repo="org/repo",
        )


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize(
    "site", ["sources_api_get", "release_api_json", "upload_asset"]
)
def test_authenticated_calls_refuse_redirects_without_forwarding_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int, site: str
) -> None:
    target_hits: list[tuple[str, str | None]] = []

    class TargetHandler(QuietHandler):
        def do_GET(self) -> None:
            target_hits.append((self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def do_POST(self) -> None:
            self.do_GET()

    class ApiHandler(QuietHandler):
        def do_GET(self) -> None:
            self.send_response(status)
            self.send_header("Location", f"{target.url}/leaked")
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            if length:
                self.rfile.read(length)
            self.do_GET()

    payload_file = tmp_path / "asset.bin"
    payload_file.write_bytes(b"hello")

    with (
        LocalHTTPServer(TargetHandler, poll_interval=0.02, join_timeout=3) as target,
        LocalHTTPServer(ApiHandler, poll_interval=0.02, join_timeout=3) as api,
    ):
        monkeypatch.setattr(sources, "GITHUB_API", api.url)
        with pytest.raises(HTTPError) as exc:
            if site == "sources_api_get":
                sources._api_get_json(f"{api.url}/repos/org/repo/releases", "secret")
            elif site == "release_api_json":
                release._api_json(f"{api.url}/repos/org/repo/releases", "secret")
            else:
                release.upload_asset(
                    f"{api.url}/upload{{?name,label}}",
                    payload_file,
                    "asset.bin",
                    "secret",
                    [],
                    repo="org/repo",
                )
        assert exc.value.code == status
        exc.value.close()
        assert target_hits == []


def test_origin_validation_blocks_mismatched_hosts_and_downgrades(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sources, "GITHUB_API", "https://api.github.com")
    with pytest.raises(ValueError, match="Unexpected GitHub API origin"):
        sources._api_get_json("https://evil.example/repos/o/r", "tok")
    with pytest.raises(ValueError, match="Unexpected GitHub API origin"):
        sources._resolve_asset_redirect("http://api.github.com/asset", "tok")
    with pytest.raises(ValueError, match="Unexpected GitHub API origin"):
        release._api_json("https://evil.example/repos/o/r", "tok")
    with pytest.raises(ValueError, match="Unexpected GitHub API origin"):
        release._asset_delete_url(
            {"id": 1, "url": "https://evil.example/repos/o/r/releases/assets/1"},
            "o/r",
        )
    sample = tmp_path / "a.bin"
    sample.write_bytes(b"x")
    with pytest.raises(ValueError, match="Unexpected upload origin"):
        release.upload_asset(
            "https://evil.example/upload{?name,label}",
            sample,
            "a.bin",
            "tok",
            [],
            repo="o/r",
        )
    with pytest.raises(ValueError, match="Unexpected upload origin"):
        release.upload_asset(
            "http://uploads.github.com/upload{?name,label}",
            sample,
            "a.bin",
            "tok",
            [],
            repo="o/r",
        )


def test_resolve_asset_redirect_rejects_http_downgrade_for_https_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sources, "GITHUB_API", "https://api.github.com")

    class DowngradeHandler:
        def open(self, *_args: object, **_kwargs: object) -> None:
            headers = Message()
            headers["Location"] = "http://storage.example/blob"
            raise HTTPError(
                "https://api.github.com/asset",
                302,
                "Found",
                headers,
                None,
            )

    monkeypatch.setattr(
        urllib.request, "build_opener", lambda *_args: DowngradeHandler()
    )
    with pytest.raises(OSError, match="unexpected scheme"):
        sources._resolve_asset_redirect("https://api.github.com/asset", "tok")


def test_ensure_prerelease_refuses_existing_non_prerelease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        release,
        "_api_json",
        lambda *_args, **_kwargs: {
            "id": 1,
            "tag_name": "dicts-2026-12-26",
            "prerelease": False,
            "assets": [],
        },
    )
    with pytest.raises(ValueError, match="not a prerelease"):
        release.ensure_prerelease("org/repo", "dicts-2026-12-26", "name", "body", "tok")


def test_require_token_gives_clear_error() -> None:
    with pytest.raises(RuntimeError, match="GITHUB_TOKEN or GH_TOKEN"):
        release._require_token()


def test_sources_parse_mirror_validation() -> None:
    assert sources._parse_mirror("org/repo@dict-sources-v1") == (
        "org/repo",
        "dict-sources-v1",
    )
    assert sources._parse_mirror("invalid") is None
    assert sources._parse_mirror("org/repo@") is None
    assert sources._parse_mirror("onlyrepo@tag") is None
    assert sources._parse_mirror("a/b/c@tag") is None
