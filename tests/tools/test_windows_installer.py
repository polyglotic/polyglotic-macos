"""Exercise the pack script and the installer with substitutes at the OS edges."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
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
    if not env.get("DOTNET_ROOT"):
        dotnet = shutil.which("dotnet")
        if dotnet:
            env["DOTNET_ROOT"] = str(Path(dotnet).resolve().parent)
    if extra:
        env.update(extra)
    return env


def _standard_parent(root: Path) -> Path:
    if sys.platform == "darwin":
        return root / "Library" / "Application Support"
    return root


def _run_env(work: Path, choice: str | Path) -> dict[str, str]:
    # Exercise equivalent path spellings even on volumes without short names.
    data = os.path.join(work.parent, ".")
    extra = {
        "CHOICE": str(choice),
        "XDG_DATA_HOME": data,
        "LOCALAPPDATA": data,
    }
    if sys.platform == "darwin":
        _standard_parent(work.parent).mkdir(parents=True, exist_ok=True)
        extra["CFFIXED_USER_HOME"] = data
        extra["HOME"] = data
    return _dotnet_env(extra)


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


def test_installer_embeds_the_staged_brand_when_present(tmp_path: Path) -> None:
    if not _dotnet_10_available():
        pytest.skip("requires .NET SDK 10")
    # Evaluate the packer's staged files without restoring or compiling the wrapper.
    for source in (PACKAGE / "windows_installer").iterdir():
        if source.suffix in {".cs", ".csproj", ".txt"}:
            shutil.copyfile(source, tmp_path / source.name)
    (tmp_path / "Setup.exe").touch()
    expected = [("Messages.txt", "Messages.txt"), ("Setup.exe", "Setup.exe")]
    for branded in (False, True):
        if branded:
            (tmp_path / "Setup.ico").touch()
            expected.append(("Setup.ico", "Setup.ico"))
        result = subprocess.run(
            [
                "dotnet",
                "msbuild",
                "Installer.csproj",
                "-getItem:EmbeddedResource",
                "-getProperty:ApplicationIcon",
            ],
            cwd=tmp_path,
            env=_dotnet_env({"DOTNET_NOLOGO": "1"}),
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        project = json.loads(result.stdout)
        resources = project["Items"]["EmbeddedResource"]
        assert sorted((r["Identity"], r["LogicalName"]) for r in resources) == expected
        assert project["Properties"]["ApplicationIcon"] == (
            "Setup.ico" if branded else ""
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


def test_run_env_redirects_macos_app_support_and_preserves_dotnet_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner_home = tmp_path / "runner-home"
    fake_dotnet = runner_home / ".dotnet" / "dotnet"
    work_root = tmp_path / "darwin-work"
    work_root.mkdir()
    captured: list[dict[str, str]] = []
    app_support_ready: list[bool] = []

    def fake_which(name: str) -> str | None:
        return str(fake_dotnet) if name == "dotnet" else None

    def fake_run(
        cmd: list[Path | str],
        *,
        env: dict[str, str],
        cwd: Path,
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        captured.append(dict(env))
        app_support_ready.append(
            (cwd.parent / "Library" / "Application Support").is_dir()
        )
        (cwd / "standard").write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 37, stdout="", stderr="")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(runner_home))
    monkeypatch.delenv("CFFIXED_USER_HOME", raising=False)
    monkeypatch.delenv("DOTNET_ROOT", raising=False)
    monkeypatch.setattr(shutil, "which", fake_which)
    monkeypatch.setattr(subprocess, "run", fake_run)

    assert _run((tmp_path / "Installer", "hash"), work_root / "custom", "default") == 37
    assert app_support_ready == [True]
    assert captured[0]["DOTNET_ROOT"] == str(fake_dotnet.resolve().parent)
    assert captured[0]["CFFIXED_USER_HOME"] == os.path.join(work_root, ".")
    assert captured[0]["HOME"] == os.path.join(work_root, ".")
    assert captured[0]["CFFIXED_USER_HOME"] == captured[0]["HOME"]
    assert Path(captured[0]["CFFIXED_USER_HOME"]).samefile(work_root)
    assert Path(captured[0]["HOME"]).samefile(work_root)
    assert captured[0]["XDG_DATA_HOME"] == captured[0]["HOME"]
    assert captured[0]["LOCALAPPDATA"] == captured[0]["HOME"]
    assert _standard_parent(work_root) == work_root / "Library" / "Application Support"
    assert os.environ["HOME"] == str(runner_home)
    assert "CFFIXED_USER_HOME" not in os.environ

    monkeypatch.setenv("DOTNET_ROOT", "/custom/dotnet")
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert _run((tmp_path / "Installer", "hash"), work_root / "preset", "default") == 37
    assert captured[1]["DOTNET_ROOT"] == "/custom/dotnet"
    assert captured[1]["CFFIXED_USER_HOME"] == os.path.join(work_root, ".")
    assert captured[1]["HOME"] == os.path.join(work_root, ".")

    linux_root = tmp_path / "linux-work"
    linux_root.mkdir()
    monkeypatch.setattr(sys, "platform", "linux")
    assert (
        _run((tmp_path / "Installer", "hash"), linux_root / "custom", "default") == 37
    )
    assert captured[2]["HOME"] == str(runner_home)
    assert captured[2].get("CFFIXED_USER_HOME") == os.environ.get("CFFIXED_USER_HOME")
    assert "CFFIXED_USER_HOME" not in captured[2]
    assert not (linux_root / "Library").exists()
    assert _standard_parent(linux_root) == linux_root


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
    result = subprocess.run(
        [installer[0], *args],
        env=_run_env(work, choice),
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


# Compiled only into the disposable test wrapper. Drive its own focused control
# through WinForms keyboard handling without sending input to the desktop.
CARD_DRIVER = """
using System.Globalization;
using System.Runtime.CompilerServices;

static class CardDriver
{
    [ModuleInitializer]
    internal static void Watch()
    {
        CultureInfo.CurrentUICulture = CultureInfo.GetCultureInfo("de-DE");
        Application.Idle += OnIdle;
    }

    static IEnumerable<Control> Descendants(Control parent) =>
        parent.Controls.Cast<Control>().SelectMany(c => Descendants(c).Prepend(c));

    static void OnIdle(object? sender, EventArgs args)
    {
        if (Application.OpenForms.Count != 1 || Application.OpenForms[0] is not Form card
            || !card.Visible) return;
        Application.Idle -= OnIdle;
        var visible = Descendants(card).Where(c => c.Visible && c.Width > 0 && c.Height > 0);
        var standard = Environment.GetEnvironmentVariable("EXPECTED_FOLDER")!;
        if (card.Text != "Folder Test" ||
            !visible.Any(c => c.Text.Equals(standard, StringComparison.OrdinalIgnoreCase)))
            Environment.Exit(41);
        if (card.AcceptButton is not Button install || !install.Enabled ||
            !visible.Contains(install) || card.ActiveControl != install ||
            install.Text != "Hier installieren" ||
            install.AccessibilityObject.Name != "Hier installieren" ||
            !visible.OfType<Button>().Any(b => b.Text == "Anderen Ordner auswählen"))
        {
            Environment.Exit(42);
            return;
        }
        File.WriteAllText("checked", "");
        var action = Environment.GetEnvironmentVariable("CARD_ACTION");
        if (action == "close")
        {
            card.Close();
            return;
        }
        var key = action == "enter" ? Keys.Enter : Keys.Escape;
        var message = Message.Create(install.Handle, 0x0100, (nint)key, 0); // WM_KEYDOWN
        install.PreProcessMessage(ref message);
    }
}
"""


@pytest.mark.skipif(
    not WINDOWS or os.environ.get("POLYGLOTIC_PRIVATE_INSTALLER_TEST") != "1",
    reason="opt-in private Windows desktop only",
)
def test_installer_card_offers_the_standard_folder_and_cancels(
    engine: Path, tmp_path: Path
) -> None:
    from tools.private_desktop import PrivateDesktop

    project = shutil.copytree(PACKAGE / "windows_installer", tmp_path / "wrapper")
    shutil.copyfile(engine, project / "Setup.exe")
    (project / "CardDriver.cs").write_text(CARD_DRIVER, encoding="utf-8")
    native = _publish(project), hashlib.sha256(engine.read_bytes()).hexdigest()
    standard = tmp_path / INSTALLER_ID
    with PrivateDesktop() as desktop:
        for action in ("escape", "close", "enter"):
            work = tmp_path / action
            work.mkdir()
            env = _run_env(work, action)
            env.update(EXPECTED_FOLDER=str(standard), CARD_ACTION=action)
            child = desktop.start([str(native[0])], cwd=work, env=env)
            code = child.wait(timeout=30)
            assert code is not None, action
            assert (work / "checked").exists(), (action, code)
            if action == "enter":
                assert code == 37
                assert _started(native, work) == []
                assert list(standard.iterdir()) == []
            else:
                assert code == 0, action
                assert not (work / "started").exists()
                assert not standard.exists()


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
    expected_parent = _standard_parent(tmp_path)
    assert standard.parent.samefile(expected_parent)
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
