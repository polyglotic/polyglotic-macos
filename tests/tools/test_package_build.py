"""The packaging build's own rules (decision 0016), without PyInstaller:
what may never be in the packed app, the licences collected, Windows' file
properties. Windows package and Release run the build
via.github/actions/build-and-pack."""

import ast
import gzip
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
from collections.abc import Iterator, Mapping
from importlib.metadata import Distribution
from pathlib import Path
from types import MappingProxyType

import pytest
from tests.sqlite_files import disposable_directory
from tools.package import build, history_evidence, lazy_imports, pack_identity, stamp

from polyglotic_desktop.core.releases.identity import flavour
from polyglotic_desktop.ui.interface_language import OFFERED


def packed(tmp_path: Path, layout: build.Layout = build.WINDOWS) -> Path:
    """Real entries for the layout's existence checks and recursive token scan."""
    folder = tmp_path / layout.folder
    files = [folder / need for need in build.needed(layout)]
    for parent in {path.parent for path in files}:
        parent.mkdir(parents=True, exist_ok=True)
    # Only the names matter for required parts. Share one empty file
    # inside this tree. Tests move or unlink entries and create any
    # content-bearing files separately so no sibling can change in place.
    empty, *others = files
    empty.touch()
    for path in others:
        try:
            path.hardlink_to(empty)
        except (OSError, NotImplementedError):
            # Also exercise package discovery on volumes without hard links.
            path.touch(exist_ok=False)
    return folder


def _check_lazy_modules(
    folder: Path, layout: build.Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = lazy_imports.hidden_imports()
    modules = ["polyglotic_desktop.main", *expected]
    with monkeypatch.context() as patch:
        patch.setattr(build, "archive_modules", lambda exe: modules)
        assert build.problems(folder, layout) == []
        dropped = expected[0]
        modules.remove(dropped)
        assert build.problems(folder, layout) == [f"missing from the code: {dropped}"]


def test_a_missing_lazy_module_is_a_problem_on_macos(
    disposable_store_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _check_lazy_modules(
        packed(disposable_store_dir, build.MACOS), build.MACOS, monkeypatch
    )


def test_windows_package_contents(
    disposable_store_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    subtests: pytest.Subtests,
) -> None:
    # Each layout has one private tree. Change only the simulated archive
    # until all checks that need the complete on-disk package have run.
    folder = packed(disposable_store_dir)
    with subtests.test("missing lazy module"):
        _check_lazy_modules(folder, build.WINDOWS, monkeypatch)
    with (
        subtests.test("lazy modules from the build's own source"),
        monkeypatch.context() as patch,
    ):
        _check_build_source(folder, disposable_store_dir, patch)

    modules = [
        "polyglotic_desktop.main",
        "polyglotic_desktop.core.listening.timing",
        *lazy_imports.hidden_imports(),
    ]
    monkeypatch.setattr(build, "archive_modules", lambda exe: modules)
    with subtests.test("whole package"):
        assert build.problems(folder) == []
    with (
        subtests.test("tests and tools in the archive"),
        monkeypatch.context() as patch,
    ):
        extra = ["tests.fakes", "tools.dictionaries.build", "polyglotic_desktop.test_x"]
        patch.setattr(build, "archive_modules", lambda exe: modules + extra)
        assert build.problems(folder) == [
            "a test or tool in the code: tests.fakes",
            "a test or tool in the code: tools.dictionaries.build",
            "a test or tool in the code: polyglotic_desktop.test_x",
        ]

    with subtests.test("missing dictionary"):
        dictionary = folder / "dictionaries" / "cedict.sqlite"
        parked = dictionary.rename(disposable_store_dir / dictionary.name)
        try:
            assert build.problems(folder) == ["missing: dictionaries/cedict.sqlite"]
        finally:
            parked.rename(dictionary)
    with subtests.test("environment file and device token"):
        (folder / "_internal" / ".env").write_text("SECRET=1")
        token = "pgd_" + "A" * 43
        (folder / "_internal" / "notes.dat").write_bytes(
            b"\x00" + token.encode() + b"\x00"
        )
        found = build.problems(folder)
        assert "an environment file: _internal/.env" in found
        assert "something shaped like a device token: _internal/notes.dat" in found


def _check_build_source(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synthetic_repo = tmp_path / "repo"
    synthetic_main = (
        synthetic_repo / "src" / "polyglotic_desktop" / "main" / "__init__.py"
    )
    synthetic_main.parent.mkdir(parents=True)
    synthetic_main.write_text(
        '_LAZY_EXPORTS = {"synthetic": ("adapters.synthetic_lazy", "Synthetic")}\n',
        encoding="utf-8",
    )
    modules = ["polyglotic_desktop.main"]
    monkeypatch.setattr(build, "REPO", synthetic_repo)
    monkeypatch.setattr(build, "archive_modules", lambda exe: modules)
    assert build.problems(folder) == [
        "missing from the code: polyglotic_desktop.adapters.synthetic_lazy"
    ]
    modules.append("polyglotic_desktop.adapters.synthetic_lazy")
    assert build.problems(folder) == []


def test_a_failed_lazy_export_in_check_install_is_a_build_problem() -> None:
    assert build.lazy_exports_loaded({"lazy_exports_failed": {}}) == []
    assert build.lazy_exports_loaded({}) == [
        "--check-install didn't check lazy exports"
    ]
    error = (
        "ModuleNotFoundError: No module named 'polyglotic_desktop.adapters.relaunch'"
    )
    assert build.lazy_exports_loaded(
        {"lazy_exports_failed": {"relaunch_app": error}}
    ) == [f"lazy export relaunch_app failed in the packed app: {error}"]


@pytest.fixture(scope="module")
def runtime_packages() -> Mapping[str, Distribution]:
    return MappingProxyType(
        {d.metadata["Name"].lower(): d for d in build.runtime_distributions()}
    )


def test_the_licences_cover_every_runtime_package_and_no_dev_tool(
    runtime_packages: Mapping[str, Distribution],
) -> None:
    names = runtime_packages.keys()
    for bundled in ("numpy", "onnxruntime", "pydantic", "soundfile", "websockets"):
        assert bundled in names
    assert any(name.startswith("pyside6") for name in names)
    for never in ("pytest", "mypy", "ruff", "pyinstaller", "polyglotic-desktop"):
        assert never not in names


def test_windows_file_properties_carry_the_version() -> None:
    text = build.version_info("0.1.0")
    ast.parse(text)  # PyInstaller evaluates it as Python
    assert "filevers=(0, 1, 0, 0)" in text
    assert "StringStruct('ProductVersion', '0.1.0')" in text
    assert "StringStruct('ProductName', 'Polyglotic')" in text


def test_only_packages_in_the_packed_app_have_their_licences_copied(
    tmp_path: Path, runtime_packages: Mapping[str, Distribution]
) -> None:
    (tmp_path / "_internal" / "numpy").mkdir(parents=True)
    dists = runtime_packages
    assert build.is_bundled(dists["numpy"], tmp_path, set())
    assert build.is_bundled(dists["pydantic"], tmp_path, {"pydantic"})
    assert not build.is_bundled(dists["pydantic"], tmp_path, {"numpy"})
    assert not build.is_bundled(dists["cffi"], tmp_path, set())
    (tmp_path / "_internal" / "_cffi_backend.cp312-win_amd64.pyd").write_bytes(b"")
    assert build.is_bundled(dists["cffi"], tmp_path, set())


def test_the_icon_is_one_ico_at_windows_six_sizes(tmp_path: Path) -> None:
    """Symbol A for the exe and Velopack's installer: 16-48 px as 32-bit
    bitmaps with their mask, 256 px as PNG."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    # the widgets' application, as the view tests' (it serves the build too)
    _app = QApplication.instance() or QApplication([])
    path = tmp_path / "Polyglotic.ico"
    build.write_icon(path)
    data = path.read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data)
    assert (reserved, kind, count) == (0, 1, 6)
    sides = []
    for i in range(count):
        width, height, _, _, planes, bits, size, offset = struct.unpack_from(
            "<BBBBHHII", data, 6 + 16 * i
        )
        side = width or 256
        sides.append(side)
        assert (height or 256, planes, bits) == (side, 1, 32)
        image = data[offset : offset + size]
        if side == 256:
            assert image.startswith(b"\x89PNG\r\n\x1a\n")
        else:
            header, w, h = struct.unpack_from("<Iii", image)
            assert (header, w, h) == (40, side, side * 2)  # colours, then mask
            assert size == 40 + side * side * 4 + (side + 31) // 32 * 4 * side
    assert sides == [16, 20, 24, 32, 48, 256]
    assert len(data) < 60_000


def test_the_icons_masters_and_heading_faces_are_needed_in_the_packed_app() -> None:
    needed = set(build.NEEDED)
    assert "_internal/PySide6/Qt6Svg.dll" in needed
    for part in (
        "icons/polyglotic.svg",
        "icons/tray-dark-listening.svg",
        "fonts/Literata-SemiBold.ttf",
        "fonts/Literata-OFL.txt",
    ):
        assert f"_internal/polyglotic_desktop/ui/assets/{part}" in needed


def test_the_interface_translations_are_needed_though_not_committed() -> None:
    """The build compiles translations even in a checkout without generated catalogs."""
    needed = [n for n in build.NEEDED if n.endswith(".qm") and "assets" in n]
    assert needed == [
        f"_internal/polyglotic_desktop/ui/assets/translations/polyglotic_{code}.qm"
        for code in OFFERED
    ]
    assert (
        "_internal/polyglotic_desktop/ui/assets/translations/polyglotic_en.qm" in needed
    )
    # Qt's own words (OK, Cancel) for each language Qt has them in
    qts = [n for n in build.NEEDED if "qtbase_" in n]
    assert qts == [
        f"_internal/PySide6/translations/qtbase_{code}.qm"
        for code in build.QT_LANGUAGES
    ]


@pytest.mark.windows_only
def test_the_package_keeps_qts_own_words_for_the_languages_qt_has() -> None:
    """Qt's words (OK, Cancel) are found where Windows' PySide6 keeps them,
    beside lrelease - the folder the packed app copies. Linux's wheel
    keeps them elsewhere, and the app is packed on Windows only."""
    assert {"zh_CN", "zh_TW", "es", "ja"} <= set(build.QT_LANGUAGES)
    assert not {"th", "vi", "id", "fil"} & set(build.QT_LANGUAGES)


def test_the_packed_apps_check_has_a_data_folder_of_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use a fresh data directory so the packaged app check leaves the runner's profile
    untouched."""
    work = tmp_path / "work"
    left = work / "check-install-data" / "learning-zh.sqlite"
    left.parent.mkdir(parents=True)
    left.write_bytes(b"from an earlier build")
    started: list[list[str]] = []

    def run(argv: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        started.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(build, "WORK", work)
    monkeypatch.setattr(build.subprocess, "run", run)
    build.check_install(tmp_path / "Polyglotic")
    (argv,) = started
    assert argv[argv.index("--data") + 1] == str(work / "check-install-data")
    assert (work / "check-install-data").is_dir()
    assert not left.exists()


def test_a_mac_judges_the_start_after_macos_first_look_at_the_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A newly signed app's first launch on a Mac carries
    Gatekeeper's first look (1.775 s on GitHub's Mac), once per build; that
    launch settles the app and is kept, the second is judged. Windows
    launches once, as before."""
    launches = iter([1.775, 0.82, 0.9])

    def check(folder: Path, layout: object = None) -> dict[str, object]:
        return {"exit_code": 0, "launch_seconds": next(launches), "version": "0.0.1"}

    monkeypatch.setattr(build, "check_install", check)
    judged = build.settled_check_install(Path("dist/Polyglotic.app"), build.MACOS)
    assert judged["launch_seconds"] == 0.82
    assert judged["first_launch"] == {
        "exit_code": 0,
        "launch_seconds": 1.775,
        "window_seconds": None,
        "wall_seconds": None,
    }
    assert build.over_start_budget(judged) == []
    assert build.first_launch_failed(judged) == []
    windows = build.settled_check_install(Path("dist/Polyglotic"), build.WINDOWS)
    assert windows["launch_seconds"] == 0.9 and "first_launch" not in windows
    assert build.first_launch_failed({"first_launch": {"exit_code": 1}}) == [
        "the first launch failed: {'exit_code': 1}"
    ]


def test_a_packed_window_over_its_budget_is_a_problem() -> None:
    """The packed app's main window within START_PACKED, timed by its own install
    check."""
    assert build.over_start_budget({"launch_seconds": 0.7, "window_seconds": 0.2}) == []
    # the person's wait counts from the launch, not from the check's start
    #: a window quick after the imports but slow to launch
    # is over
    assert build.over_start_budget({"launch_seconds": 1.2, "window_seconds": 0.3}) == [
        "the main window took 1.2 s from launch, over 1000 ms"
    ]
    assert build.over_start_budget({"window_seconds": 0.4}) == []
    assert build.over_start_budget({"window_seconds": 1.6}) == [
        (
            "the main window took 1.6 s from the check's start (launch time unread),"
            " over 1000 ms"
        )
    ]
    assert build.over_start_budget({}) == [
        "--check-install didn't time the main window"
    ]


def test_githubs_mac_holds_the_start_to_a_ceiling_of_its_own() -> None:
    github = {"RUNNER_ENVIRONMENT": "github-hosted"}
    assert build.start_limit_ms(build.MACOS, github) == 2500
    assert build.start_limit_ms(build.MACOS, {}) == 1000
    assert (
        build.start_limit_ms(build.MACOS, {"RUNNER_ENVIRONMENT": "self-hosted"}) == 1000
    )
    assert build.start_limit_ms(build.WINDOWS, github) == 1000
    run3: dict[str, object] = {"launch_seconds": 1.627, "window_seconds": 0.816}
    assert (
        build.over_start_budget(run3, build.start_limit_ms(build.MACOS, github)) == []
    )
    assert build.over_start_budget(run3, build.start_limit_ms(build.MACOS, {})) == [
        "the main window took 1.627 s from launch, over 1000 ms"
    ]
    assert build.over_start_budget({"launch_seconds": 3.3}, 2500) == [
        "the main window took 3.3 s from launch, over 2500 ms"
    ]


@pytest.fixture(scope="module")
def pack_script() -> str:
    return (Path(build.__file__).parent / "pack.sh").read_text(encoding="utf-8")


def test_the_installer_gives_the_app_and_its_shortcuts_one_taskbar_id(
    pack_script: str,
) -> None:
    """Decision 0057: Velopack names the
    installed app's process and its Start-menu and desktop shortcuts by the
    pack's `--aumid`. Without it the shortcuts had no ID and the process
    `velopack.Polyglotic`, so a pinned shortcut and the running app were two
    buttons. The ID is the pack ID's `.Desktop` - the app's own from source
    (main.TASKBAR_ID) - so a rehearsal's own pack ID changes it too."""
    from polyglotic_desktop.main import TASKBAR_ID

    pack_id = flavour("release").pack_id  # pack.sh's, from pack_identity
    assert '--packId "$id"' in pack_script
    assert '--aumid "$id.Desktop"' in pack_script
    assert f"{pack_id}.Desktop" == TASKBAR_ID


def test_every_pack_of_a_version_carries_its_release_notes(pack_script: str) -> None:
    """Decision 0090: the feed carries each version's
    notes (`vpk pack --releaseNotes`), and the app's offer to restart into
    an update shows their first lines. The build and each promotion pass
    the same notes - a promotion's manifest must be the build's but for the
    channel (`promote compare`)."""
    assert "notes=${6:-}" in pack_script
    assert '${notes:+--releaseNotes "$notes"}' in pack_script
    repo = Path(build.__file__).parents[2]
    action = (repo / ".github" / "actions" / "build-and-pack" / "action.yml").read_text(
        encoding="utf-8"
    )
    release = (repo / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8"
    )
    for text in (action, release):
        packs = [
            line for line in text.splitlines() if "bash tools/package/pack.sh" in line
        ]
        assert packs and all(line.rstrip().endswith('"$notes"') for line in packs)
        assert 'python -m tools.package.release_notes "$TAG" --out "$notes"' in text


def test_a_downloaded_pack_must_work_in_the_packed_app_without_simplemma() -> None:
    """Decision 0123: the release build's check tries a
    pack, and fails a build that can't open one, or that carries simplemma."""
    tried = {"unpacked": True, "opened": True, "found": "рука", "simplemma": False}
    assert build.packs_as_decided({"dictionary_pack": tried}) == []
    assert build.packs_as_decided(
        {"dictionary_pack": {**tried, "simplemma": True}}
    ) == ["simplemma is in the build: decision 0123 keeps it out"]
    assert build.packs_as_decided({}) == [
        "--check-install didn't try a dictionary pack"
    ]


@pytest.fixture(scope="module")
def japanese_pack() -> Iterator[tuple[Path, bytes]]:
    from tests.packs_storage import tiny_pack

    # Keep one real pack with its adjacent credits for the local-build case.
    with disposable_directory() as built:
        yield built, tiny_pack(built, language="ja", dictionary="jmdict").read_bytes()


type PackManifest = dict[str, dict[str, dict[str, str]]]


@pytest.fixture
def published_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, japanese_pack: tuple[Path, bytes]
) -> PackManifest:
    _, raw = japanese_pack
    packed = gzip.compress(raw, mtime=0)
    manifest = tmp_path / "bundled.json"
    contents = {
        "languages": {
            "ja": {
                "file": "jmdict-en-2026.11.16.sqlite",
                "url": "https://example.invalid/jmdict.gz",
                "gz_sha256": hashlib.sha256(packed).hexdigest(),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "credits_from": "jmdict.CREDITS.md",
            }
        }
    }
    manifest.write_text(json.dumps(contents))
    monkeypatch.setattr(build, "BUNDLED_PACKS_MANIFEST", manifest)
    monkeypatch.setattr(
        build.urllib.request, "urlopen", lambda _url: io.BytesIO(packed)
    )
    return contents


@pytest.mark.usefixtures("published_pack")
def test_a_build_without_a_local_pack_build_still_ships_the_credits(
    tmp_path: Path,
) -> None:
    from tools.dictionaries import packs

    empty = tmp_path / "no-pack-build"
    empty.mkdir()
    folder = tmp_path / "Polyglotic" / "dictionaries" / build.IN_THE_INSTALLER
    build.bundle_packs(["ja"], empty, folder, "0.1.5")
    shipped = (folder / "jmdict.CREDITS.md").read_text(encoding="utf-8")
    assert shipped == packs.credits(packs.PACKS["ja"])
    assert "JMdict" in shipped and "CC BY-SA 4.0" in shipped


def test_bundled_japanese_is_the_published_pack_pinned_by_both_digests(
    tmp_path: Path,
    japanese_pack: tuple[Path, bytes],
    published_pack: PackManifest,
) -> None:
    """The build downloads one English JMDict edition without rewriting it."""
    built, raw = japanese_pack
    folder = tmp_path / "Polyglotic" / "dictionaries" / build.IN_THE_INSTALLER
    copied = build.bundle_packs(["ja"], built, folder, "0.1.5")
    assert sorted(p.name for p in folder.iterdir()) == [
        "bundled_packs.json",
        "jmdict-en-2026.11.16.sqlite",
        "jmdict.CREDITS.md",
    ]
    assert copied[0].read_bytes() == raw
    assert (folder / "jmdict.CREDITS.md").read_text() == "# credits\n"
    installed = json.loads((folder / "bundled_packs.json").read_text())
    assert (
        installed["packs"][copied[0].name]["sha256"] == hashlib.sha256(raw).hexdigest()
    )

    published_pack["languages"]["ja"]["gz_sha256"] = "0" * 64
    build.BUNDLED_PACKS_MANIFEST.write_text(json.dumps(published_pack))
    with pytest.raises(ValueError, match="compressed digest mismatch"):
        build.bundle_packs(["ja"], built, tmp_path / "bad", "0.1.5")


def test_every_platform_build_carries_japanese_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shared packaging entry point serves Windows, macOS and Linux."""
    called: list[tuple[str, ...]] = []

    def package(*_args: object) -> int:
        called.append(tuple(_args[4]))  # type: ignore[arg-type]
        return 0

    monkeypatch.setattr(build, "build", package)
    assert build.main(["v0.1.5"]) == 0
    assert called == [("ja",)]
    assert [layout.folder for layout in (build.WINDOWS, build.MACOS, build.LINUX)] == [
        "Polyglotic",
        "Polyglotic.app",
        "Polyglotic",
    ]


def test_linux_package_contents(
    disposable_store_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    subtests: pytest.Subtests,
) -> None:
    folder = packed(disposable_store_dir, build.LINUX)
    with subtests.test("missing lazy module"):
        _check_lazy_modules(folder, build.LINUX, monkeypatch)
    modules = [
        "polyglotic_desktop.main",
        "polyglotic_desktop.core.listening.timing",
        *lazy_imports.hidden_imports(),
    ]
    monkeypatch.setattr(build, "archive_modules", lambda exe: modules)
    with subtests.test("Qt X11 plugin and libxcb cursor"):
        _check_linux_qt(folder)
    with subtests.test("system fontconfig and freetype"):
        _check_system_fonts(folder)


def _check_linux_qt(folder: Path) -> None:
    """Qt's X11 plugin can't load without
    libxcb-cursor, which no desktop is sure to have - the app would exit at
    once, saying so only to a terminal. Both are needed in the build."""
    needed = build.needed(build.LINUX)
    assert "Polyglotic" in needed
    assert "_internal/PySide6/Qt/plugins/platforms/libqxcb.so" in needed
    assert "_internal/libxcb-cursor.so.0" in needed
    # Without IBus's input method plugin, nothing but Latin letters
    # could be typed into the app's boxes
    contexts = "_internal/PySide6/Qt/plugins/platforminputcontexts"
    assert f"{contexts}/libibusplatforminputcontextplugin.so" in needed
    assert f"{contexts}/libcomposeplatforminputcontextplugin.so" in needed
    assert "_internal/PySide6/Qt/lib/libQt6DBus.so.6" in needed
    # Without Qt's portal theme, Save transcript and the export for
    # Anki opened Qt's own dialog, never the desktop's (decision 0280)
    themes = "_internal/PySide6/Qt/plugins/platformthemes"
    assert f"{themes}/libqxdgdesktopportal.so" in needed
    # Without Qt's SVG imageformat plugin, checked checkboxes drew solid
    # accent squares with no tick
    assert "_internal/PySide6/Qt/plugins/imageformats/libqsvg.so" in needed
    assert "_internal/PySide6/Qt/plugins/iconengines/libqsvgicon.so" in needed
    assert build.problems(folder, build.LINUX) == []
    cursor = folder / "_internal" / "libxcb-cursor.so.0"
    parked = cursor.rename(folder.parent / cursor.name)
    try:
        assert build.problems(folder, build.LINUX) == [
            "missing: _internal/libxcb-cursor.so.0"
        ]
    finally:
        parked.rename(cursor)


def _check_system_fonts(folder: Path) -> None:
    """Ubuntu 22.04's fontconfig, bundled, complained 45 times at each
    start on Fedora; the system's own reads the system's own settings."""
    for name in ("libfontconfig.so.1", "libfreetype.so.6"):
        (folder / "_internal" / name).write_bytes(b"")
    assert build.problems(folder, build.LINUX) == [
        "the system's own, bundled: _internal/libfontconfig.so.1",
        "the system's own, bundled: _internal/libfreetype.so.6",
    ]
    spec = build.SPEC.read_text(encoding="utf-8")
    assert r'LINUX_SYSTEM = [r"^libfontconfig\.so", r"^libfreetype\.so"]' in spec


def test_linux_is_packed_as_one_unversioned_appimage(pack_script: str) -> None:
    """One file, Polyglotic.AppImage, at every version: where the learner
    keeps it, and anything pointing at it, survive each update."""
    linux = pack_script[pack_script.index("linux-*)") :]
    linux = linux[: linux.index(";;")]
    assert "--runtime linux-x64" in linux and "--mainExe Polyglotic " in linux
    assert 'mv -f "$outdir/$id-$channel.AppImage" "$outdir/$id.AppImage"' in linux
    assert "--aumid" not in linux  # Windows' taskbar ID only


@pytest.fixture
def no_pyinstaller(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Every command the build would run, none of them run."""
    called: list[object] = []
    monkeypatch.setattr(build.subprocess, "run", lambda *a, **k: called.append(a))
    for name in (stamp.FLAVOUR_ENV, stamp.FEED_ENV, stamp.HOTKEYS_ENV):
        monkeypatch.delenv(name, raising=False)
    return called


def test_a_build_in_the_wrong_environment_is_refused_before_pyinstaller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_pyinstaller: list[object]
) -> None:
    monkeypatch.setenv(stamp.FLAVOUR_ENV, "preview")
    with pytest.raises(ValueError, match="a release build in a 'preview' environment"):
        build.build("v0.1.13", "win-x64-alpha", tmp_path, tmp_path / "out")
    monkeypatch.delenv(stamp.FLAVOUR_ENV)
    with pytest.raises(
        ValueError, match="a rehearsal build in a 'release' environment"
    ):
        build.build("v0.1.13", "win-x64-alpha", tmp_path, tmp_path / "out",
                    build_flavour="rehearsal")  # fmt: skip
    assert no_pyinstaller == []


def test_a_release_given_a_private_feed_is_refused_before_pyinstaller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_pyinstaller: list[object]
) -> None:
    monkeypatch.setenv(stamp.FEED_ENV, str(tmp_path / "feed"))
    with pytest.raises(ValueError, match="a release takes no"):
        build.build("v0.1.13", "win-x64-alpha", tmp_path, tmp_path / "out")
    assert no_pyinstaller == []


def test_a_previews_build_inputs_are_stamped_and_read_back() -> None:
    feed = str(Path.cwd() / "feed")
    environ = {
        stamp.FLAVOUR_ENV: "preview",
        stamp.FEED_ENV: feed,
        stamp.HOTKEYS_ENV: "1",
    }
    inputs = stamp.build_inputs("preview", environ)
    text = stamp.stamp("0.1.14", "win-x64-alpha", "2026-11-29T00:00:00Z", **inputs)
    read = pack_identity.from_stamp(json.loads(text))
    assert (read.stamp, read.updates, read.global_hotkeys) == ("preview", feed, True)
    assert stamp.build_inputs("release", {}) == {"flavour": "release"}
    assert "flavour" not in json.loads(stamp.stamp("0.1.14", "win-x64-alpha"))
    with pytest.raises(ValueError, match="isn't a folder"):
        stamp.build_inputs("preview", {stamp.FLAVOUR_ENV: "preview",
                                       stamp.FEED_ENV: "https://updates.polyglotic.io/"})  # fmt: skip


# -- the pack: pack.sh's arguments to vpk, per flavour --

MAINS_RELEASE_PACK = [
    "vpk", "pack", "--packId", "Polyglotic", "--packVersion", "0.1.14",
    "--aumid", "Polyglotic.Desktop", "--packTitle", "Polyglotic",
    "--packAuthors", "Polyglotic", "--packDir", "dist/Polyglotic",
    "--mainExe", "Polyglotic.exe", "--icon", "Polyglotic.ico",
    "--releaseNotes", "notes.md", "--runtime", "win-x64",
    "--channel", "win-x64-alpha", "--outputDir", "releases", "--noPortable",
]  # fmt: skip
needs_bash = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="a bare bash on Windows is WSL's",
)
STAND_IN_VPK = """#!/bin/bash
if [ "$1" = publish ]; then
  mkdir publish
  cp Setup.exe publish/Installer.exe
  exit
fi
printf "%s\\n" "$@"
for a in "$@"; do last=$a; done
if [ "$last" = --noPortable ]; then
  mkdir -p "$VPK_OUT"
  touch "$VPK_OUT/$4-$VPK_CHANNEL-Setup.exe"
else
  touch "$VPK_OUT/Polyglotic-$VPK_CHANNEL.AppImage"
fi
"""
"""A stand-in `dotnet` that records what vpk was given (and, for Linux,
leaves the AppImage pack.sh renames)."""


@pytest.fixture(scope="module")
def dotnet_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    bin_dir = tmp_path_factory.mktemp("vpk")
    command = bin_dir / "dotnet"
    command.write_text(STAND_IN_VPK, encoding="utf-8", newline="\n")
    command.chmod(0o755)
    return bin_dir


def vpk_arguments(
    dotnet_dir: Path,
    tmp_path: Path,
    flavour_name: str | None,
    packdir: str = "dist/Polyglotic",
    channel: str = "win-x64-alpha",
) -> list[str]:
    """What pack.sh hands vpk."""
    out = "releases" if channel.startswith("win") else str(tmp_path)
    uv = Path(shutil.which("uv") or os.environ["UV"]).parent
    env = dict(
        os.environ,
        PATH=os.pathsep.join([str(dotnet_dir), str(uv), os.environ["PATH"]]),
        PYTHONDONTWRITEBYTECODE="1",
        VPK_OUT=out,
        VPK_CHANNEL=channel,
        UV_PROJECT=str(Path(build.__file__).parents[2]),
        PYTHONPATH=str(Path(build.__file__).parents[2]),
    )
    env.pop(stamp.FLAVOUR_ENV, None)
    if flavour_name is not None:
        env[stamp.FLAVOUR_ENV] = flavour_name
    script = Path(build.__file__).parent / "pack.sh"
    run = subprocess.run(
        [
            "bash",
            str(script),
            "0.1.14",
            channel,
            packdir,
            out,
            "Polyglotic.ico",
            "notes.md",
        ],
        stdout=subprocess.PIPE,
        env=env,
        check=True,
        cwd=tmp_path,
    )
    return run.stdout.decode().splitlines()


@needs_bash
def test_the_release_is_packed_as_main_packed_it(
    tmp_path: Path, dotnet_dir: Path
) -> None:
    """The real release keeps its shortcuts: pack.sh passes vpk exactly
    main's arguments, flavour named or not."""
    assert vpk_arguments(dotnet_dir, tmp_path, None) == MAINS_RELEASE_PACK
    assert vpk_arguments(dotnet_dir, tmp_path, "release") == MAINS_RELEASE_PACK
    linux = vpk_arguments(dotnet_dir, tmp_path, None, channel="linux-x64-alpha")
    assert "--shortcuts" not in linux
    assert linux[linux.index("--packId") + 1] == "Polyglotic"
    assert linux[linux.index("--packTitle") + 1] == "Polyglotic"


@needs_bash
@pytest.mark.parametrize("name", ["preview", "rehearsal"])
def test_a_flavours_pack_differs_from_the_release_only_in_who_it_is(
    tmp_path: Path, dotnet_dir: Path, name: str
) -> None:
    """One build, stamped: the same arguments but the pack ID (and the
    taskbar's ID with it), the title and the shortcuts - a rehearsal's
    none at all."""
    own = flavour(name)
    expected = list(MAINS_RELEASE_PACK)
    expected[expected.index("--packId") + 1] = own.pack_id
    expected[expected.index("--aumid") + 1] = f"{own.pack_id}.Desktop"
    expected[expected.index("--packTitle") + 1] = own.title
    at = expected.index("--icon")
    expected[at:at] = ["--shortcuts", str(own.shortcuts)]
    assert vpk_arguments(dotnet_dir, tmp_path, name) == expected
    assert own.shortcuts == ("" if name == "rehearsal" else "StartMenuRoot")


@needs_bash
def test_a_build_is_never_packed_as_another_flavour(
    tmp_path: Path, dotnet_dir: Path
) -> None:
    """The app's stamp in the pack folder decides: a preview build packed
    as the release is refused before vpk runs."""
    app = tmp_path / "app"
    (app / "_internal" / "polyglotic_desktop").mkdir(parents=True)
    (app / "_internal" / "polyglotic_desktop" / "release.json").write_text(
        stamp.stamp("0.1.14", "win-x64-alpha", flavour="preview"), encoding="utf-8"
    )
    with pytest.raises(subprocess.CalledProcessError) as error:
        vpk_arguments(dotnet_dir, tmp_path, None, str(app))
    assert error.value.stdout == b""
    assert (
        vpk_arguments(dotnet_dir, tmp_path, "preview", str(app))[3]
        == "PolygloticPreview"
    )


def test_the_pack_identity_reads_no_qt() -> None:
    check = (
        "import sys; import tools.package.pack_identity;"
        " assert not any(n.startswith('PySide6') for n in sys.modules), 'Qt'"
    )
    done = subprocess.run(
        [sys.executable, "-B", "-c", check],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(build.__file__).parents[2],
    )
    assert done.returncode == 0, done.stderr


# -- packaged History survival evidence contract --


def _staged_app(
    root: Path,
    *,
    version: str = "0.2.2",
    channel: str = "win-x64-alpha",
    flavour_name: str = "release",
) -> Path:
    folder = root / "Polyglotic"
    stamp_file = folder / "_internal" / "polyglotic_desktop" / "release.json"
    stamp_file.parent.mkdir(parents=True, exist_ok=True)
    fields: dict[str, object] = {"version": version, "channel": channel}
    if flavour_name != "release":
        fields["flavour"] = flavour_name
    stamp_file.write_text(json.dumps(fields), encoding="utf-8")
    exe = folder / "Polyglotic.exe"
    exe.write_bytes(b"exe-bytes")
    return folder


def _valid_receipt(
    expected: history_evidence.ExpectedArtifact,
) -> dict[str, object]:
    return {
        "schema_version": history_evidence.SCHEMA_VERSION,
        "challenge": expected.challenge,
        "version": expected.version,
        "channel": expected.channel,
        "flavour": expected.flavour,
        "platform": expected.platform,
        "layout": expected.layout,
        "executable": expected.executable,
        "stamp_sha256": expected.stamp_sha256,
        "tree_sha256": expected.tree_sha256,
        "duration_seconds": 12.5,
        "checks": dict.fromkeys(history_evidence.REQUIRED_CHECKS, True),
        "counts": dict.fromkeys(history_evidence.REQUIRED_COUNTS, 42),
    }


def _expected_for(folder: Path) -> history_evidence.ExpectedArtifact:
    return history_evidence.expected_artifact(
        folder,
        code_dir="_internal",
        executable="Polyglotic.exe",
        layout="windows",
        platform="win32",
        version="0.2.2",
        channel="win-x64-alpha",
        flavour="release",
        challenge=history_evidence.new_challenge(),
    )


def test_history_evidence_accepts_fresh_complete_receipt(tmp_path: Path) -> None:
    folder = _staged_app(tmp_path)
    expected = _expected_for(folder)
    payload = _valid_receipt(expected)
    result = history_evidence.validate_receipt(
        json.dumps(payload).encode("utf-8"),
        expected,
        child_exit=0,
        tree_sha256_after=expected.tree_sha256,
    )
    assert result.ok
    assert result.problems == ()
    assert result.summary == {
        "status": "passed",
        "schema_version": history_evidence.SCHEMA_VERSION,
        "challenge": expected.challenge,
        "stamp_sha256": expected.stamp_sha256,
        "tree_sha256": expected.tree_sha256,
        "problems": [],
        "counts": dict.fromkeys(history_evidence.REQUIRED_COUNTS, 42),
        "duration_seconds": 12.5,
    }


def test_history_evidence_rejects_bad_receipts_and_bindings(tmp_path: Path) -> None:
    folder = _staged_app(tmp_path)
    expected = _expected_for(folder)
    base = _valid_receipt(expected)

    def check(raw: bytes, **kwargs: object) -> tuple[str, ...]:
        return history_evidence.validate_receipt(
            raw,
            expected,
            **kwargs,  # type: ignore[arg-type]
        ).problems

    assert check(b"{not-json") == ("history_malformed_receipt",)
    assert check(b'{"a": 1, "a": 2}') == ("history_malformed_receipt",)
    assert check(b'{"a": NaN}') == ("history_malformed_receipt",)
    assert check(b" " * (history_evidence.RECEIPT_MAX_BYTES + 1)) == (
        "history_malformed_receipt",
    )
    assert check(json.dumps(base).encode("utf-8"), child_exit=1) == (
        "history_child_failed",
    )
    assert check(json.dumps(base).encode("utf-8"), timed_out=True) == (
        "history_timeout",
    )
    assert check(json.dumps(base).encode("utf-8"), tree_sha256_after="0" * 64) == (
        "history_artifact_changed",
    )

    leaked = {**base, "token": "secret"}
    assert check(json.dumps(leaked).encode("utf-8")) == ("history_unexpected_fields",)

    bool_schema = {**base, "schema_version": True}
    assert "history_schema_mismatch" in check(json.dumps(bool_schema).encode("utf-8"))

    for field in (
        "challenge",
        "version",
        "channel",
        "flavour",
        "platform",
        "layout",
        "executable",
        "stamp_sha256",
        "tree_sha256",
    ):
        wrong = {**base, field: "wrong"}
        assert f"history_{field}_mismatch" in check(json.dumps(wrong).encode("utf-8"))

    truthy_checks: dict[str, object] = dict.fromkeys(
        history_evidence.REQUIRED_CHECKS, True
    )
    truthy_checks["playback_matched"] = 1
    assert "history_check_failed:playback_matched" in check(
        json.dumps({**base, "checks": truthy_checks}).encode("utf-8")
    )

    missing_checks: dict[str, bool] = dict.fromkeys(
        history_evidence.REQUIRED_CHECKS, True
    )
    missing_checks.pop("never_no_new_recording")
    assert "history_missing_checks" in check(
        json.dumps({**base, "checks": missing_checks}).encode("utf-8")
    )

    zero_counts: dict[str, object] = dict.fromkeys(history_evidence.REQUIRED_COUNTS, 42)
    zero_counts["replayed_b_frames"] = 0
    assert "history_invalid_count:replayed_b_frames" in check(
        json.dumps({**base, "counts": zero_counts}).encode("utf-8")
    )

    bool_counts: dict[str, object] = dict.fromkeys(history_evidence.REQUIRED_COUNTS, 42)
    bool_counts["decoded_b_frames"] = True
    assert "history_invalid_count:decoded_b_frames" in check(
        json.dumps({**base, "counts": bool_counts}).encode("utf-8")
    )

    assert "history_invalid_duration" in check(
        json.dumps({**base, "duration_seconds": True}).encode("utf-8")
    )
    assert "history_invalid_duration" in check(
        json.dumps({**base, "duration_seconds": -1.0}).encode("utf-8")
    )


def test_history_evidence_validates_stamp_and_tree_digest(tmp_path: Path) -> None:
    folder = _staged_app(tmp_path)
    before = history_evidence.digest_tree(folder)
    assert before == history_evidence.digest_tree(folder)

    exe = folder / "Polyglotic.exe"
    exe.write_bytes(b"changed")
    assert history_evidence.digest_tree(folder) != before

    with pytest.raises(ValueError, match="history_stamp_mismatch"):
        history_evidence.expected_artifact(
            folder,
            code_dir="_internal",
            executable="Polyglotic.exe",
            layout="windows",
            platform="win32",
            version="0.2.2",
            channel="win-x64-beta",
            flavour="release",
            challenge=history_evidence.new_challenge(),
        )

    other = _staged_app(tmp_path / "missing-exe")
    (other / "Polyglotic.exe").unlink()
    with pytest.raises(ValueError, match="history_missing_executable"):
        _expected_for(other)

    missing_stamp = tmp_path / "no-stamp"
    missing_stamp.mkdir()
    (missing_stamp / "Polyglotic.exe").write_bytes(b"x")
    with pytest.raises(ValueError, match="history_missing_stamp"):
        _expected_for(missing_stamp)


def test_history_evidence_rejects_escaping_symlink(tmp_path: Path) -> None:
    folder = _staged_app(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    link = folder / "escape.txt"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this filesystem/account")
    with pytest.raises(ValueError, match="history_unsafe_link"):
        history_evidence.digest_tree(folder)


def test_history_evidence_run_probe_handles_missing_stale_mutated_and_ok(
    tmp_path: Path,
) -> None:
    folder = _staged_app(tmp_path)
    expected = _expected_for(folder)
    receipt = _valid_receipt(expected)

    stale = tmp_path / "stale.json"
    stale.write_text(json.dumps(receipt), encoding="utf-8")
    assert history_evidence.run_probe(
        [sys.executable, "-c", "pass"], expected, stale, tree_root=folder
    ).problems == ("history_stale_output",)

    absent = tmp_path / "missing.json"
    assert history_evidence.run_probe(
        [sys.executable, "-c", "pass"], expected, absent, tree_root=folder
    ).problems == ("history_missing_receipt",)

    good = tmp_path / "good.json"
    ok_script = (
        f"import json, pathlib; pathlib.Path({str(good)!r})"
        f".write_text(json.dumps({receipt!r}), encoding='utf-8')"
    )
    assert history_evidence.run_probe(
        [sys.executable, "-c", ok_script], expected, good, tree_root=folder
    ).ok

    mutated = tmp_path / "mutated.json"
    mutate_script = (
        f"import json, pathlib; "
        f"pathlib.Path({str(folder / 'Polyglotic.exe')!r}).write_bytes(b'tampered'); "
        f"pathlib.Path({str(mutated)!r})"
        f".write_text(json.dumps({receipt!r}), encoding='utf-8')"
    )
    assert history_evidence.run_probe(
        [sys.executable, "-c", mutate_script], expected, mutated, tree_root=folder
    ).problems == ("history_artifact_changed",)

    timed = tmp_path / "timeout.json"
    assert history_evidence.run_probe(
        [sys.executable, "-c", "import time; time.sleep(5)"],
        expected,
        timed,
        timeout_seconds=0.1,
    ).problems == ("history_timeout",)

    unavailable = tmp_path / "unavailable.json"
    assert history_evidence.run_probe(
        [str(tmp_path / "does-not-exist-driver")], expected, unavailable
    ).problems == ("history_driver_unavailable",)


def test_history_evidence_reads_no_qt() -> None:
    check = (
        "import sys; import tools.package.history_evidence;"
        " assert not any(n.startswith('PySide6') for n in sys.modules), 'Qt'"
    )
    done = subprocess.run(
        [sys.executable, "-B", "-c", check],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(build.__file__).parents[2],
    )
    assert done.returncode == 0, done.stderr
