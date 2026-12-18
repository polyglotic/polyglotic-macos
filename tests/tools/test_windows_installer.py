"""Exercise the pack script and the installer with substitutes at the OS edges."""

import hashlib
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from tools.package import stamp

PACKAGE = Path(stamp.__file__).parent
INSTALLER_ID = f"FolderTest{uuid.uuid4().hex}"
WINDOWS = os.name == "nt"
BASH = r"C:\Program Files\Git\bin\bash.exe" if WINDOWS else "bash"
FAKE_DOTNET = r"""#!/bin/bash
set -eu
printf '%s\0' "$@" >> "$CALLS"
printf '\n' >> "$CALLS"
case "$1" in
  vpk)
    shift 2
    while [ "$#" -gt 0 ]; do
      case "$1" in
        --packId) id=$2 ;;
        --channel) channel=$2 ;;
        --outputDir) out=$2 ;;
      esac
      shift
    done
    printf package > "$out/$id-0.2.0-$channel-full.nupkg"
    printf feed > "$out/releases.$channel.json"
    case "$channel" in
      win-*) printf 'MZ\0engine\377' > "$out/$id-$channel-Setup.exe" ;;
      linux-*) touch "$out/$id-$channel.AppImage" ;;
    esac ;;
  publish)
    mkdir publish
    { printf wrapper; cat Setup.exe; } > publish/Installer.exe ;;
  *) exit 1 ;;
esac
"""


def _pack(tmp_path: Path, channel: str) -> tuple[list[list[str]], Path]:
    if not shutil.which(BASH):
        pytest.skip("pack.sh needs Bash")
    app = tmp_path / "app"
    identity = app / "_internal/polyglotic_desktop/release.json"
    identity.parent.mkdir(parents=True)
    identity.write_text(
        stamp.stamp("0.2.0", channel, flavour="rehearsal"), encoding="utf-8"
    )
    out = tmp_path / "pack output"
    out.mkdir()
    calls = tmp_path / "calls"
    fake = tmp_path / "dotnet"
    fake.write_text(FAKE_DOTNET, encoding="utf-8", newline="\n")
    fake.chmod(0o755)
    uv = Path(shutil.which("uv") or os.environ["UV"])
    env = dict(
        os.environ,
        PATH=os.pathsep.join([str(tmp_path), str(uv.parent), os.environ["PATH"]]),
        CALLS=calls.as_posix(),
        POLYGLOTIC_BUILD_FLAVOUR="rehearsal",
    )
    subprocess.run(
        [
            BASH,
            "tools/package/pack.sh",
            "0.2.0",
            channel,
            app.as_posix(),
            out.as_posix(),
        ],
        env=env,
        cwd=PACKAGE.parents[1],
        check=True,
    )
    return [line.split("\0") for line in calls.read_text().splitlines()], out


def test_folder_dialog_has_all_four_messages_in_each_interface_language() -> None:
    from polyglotic_desktop.ui.interface_language import OFFERED

    messages = PACKAGE / "windows_installer" / "Messages.txt"
    languages = set()
    for row in messages.read_text(encoding="utf-8").splitlines():
        language, *labels = row.split("|")
        assert language not in languages
        assert len(labels) == 4 and all(label.strip() for label in labels), language
        languages.add(language)
    # The picker falls back to the neutral culture for Portuguese and Simplified Chinese.
    cultures = {"pt_BR": "pt", "zh_CN": "zh", "zh_TW": "zh-TW"}
    assert languages == {cultures.get(code, code) for code in OFFERED}


def test_windows_pack_emits_one_setup_with_the_stamped_identity(tmp_path: Path) -> None:
    channel = "win-x64-alpha"
    (pack, publish), out = _pack(tmp_path, channel)
    name = "PolygloticRehearsal990"
    title = "Polyglotic Rehearsal 990"
    assert pack[pack.index("--packId") + 1] == name
    assert pack[pack.index("--packTitle") + 1] == title
    assert publish[0] == "publish"
    assert f"-p:InstallerId={name}" in publish
    assert f"-p:InstallerTitle={title}" in publish
    assert {p.name: p.read_bytes() for p in out.iterdir()} == {
        f"{name}-{channel}-Setup.exe": b"wrapperMZ\0engine\xff",
        f"{name}-0.2.0-{channel}-full.nupkg": b"package",
        f"releases.{channel}.json": b"feed",
    }


@pytest.mark.parametrize("channel", ["linux-x64-alpha", "macos-arm64-alpha"])
def test_other_platforms_bypass_the_windows_picker(
    tmp_path: Path, channel: str
) -> None:
    (pack,), out = _pack(tmp_path, channel)
    assert pack[:2] == ["vpk", "pack"]
    assert not list(out.glob("*.exe"))
    if channel.startswith("linux"):
        assert (out / "PolygloticRehearsal990.AppImage").is_file()
    else:
        assert "--noInst" in pack


RECORDER = """
using System;
using System.IO;
using System.Security.Cryptography;
using System.Text.Json;

var path = Environment.ProcessPath!;
File.AppendAllText("started", JsonSerializer.Serialize(new {
    args, path, hash = Convert.ToHexStringLower(SHA256.HashData(File.ReadAllBytes(path)))
}));
return 37;
"""
DIALOG = """
static class Dialog
{
    public static string? Choose(string standard)
    {
        File.WriteAllText("standard", standard);
        return Environment.GetEnvironmentVariable("CHOICE") switch
        {
            "default" => standard,
            "cancel" => null,
            var path => path
        };
    }

    public static void Invalid() => File.WriteAllText("invalid", "");
    public static void Failed() => throw new Exception("Setup could not start");
}
"""


def _publish(project: Path) -> Path:
    out = project / "published"
    subprocess.run(
        [
            "dotnet",
            "publish",
            "-c",
            "Release",
            "--output",
            str(out),
            "--self-contained",
            "false",
            "-p:PublishSingleFile=true",
            "-p:EnableCompressionInSingleFile=false",
            f"-p:InstallerId={INSTALLER_ID}",
            "-p:InstallerTitle=Folder Test",
        ],
        cwd=project,
        check=True,
        timeout=180,
    )
    return out / ("Installer.exe" if WINDOWS else "Installer")


def _dotnet_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    if extra:
        env.update(extra)
    if not env.get("DOTNET_ROOT"):
        dotnet = shutil.which("dotnet")
        if dotnet:
            env["DOTNET_ROOT"] = str(Path(dotnet).resolve().parent)
    return env


def _dotnet_10_available() -> bool:
    if not shutil.which("dotnet"):
        return False
    sdks = subprocess.run(
        ["dotnet", "--list-sdks"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    if not any(line.startswith("10.") for line in sdks.stdout.splitlines()):
        return False
    runtimes = subprocess.run(
        ["dotnet", "--list-runtimes"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return any(
        line.startswith("Microsoft.NETCore.App 10.")
        for line in runtimes.stdout.splitlines()
    )


def _missing_dotnet_runtime(result: subprocess.CompletedProcess[str]) -> bool:
    output = result.stdout + "\n" + result.stderr
    return result.returncode != 37 and (
        ".NET location: Not found" in output or "You must install .NET" in output
    )


def test_dotnet_env_sets_dotnet_root_from_path_and_preserves_existing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_dotnet = Path("fake-dotnet-root") / "dotnet"
    monkeypatch.delenv("DOTNET_ROOT", raising=False)
    monkeypatch.setattr(
        shutil, "which", lambda name: str(fake_dotnet) if name == "dotnet" else None
    )
    derived = _dotnet_env({"CHOICE": "default"})
    assert derived["DOTNET_ROOT"] == str(fake_dotnet.resolve().parent)
    assert derived["CHOICE"] == "default"

    monkeypatch.setenv("DOTNET_ROOT", "/custom/dotnet")
    assert _dotnet_env()["DOTNET_ROOT"] == "/custom/dotnet"

    monkeypatch.delenv("DOTNET_ROOT", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert "DOTNET_ROOT" not in _dotnet_env()


def test_dotnet_10_available_fails_loudly_when_list_sdks_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: "/fake/dotnet")

    def fail_sdks(
        cmd: list[str], *, check: bool = False, **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        if check:
            raise subprocess.CalledProcessError(1, cmd)
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="broken")

    monkeypatch.setattr(subprocess, "run", fail_sdks)
    with pytest.raises(subprocess.CalledProcessError):
        _dotnet_10_available()


def test_missing_dotnet_runtime_probe_detects_unconfigured_apphost() -> None:
    missing = subprocess.CompletedProcess(
        ["Installer"],
        150,
        stdout="",
        stderr="You must install .NET to run this application.\n.NET location: Not found\n",
    )
    assert _missing_dotnet_runtime(missing)
    ok = subprocess.CompletedProcess(["Installer"], 37, stdout="", stderr="")
    assert not _missing_dotnet_runtime(ok)


@pytest.fixture(scope="module")
def engine(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not _dotnet_10_available():
        pytest.skip("requires .NET SDK and runtime 10")
    recorder = tmp_path_factory.mktemp("recorder")
    (recorder / "Installer.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
        "<TargetFramework>net10.0</TargetFramework><OutputType>Exe</OutputType>"
        "</PropertyGroup></Project>",
        encoding="utf-8",
    )
    (recorder / "Program.cs").write_text(RECORDER, encoding="utf-8")
    built = _publish(recorder)
    if not WINDOWS:
        probe = tmp_path_factory.mktemp("probe")
        checked = subprocess.run(
            [built],
            env=_dotnet_env(),
            cwd=probe,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if _missing_dotnet_runtime(checked):
            pytest.skip("requires .NET 10 runtime")
    return built


@pytest.fixture(scope="module")
def installer(
    tmp_path_factory: pytest.TempPathFactory, engine: Path
) -> tuple[Path, str]:
    project = shutil.copytree(
        PACKAGE / "windows_installer",
        tmp_path_factory.mktemp("interactive") / "wrapper",
    )
    shutil.copyfile(engine, project / "Setup.exe")
    (project / "Dialog.cs").write_text(DIALOG, encoding="utf-8")
    if not WINDOWS:
        csproj = project / "Installer.csproj"
        csproj.write_text(
            csproj.read_text()
            .replace("net10.0-windows", "net10.0")
            .replace("<UseWindowsForms>true", "<UseWindowsForms>false"),
            encoding="utf-8",
        )
    return _publish(project), hashlib.sha256(engine.read_bytes()).hexdigest()


def _run(
    installer: tuple[Path, str], work: Path, choice: str | Path, *args: str
) -> int:
    work.mkdir()
    # Exercise equivalent path spellings even on volumes without short names.
    data = os.path.join(work.parent, ".")
    result = subprocess.run(
        [installer[0], *args],
        env=_dotnet_env(
            {"CHOICE": str(choice), "XDG_DATA_HOME": data, "LOCALAPPDATA": data}
        ),
        cwd=work,
        timeout=30,
        check=False,
    )
    assert (work / "standard").exists() == (not args)
    return result.returncode


def _started(installer: tuple[Path, str], work: Path) -> list[str]:
    record = json.loads((work / "started").read_text())
    assert record["hash"] == installer[1]
    assert not Path(record["path"]).exists()
    return record["args"]


@pytest.mark.skipif(not WINDOWS, reason="requires the Windows desktop runtime")
def test_logging_alone_bypasses_the_native_dialog(engine: Path, tmp_path: Path) -> None:
    project = shutil.copytree(PACKAGE / "windows_installer", tmp_path / "wrapper")
    shutil.copyfile(engine, project / "Setup.exe")
    native = _publish(project), hashlib.sha256(engine.read_bytes()).hexdigest()
    work = tmp_path / "cli"
    args = ["--log", str(tmp_path / "setup log")]
    assert _run(native, work, "cancel", *args) == 37
    assert _started(native, work) == args


def test_chosen_folder_reaches_setup_as_one_argument(
    installer: tuple[Path, str], tmp_path: Path
) -> None:
    chosen = tmp_path / "Polyglotic Test 日本語"
    custom = tmp_path / "custom"
    assert _run(installer, custom, chosen) == 37
    assert _started(installer, custom) == ["--installto", str(chosen)]
    assert list(chosen.iterdir()) == []

    default = tmp_path / "default"
    standard = Path((custom / "standard").read_text(encoding="utf-8"))
    assert standard.name == INSTALLER_ID
    assert standard.parent.samefile(tmp_path)
    assert not standard.exists()
    try:
        assert _run(installer, default, "default") == 37
        assert _started(installer, default) == []
    finally:
        if standard.is_dir():
            standard.rmdir()

    args = [
        "--silent",
        "--installto",
        str(chosen),
        "--log",
        str(tmp_path / "setup log"),
    ]
    silent = tmp_path / "silent"
    assert _run(installer, silent, "cancel", *args) == 37
    assert _started(installer, silent) == args


def test_cancel_and_invalid_folder_never_start_setup(
    installer: tuple[Path, str], tmp_path: Path
) -> None:
    cancel = tmp_path / "cancel"
    assert _run(installer, cancel, "cancel") == 0
    assert not (cancel / "started").exists()

    occupied = tmp_path / "occupied"
    occupied.mkdir()
    keep = occupied / "keep"
    keep.write_text("important")
    manifest = occupied / "current/sq.version"
    manifest.parent.mkdir()
    locked = tmp_path / "locked"
    locked.mkdir()
    if WINDOWS:
        subprocess.run(["icacls", str(locked), "/deny", "*S-1-1-0:(WD)"], check=True)
    else:
        locked.chmod(0o555)
    blocked = locked if not os.access(locked, os.W_OK) or WINDOWS else keep / "child"
    cases: list[tuple[str, str | Path, str]] = [
        ("empty", "", ""),
        ("root", Path(tmp_path.anchor), ""),
        ("blocked", blocked, ""),
        ("unrelated", occupied, ""),
        ("malformed", occupied, INSTALLER_ID),
        (
            "other",
            occupied,
            f"<package><metadata><id>{INSTALLER_ID}Other</id></metadata></package>",
        ),
    ]
    for name, target, xml in cases:
        if xml:
            manifest.write_text(xml)
        work = tmp_path / name
        assert _run(installer, work, target) == 2
        assert (work / "invalid").exists()
        assert not (work / "started").exists()
    if WINDOWS and shutil.which("subst"):
        empty_drive = tmp_path / "empty_drive"
        empty_drive.mkdir()
        letter = next(
            (d for d in "ZYXWVUTSRQPONM" if not Path(f"{d}:\\").exists()),
            None,
        )
        if letter is not None:
            subprocess.run(["subst", f"{letter}:", str(empty_drive)], check=True)
            try:
                root_work = tmp_path / "empty_root"
                assert _run(installer, root_work, f"{letter}:\\") == 2
                assert (root_work / "invalid").exists()
                assert not (root_work / "started").exists()
            finally:
                subprocess.run(["subst", f"{letter}:", "/D"], check=False)
    assert keep.read_text() == "important"

    manifest.write_text(
        f'<package xmlns="urn:nuspec"><metadata><id>{INSTALLER_ID}</id></metadata></package>'
    )
    reinstall = tmp_path / "reinstall"
    assert _run(installer, reinstall, occupied) == 37
    assert _started(installer, reinstall) == ["--installto", str(occupied)]
