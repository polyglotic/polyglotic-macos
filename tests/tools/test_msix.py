"""The Microsoft Store's package (decision 0056): its manifest, its
version, its logos, the pinned build tools, and the check that it holds the
build's files - against folders and packages made here. Package packs the
real build with MakeAppx on every run (.github/actions/build-and-pack)."""

import hashlib
import http.client
import io
import os
import re
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Sequence
from email.message import Message
from pathlib import Path
from typing import Self
from xml.etree import ElementTree

import pytest
from tools.package import msix
from tools.package.msix import REHEARSAL, STORE, Identity, NotTrusted

NS = {
    "m": "http://schemas.microsoft.com/appx/manifest/foundation/windows10",
    "uap": "http://schemas.microsoft.com/appx/manifest/uap/windows10",
    "uap5": "http://schemas.microsoft.com/appx/manifest/uap/windows10/5",
    "rescap": "http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities",
}


def parsed(identity: Identity = STORE, version: str = "0.1.0") -> ElementTree.Element:
    return ElementTree.fromstring(msix.manifest(identity, version).encode("utf-8"))


@pytest.mark.parametrize(
    ("version", "package"),
    [("0.1.0", "1.1.0.0"), ("0.1.12", "1.1.12.0"), ("1.0.0", "2.0.0.0")],
)
def test_the_package_version_has_a_first_part_above_0_and_a_last_part_of_0(
    version: str, package: str
) -> None:
    assert msix.store_version(version) == package


def test_a_newer_app_is_always_a_newer_package() -> None:
    order = ["0.1.0", "0.1.1", "0.2.0", "0.10.0", "1.0.0", "1.0.1", "2.0.0"]
    packages = [tuple(map(int, msix.store_version(v).split("."))) for v in order]
    assert packages == sorted(packages)


@pytest.mark.parametrize("version", ["0.1", "v0.1.0", "0.1.0.0", "0.1.x", "0.70000.0"])
def test_a_version_the_package_cant_carry_is_refused(version: str) -> None:
    with pytest.raises(ValueError):
        msix.store_version(version)


def test_the_manifest_names_the_store_identity_and_the_version() -> None:
    root = parsed(version="0.3.2")
    identity = root.find("m:Identity", NS)
    assert identity is not None
    assert identity.get("Name") == STORE.name
    assert identity.get("Publisher") == STORE.publisher
    assert identity.get("Version") == "1.3.2.0"
    assert identity.get("ProcessorArchitecture") == "x64"
    assert root.findtext("m:Properties/m:DisplayName", namespaces=NS) == "Polyglotic"


def test_the_release_manifest_uses_the_assigned_partner_center_identity() -> None:
    root = parsed(version="0.2.0")
    identity = root.find("m:Identity", NS)
    assert identity is not None
    assert identity.get("Name") == "Polyglotic.Polyglotic"
    assert identity.get("Publisher") == "CN=9A604294-282E-4499-8ED2-5624B8259735"
    assert identity.get("Version") == "1.2.0.0"
    assert (
        root.findtext("m:Properties/m:PublisherDisplayName", namespaces=NS)
        == "Polyglotic"
    )


def test_the_app_is_a_desktop_app_started_as_polyglotic_exe() -> None:
    app = parsed().find("m:Applications/m:Application", NS)
    assert app is not None
    assert app.get("Id") == msix.APP_ID
    assert app.get("Executable") == "Polyglotic.exe"
    assert app.get("EntryPoint") == "Windows.FullTrustApplication"


def test_it_declares_full_trust_and_the_microphone_and_nothing_else() -> None:
    capabilities = parsed().find("m:Capabilities", NS)
    assert capabilities is not None
    declared = [(c.tag.split("}")[1], c.get("Name")) for c in capabilities]
    assert declared == [
        ("Capability", "runFullTrust"),
        ("DeviceCapability", "microphone"),
    ]
    assert capabilities[0].tag == f"{{{NS['rescap']}}}Capability"


def test_the_store_copy_is_in_start_and_has_no_command() -> None:
    visual = parsed().find("m:Applications/m:Application/uap:VisualElements", NS)
    assert visual is not None
    assert visual.get("AppListEntry") is None
    assert parsed().find(".//uap5:ExecutionAlias", NS) is None


def test_a_rehearsal_is_another_app_with_no_start_entry_and_a_command() -> None:
    root = parsed(REHEARSAL)
    identity = root.find("m:Identity", NS)
    assert identity is not None
    assert identity.get("Name") != STORE.name
    assert "Rehearsal" in identity.get("Name", "")
    visual = root.find("m:Applications/m:Application/uap:VisualElements", NS)
    assert visual is not None
    assert visual.get("AppListEntry") == "none"
    alias = root.find(".//uap5:ExecutionAlias", NS)
    assert alias is not None
    assert alias.get("Alias") == msix.REHEARSAL_COMMAND


def test_names_with_markup_characters_stay_text() -> None:
    odd = Identity("A.B", 'CN="x" & <y>', "Me & Co", "P<o>")
    root = parsed(odd)
    assert (
        root.findtext("m:Properties/m:PublisherDisplayName", namespaces=NS) == "Me & Co"
    )
    identity = root.find("m:Identity", NS)
    assert identity is not None
    assert identity.get("Publisher") == 'CN="x" & <y>'


def test_every_logo_the_manifest_names_is_drawn_at_each_scale() -> None:
    files = msix.logo_files()
    for logo in ("Square44x44Logo", "Square150x150Logo", "StoreLogo"):
        assert f"Assets\\{logo}.png" in msix.manifest(STORE, "0.1.0")
        for scale in msix.SCALES:
            assert f"{logo}.scale-{scale}.png" in files
    assert files["Square44x44Logo.scale-200.png"][:2] == (88, 88)
    assert files["Square150x150Logo.scale-400.png"][:2] == (600, 600)
    for size in (16, 24, 32, 48, 256):  # the taskbar's, unplated
        assert files[f"Square44x44Logo.targetsize-{size}_altform-unplated.png"][:2] == (
            size,
            size,
        )


def test_the_logos_are_pngs_of_their_size(tmp_path: Path) -> None:
    """Drawn under the widgets' application, as the icon's test is
    (test_package_build): the tool makes a bare QGuiApplication when there's
    none, and one left behind failed every test after it that needs a
    QApplication - 227 of tests/ui's in a run of tests/tools then tests/ui
    (polyglotic-hq 565, the whole suite split across machines)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QGuiApplication, QImage
    from PySide6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    written = msix.write_logos(tmp_path)
    assert isinstance(QGuiApplication.instance(), QApplication)
    assert {p.name for p in written} == set(msix.logo_files())
    image = QImage(str(tmp_path / "Square150x150Logo.scale-100.png"))
    assert (image.width(), image.height()) == (150, 150)
    assert image.pixelColor(0, 0).alpha() == 0  # inset on a clear tile
    assert image.pixelColor(75, 75).alpha() == 255


def app_folder(tmp_path: Path) -> Path:
    app = tmp_path / "app"
    (app / "_internal" / "polyglotic_desktop").mkdir(parents=True)
    (app / "Polyglotic.exe").write_bytes(b"the app")
    (app / "_internal" / "polyglotic_desktop" / "release.json").write_text("{}")
    (app / "_internal" / "a file [x].txt").write_bytes(b"spaces and brackets")
    return app


def test_the_mapping_puts_each_file_at_its_own_path(tmp_path: Path) -> None:
    app = app_folder(tmp_path)
    own = tmp_path / "own"
    (own / "Assets").mkdir(parents=True)
    (own / "AppxManifest.xml").write_text("<Package/>")
    (own / "Assets" / "StoreLogo.scale-100.png").write_bytes(b"png")
    lines = msix.mapping(app, own).splitlines()
    assert lines[0] == "[Files]"
    targets = {re.fullmatch(r'"([^"]+)" "([^"]+)"', line)[2] for line in lines[1:]}  # type: ignore[index]
    assert targets == {
        "AppxManifest.xml",
        "Assets\\StoreLogo.scale-100.png",
        "Polyglotic.exe",
        "_internal\\polyglotic_desktop\\release.json",
        "_internal\\a file [x].txt",
    }
    assert f'"{(app / "Polyglotic.exe").resolve()}" "Polyglotic.exe"' in lines


def test_an_app_file_where_the_package_keeps_its_own_is_refused(tmp_path: Path) -> None:
    app = app_folder(tmp_path)
    (app / "resources.pri").write_bytes(b"the app's")
    with pytest.raises(ValueError, match="resources.pri"):
        msix.mapping(app, tmp_path / "own")


def msix_like(path: Path, files: dict[str, bytes]) -> Path:
    """A package as MakeAppx lays it out: names percent-encoded."""
    own = {
        "AppxManifest.xml": b"<Package/>",
        "AppxBlockMap.xml": b"<BlockMap/>",
        "[Content_Types].xml": b"<Types/>",
        "resources.pri": b"pri",
        "Assets/StoreLogo.scale-100.png": b"png",
    }
    with zipfile.ZipFile(path, "w") as z:
        for name, data in {**own, **files}.items():
            z.writestr(name.replace(" ", "%20").replace("[", "%5B").replace("]", "%5D")
                       if name not in own else name, data)  # fmt: skip
    return path


def test_a_package_of_the_builds_files_compares_clean(tmp_path: Path) -> None:
    app = app_folder(tmp_path)
    files = {
        p.relative_to(app).as_posix(): p.read_bytes()
        for p in app.rglob("*")
        if p.is_file()
    }
    assert msix.compare(msix_like(tmp_path / "p.msix", files), app) == []


def test_a_changed_missing_or_extra_file_isnt_the_build(tmp_path: Path) -> None:
    app = app_folder(tmp_path)
    files = {
        p.relative_to(app).as_posix(): p.read_bytes()
        for p in app.rglob("*")
        if p.is_file()
    }
    files["Polyglotic.exe"] = b"another app"
    del files["_internal/a file [x].txt"]
    files["Update.exe"] = b"velopack"
    problems = msix.compare(msix_like(tmp_path / "p.msix", files), app)
    assert problems == [
        "_internal/a file [x].txt: only in the build",
        "Update.exe: not in the build",
        "Polyglotic.exe: not the build's bytes",
    ]


def nupkg(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buffer.getvalue()


def test_the_build_tools_are_unpacked_once_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = nupkg(
        {
            msix.SDK_BIN + "makeappx.exe": b"makeappx",
            msix.SDK_BIN + "makepri.exe": b"makepri",
            msix.SDK_BIN + "arm64/other.exe": b"not ours",
            "bin/10.0.28000.0/x86/makeappx.exe": b"32-bit",
        }
    )
    monkeypatch.setattr(msix, "SDK_SHA256", hashlib.sha256(data).hexdigest())
    (tmp_path / f"buildtools-{msix.SDK_VERSION}.nupkg").write_bytes(data)
    tools = msix.build_tools(tmp_path)
    assert sorted(p.name for p in tools.iterdir()) == ["makeappx.exe", "makepri.exe"]
    assert (tools / "makeappx.exe").read_bytes() == b"makeappx"
    assert msix.build_tools(tmp_path) == tools  # the second time, as it is


def test_build_tools_that_arent_the_pinned_package_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = nupkg({msix.SDK_BIN + "makeappx.exe": b"someone else's"})

    class Response(io.BytesIO):
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            pass

    monkeypatch.setattr(msix.urllib.request, "urlopen", lambda *a, **k: Response(data))
    with pytest.raises(NotTrusted):
        msix.build_tools(tmp_path)
    assert not list(tmp_path.glob("*.nupkg"))  # not kept
    assert not (tmp_path / msix.SDK_VERSION / "x64").exists()


class _StreamingResponse:
    def __init__(
        self,
        chunks: Sequence[bytes | Exception],
        *,
        status: int = 200,
        length: int | None = None,
        headers: dict[str, str] | None = None,
        on_read: Callable[[], None] | None = None,
    ) -> None:
        self._chunks = list(chunks)
        self.status = status
        self.length = length
        self.headers = headers or {}
        self._on_read = on_read

    def read(self, size: int = -1) -> bytes:
        if self._on_read is not None:
            self._on_read()
        if not self._chunks:
            return b""
        if size is None or size < 0:
            out = bytearray()
            while self._chunks:
                item = self._chunks.pop(0)
                if isinstance(item, Exception):
                    raise item
                out.extend(item)
            if self.length is not None:
                self.length = max(0, self.length - len(out))
            return bytes(out)
        item = self._chunks.pop(0)
        if isinstance(item, Exception):
            raise item
        if len(item) > size:
            self._chunks.insert(0, item[size:])
            item = item[:size]
        if self.length is not None:
            self.length = max(0, self.length - len(item))
        return item

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        pass


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> bytes:
    data = nupkg({msix.SDK_BIN + "makeappx.exe": b"makeappx"})
    monkeypatch.setattr(msix, "SDK_SHA256", hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(msix, "SDK_RETRY_DELAY_S", 0)
    return data


def _requested_range(url: str | urllib.request.Request) -> str | None:
    if isinstance(url, urllib.request.Request):
        assert url.full_url == msix.SDK_URL
        return url.get_header("Range")
    assert url == msix.SDK_URL
    return None


def _serve_sdk(
    monkeypatch: pytest.MonkeyPatch, *responses: _StreamingResponse | Exception
) -> list[str | None]:
    requests: list[str | None] = []

    def urlopen(
        url: str | urllib.request.Request, *, timeout: float
    ) -> _StreamingResponse:
        requests.append(_requested_range(url))
        response = responses[len(requests) - 1]
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(msix.urllib.request, "urlopen", urlopen)
    return requests


@pytest.mark.parametrize("drop", ["silent_eof", "socket_reset", "short_range"])
def test_build_tools_resumes_after_every_connection_drops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sdk: bytes, drop: str
) -> None:
    # Even a fresh retry always stops at the same byte. Only a Range can advance.
    limit = (len(sdk) + 4) // 5
    requests: list[str | None] = []
    sleeps: list[float] = []
    monkeypatch.setattr(msix, "SDK_RETRY_DELAY_S", 1)
    monkeypatch.setattr(time, "sleep", sleeps.append)

    def urlopen(
        url: str | urllib.request.Request, *, timeout: float
    ) -> _StreamingResponse:
        header = _requested_range(url)
        requests.append(header)
        start = int(header[len("bytes=") : -1]) if header else 0
        stop = min(start + limit, len(sdk))
        chunks: list[bytes | Exception] = [sdk[start:stop]]
        if drop == "socket_reset" and stop < len(sdk):
            chunks.append(ConnectionResetError())
        end = stop if header and drop == "short_range" else len(sdk)
        headers = {}
        if not header or drop != "silent_eof":
            headers["Content-Length"] = str(end - start)
        if header:
            headers["Content-Range"] = f"bytes {start}-{end - 1}/{len(sdk)}"
        return _StreamingResponse(
            chunks, status=206 if header else 200, headers=headers
        )

    monkeypatch.setattr(msix.urllib.request, "urlopen", urlopen)
    tools = msix.build_tools(tmp_path)
    assert requests == [None, *(f"bytes={i}-" for i in range(limit, len(sdk), limit))]
    assert sleeps == [1] * (len(requests) - 1)
    package = tmp_path / f"buildtools-{msix.SDK_VERSION}.nupkg"
    assert package.read_bytes() == sdk
    assert hashlib.sha256(package.read_bytes()).hexdigest() == msix.SDK_SHA256
    assert (tools / "makeappx.exe").read_bytes() == b"makeappx"
    assert not list(tmp_path.glob("*.part"))


def test_build_tools_replaces_the_prefix_when_range_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sdk: bytes
) -> None:
    part = tmp_path / f"buildtools-{msix.SDK_VERSION}.nupkg.part"
    part.write_bytes(b"stale")

    requests = _serve_sdk(monkeypatch, _StreamingResponse([sdk]))
    tools = msix.build_tools(tmp_path)
    assert requests == ["bytes=5-"]
    assert part.with_suffix("").read_bytes() == sdk
    assert (tools / "makeappx.exe").read_bytes() == b"makeappx"
    assert not part.exists()


@pytest.mark.parametrize(
    ("content_range", "length"),
    [
        ("bytes 15-{last}/{total}", None),
        ("bytes 16-{last}/{wrong_total}", None),
        ("bytes 16-{total}/{total}", None),
        ("bytes 16-12/{total}", None),
        ("bytes 16-*/{total}", None),
        ("bytes 16-{last}/{total}", "1"),
        pytest.param("bytes 16-17/" + "9" * 5000, None, id="oversized-total"),
        ("", None),
    ],
)
def test_build_tools_discards_an_invalid_range_before_reading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sdk: bytes,
    content_range: str,
    length: str | None,
) -> None:
    value = content_range.format(
        last=len(sdk) - 1, total=len(sdk), wrong_total=len(sdk) + 1
    )
    headers = {"Content-Range": value} if value else {}
    if length:
        headers["Content-Length"] = length
    requests = _serve_sdk(
        monkeypatch,
        _StreamingResponse([sdk[:16]], headers={"Content-Length": str(len(sdk))}),
        _StreamingResponse(
            [AssertionError("read a range with invalid metadata")],
            status=206,
            headers=headers,
        ),
        _StreamingResponse([sdk]),
    )
    tools = msix.build_tools(tmp_path)
    assert requests == [None, "bytes=16-", None]
    assert (tools / "makeappx.exe").read_bytes() == b"makeappx"
    assert not list(tmp_path.glob("*.part"))


def test_build_tools_restarts_after_range_not_satisfiable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sdk: bytes
) -> None:
    part = tmp_path / f"buildtools-{msix.SDK_VERSION}.nupkg.part"
    part.write_bytes(sdk + b"extra")
    requests = _serve_sdk(
        monkeypatch,
        urllib.error.HTTPError(
            msix.SDK_URL, 416, "Range Not Satisfiable", Message(), None
        ),
        _StreamingResponse([sdk]),
    )
    tools = msix.build_tools(tmp_path)
    assert requests == [f"bytes={len(sdk) + 5}-", None]
    assert (tools / "makeappx.exe").read_bytes() == b"makeappx"
    assert not part.exists()


def test_build_tools_caps_retries_without_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sdk: bytes
) -> None:
    part = tmp_path / f"buildtools-{msix.SDK_VERSION}.nupkg.part"
    part.write_bytes(sdk[:16])
    requests = _serve_sdk(
        monkeypatch, *(TimeoutError() for _ in range(msix.SDK_DOWNLOAD_ATTEMPTS))
    )
    with pytest.raises(TimeoutError):
        msix.build_tools(tmp_path)
    assert requests == ["bytes=16-"] * msix.SDK_DOWNLOAD_ATTEMPTS
    assert not part.exists()
    assert not list(tmp_path.glob("*.nupkg"))


def test_build_tools_refuses_a_resumed_hash_mismatch_without_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sdk: bytes
) -> None:
    requests = _serve_sdk(
        monkeypatch,
        _StreamingResponse([b"bad", ConnectionResetError()]),
        _StreamingResponse(
            [sdk[3:]],
            status=206,
            headers={"Content-Range": f"bytes 3-{len(sdk) - 1}/{len(sdk)}"},
        ),
    )
    with pytest.raises(NotTrusted, match=hashlib.sha256(b"bad" + sdk[3:]).hexdigest()):
        msix.build_tools(tmp_path)
    assert requests == [None, "bytes=3-"]
    assert not list(tmp_path.glob("*.part"))
    assert not list(tmp_path.glob("*.nupkg"))
    assert not (tmp_path / msix.SDK_VERSION / "x64").exists()


@pytest.mark.parametrize("length", ["²", pytest.param("9" * 5000, id="oversized")])
def test_build_tools_ignores_invalid_content_length(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sdk: bytes, length: str
) -> None:
    requests = _serve_sdk(
        monkeypatch, _StreamingResponse([sdk], headers={"Content-Length": length})
    )
    tools = msix.build_tools(tmp_path)
    assert requests == [None]
    assert (tools / "makeappx.exe").read_bytes() == b"makeappx"


def test_build_tools_retries_incomplete_read_and_unpacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = nupkg({msix.SDK_BIN + "makeappx.exe": b"makeappx"})
    monkeypatch.setattr(msix, "SDK_SHA256", hashlib.sha256(data).hexdigest())
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)

    calls = 0

    def fake_urlopen(
        url: str | urllib.request.Request, *, timeout: float
    ) -> _StreamingResponse:
        nonlocal calls
        if calls:
            assert isinstance(url, urllib.request.Request)
            assert url.get_header("Range") == "bytes=32-"
            url = url.full_url
        assert url == msix.SDK_URL
        assert timeout > 0
        calls += 1
        if calls == 1:
            return _StreamingResponse(
                [data[:32], http.client.IncompleteRead(data[:32], len(data) - 32)]
            )
        return _StreamingResponse([data])

    monkeypatch.setattr(msix.urllib.request, "urlopen", fake_urlopen)
    tools = msix.build_tools(tmp_path)
    assert calls == 2
    assert len(sleeps) == 1
    assert sleeps[0] > 0
    assert (tools / "makeappx.exe").read_bytes() == b"makeappx"
    assert (tmp_path / f"buildtools-{msix.SDK_VERSION}.nupkg").read_bytes() == data
    assert not list(tmp_path.glob("*.part"))


def test_build_tools_retries_transient_errors_before_succeeding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = nupkg({msix.SDK_BIN + "makeappx.exe": b"makeappx"})
    monkeypatch.setattr(msix, "SDK_SHA256", hashlib.sha256(data).hexdigest())
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)

    package = tmp_path / f"buildtools-{msix.SDK_VERSION}.nupkg"
    part = package.with_suffix(".nupkg.part")
    saw_staged_part = False

    def check_staging() -> None:
        nonlocal saw_staged_part
        assert part.is_file()
        assert not package.exists()
        saw_staged_part = True

    calls = 0

    def fake_urlopen(
        url: str | urllib.request.Request, *, timeout: float
    ) -> _StreamingResponse:
        nonlocal calls
        if calls:
            assert isinstance(url, urllib.request.Request)
            assert url.get_header("Range") == "bytes=16-"
            assert part.read_bytes() == data[:16]
            url = url.full_url
        else:
            assert not part.exists()
        assert url == msix.SDK_URL
        calls += 1
        if calls == 1:
            return _StreamingResponse(
                [data[:16], http.client.IncompleteRead(data[:16], len(data) - 16)]
            )
        if calls == 2:
            raise urllib.error.URLError("connection reset")
        if calls == 3:
            raise TimeoutError("timed out")
        return _StreamingResponse(
            [data[:20], data[20:50], data[50:]], on_read=check_staging
        )

    monkeypatch.setattr(msix.urllib.request, "urlopen", fake_urlopen)
    tools = msix.build_tools(tmp_path)
    assert calls == 4
    assert len(sleeps) == 3
    assert all(delay > 0 for delay in sleeps)
    assert saw_staged_part
    assert (tools / "makeappx.exe").read_bytes() == b"makeappx"
    assert package.read_bytes() == data
    assert not list(tmp_path.glob("*.part"))


def test_build_tools_retries_truncated_content_length_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = nupkg({msix.SDK_BIN + "makeappx.exe": b"makeappx"})
    monkeypatch.setattr(msix, "SDK_SHA256", hashlib.sha256(data).hexdigest())
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)

    calls = 0

    def fake_urlopen(url: str, *, timeout: float) -> _StreamingResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            # Mirrors CPython HTTPResponse.read(amt): returns b"" at early EOF
            # with remaining `length > 0` instead of raising IncompleteRead.
            return _StreamingResponse(
                [data[:32]],
                length=len(data),
                headers={"Content-Length": str(len(data))},
            )
        return _StreamingResponse(
            [data],
            length=len(data),
            headers={"Content-Length": str(len(data))},
        )

    monkeypatch.setattr(msix.urllib.request, "urlopen", fake_urlopen)
    tools = msix.build_tools(tmp_path)
    assert calls == 2
    assert len(sleeps) == 1
    assert (tools / "makeappx.exe").read_bytes() == b"makeappx"
    assert not list(tmp_path.glob("*.part"))


def test_build_tools_cleans_up_part_and_invalid_nupkg_when_retries_exhausted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = nupkg({msix.SDK_BIN + "makeappx.exe": b"makeappx"})
    monkeypatch.setattr(msix, "SDK_SHA256", hashlib.sha256(data).hexdigest())
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)

    stale = tmp_path / f"buildtools-{msix.SDK_VERSION}.nupkg"
    stale.write_bytes(b"corrupt prior download")

    calls = 0

    def fake_urlopen(url: str, *, timeout: float) -> _StreamingResponse:
        nonlocal calls
        calls += 1
        return _StreamingResponse(
            [data[:16], http.client.IncompleteRead(data[:16], len(data) - 16)]
        )

    monkeypatch.setattr(msix.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(http.client.IncompleteRead):
        msix.build_tools(tmp_path)
    assert not list(tmp_path.glob("*.part"))
    assert not list(tmp_path.glob("*.nupkg"))
    assert not (tmp_path / msix.SDK_VERSION / "x64").exists()
    assert calls == msix.SDK_DOWNLOAD_ATTEMPTS
    assert len(sleeps) == msix.SDK_DOWNLOAD_ATTEMPTS - 1


def test_build_tools_refuses_hash_mismatch_immediately_and_cleans_up_part_and_stale_nupkg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_data = nupkg({msix.SDK_BIN + "makeappx.exe": b"someone else's"})
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)

    package = tmp_path / f"buildtools-{msix.SDK_VERSION}.nupkg"
    part = package.with_suffix(".nupkg.part")
    package.write_bytes(b"stale invalid package")

    calls = 0

    def check_staging() -> None:
        assert part.is_file()
        assert not package.exists()

    def fake_urlopen(url: str, *, timeout: float) -> _StreamingResponse:
        nonlocal calls
        calls += 1
        return _StreamingResponse([bad_data], on_read=check_staging)

    monkeypatch.setattr(msix.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(NotTrusted):
        msix.build_tools(tmp_path)
    assert calls == 1
    assert sleeps == []
    assert not list(tmp_path.glob("*.part"))
    assert not list(tmp_path.glob("*.nupkg"))
    assert not (tmp_path / msix.SDK_VERSION / "x64").exists()


def test_signing_is_for_a_rehearsal_only(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        msix.main(["pack", "0.1.0", str(tmp_path), str(tmp_path / "o.msix"),
                   "--sign", str(tmp_path / "t.pfx")])  # fmt: skip


def test_a_folder_without_the_app_isnt_packed(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        msix.pack("0.1.0", tmp_path, tmp_path / "o.msix", tools=tmp_path)
