"""Offline checks for the Linux runner's APT setup."""

import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="Linux runtime and package setup"
)
SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "linux_qt_libs.sh"


@pytest.fixture(scope="module")
def commands_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Only share immutable executables. The runner must find these via PATH."""
    bin_dir = tmp_path_factory.mktemp("qt-commands")
    (bin_dir / "ctypes.py").write_text(
        """import os

def CDLL(name):
    if name == os.getenv("MISSING_LIB"):
        raise OSError(name)
""",
        encoding="utf-8",
    )
    commands = {
        "find": """
[[ $1 == /usr/share/fonts ]]
echo "$TEST_FONTS"
""",
        "apt-get": """
printf "trace|${!#}|%s\\n" "$@" >&3
all_sources=
for option in "$@"; do
  case "$option" in
    Dir::Etc::SourceList=*) all_sources+=$(cat "${option#*=}")$'\\n' ;;
    Dir::Etc::SourceParts=*) all_sources+=$(cat "${option#*=}"/* 2>/dev/null || true)$'\\n' ;;
  esac
done
while IFS= read -r line; do printf 'trace|sources|%s\\n' "$line" >&3; done <<<"$all_sources"
phase=${!#}
source_summary=${all_sources//$'\\n'/ }
printf 'trace|phases|enter|%s|%s\\n' "$phase" "$source_summary" >&3
if [[ ${APT_TEST_SLOW:-} == both || ( ${APT_TEST_SLOW:-} == first && $all_sources == *mirror.example.org* ) ]]; then
  sleep 5
elif [[ ${APT_TEST_SLOW:-} == system-download && $phase != update && $all_sources != *http://archive.ubuntu.com* ]]; then
  sleep 5
elif [[ ${APT_TEST_TIMEOUT_DOWNLOAD:-} == 1 && $phase != update && $all_sources != *http://archive.ubuntu.com* ]]; then
  exit 124
fi
printf 'trace|phases|complete|%s|%s\\n' "$phase" "$source_summary" >&3
if [[ ${!#} != update ]]; then
  touch mock.deb
  exit
fi
printf '%s' "$all_sources"
if [[ $all_sources == *packages.example.org* || $all_sources == *ppa.launchpadcontent.net* ]]; then
  exit 100
fi
[[ ${APT_TEST_FAIL_SECURITY:-} != 1 || $all_sources != *security.ubuntu.com* ]] || exit 100
[[ ${APT_TEST_FAIL_OFFICIAL:-} != 1 ]] || exit 100
""",
        "apt-cache": """
if [[ " $* " == *" show "* ]]; then key=show; else key=cache; fi
printf "trace|$key|%s\\n" "$@" >&3
if [[ ${APT_TEST_FAIL_CACHE:-} == 1 ]]; then
  echo 'E: The package cache file is corrupted' >&2
  echo fonts-dejavu-core
  exit 100
fi
if [[ ${!#} == libglib2.0-0t64 && " $* " == *" show "* ]]; then
  [[ ${APT_TEST_LEGACY:-} != 1 ]] || exit 100
  echo "Package: libglib2.0-0t64"
elif [[ " $* " == *" depends "* ]]; then
  echo fonts-wqy-microhei
fi
""",
        "dpkg-query": "exit 1\n",
        "dpkg-deb": 'echo "trace|unpack|$*" >&3',
    }
    # Keep real apt-config coverage on Ubuntu, but run the mirror and
    # preflight tests on other Linux distributions too.
    if shutil.which("apt-config") is None:
        commands["apt-config"] = """
echo "source_list='$APT_TEST_DIR/sources.list'"
echo "source_parts='$APT_TEST_DIR/sources.list.d'"
"""
    for name, body in commands.items():
        command = bin_dir / name
        command.write_text(
            "#!/usr/bin/env bash\nset -euo pipefail\n" + body, encoding="utf-8"
        )
        command.chmod(0o755)
    # Host-complete probes must never invoke apt-config, even on Ubuntu.
    bypass = bin_dir / "bypass"
    bypass.mkdir()
    config = bypass / "apt-config"
    config.write_text("#!/bin/bash\nexit 99\n", encoding="utf-8")
    config.chmod(0o755)
    return bin_dir


@pytest.fixture
def apt(
    commands_dir: Path, disposable_store_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Private sources and unpack targets for the real shell script."""
    tmp_path = disposable_store_dir
    parts = tmp_path / "sources.list.d"
    parts.mkdir()
    if not (commands_dir / "apt-config").exists():
        config = tmp_path / "apt.conf"
        config.write_text(
            f'Dir::Etc::SourceList "{tmp_path / "sources.list"}";\n'
            f'Dir::Etc::SourceParts "{parts}";\n',
            encoding="utf-8",
        )
        monkeypatch.setenv("APT_CONFIG", str(config))
    monkeypatch.setenv("PYTHONPATH", str(commands_dir))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.setenv("TEST_FONTS", "")
    for name in tuple(os.environ):
        if name.startswith("APT_TEST_") or name == "MISSING_LIB":
            monkeypatch.delenv(name)
    monkeypatch.setenv("APT_TEST_DIR", str(tmp_path))
    monkeypatch.setenv("PATH", f"{commands_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("POLYGLOTIC_APT_MIRROR", raising=False)
    monkeypatch.delenv("POLYGLOTIC_APT_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("POLYGLOTIC_APT_WALL_SECONDS", raising=False)
    return tmp_path


@dataclass
class Run:
    returncode: int
    stdout: str
    stderr: str
    trace: dict[str, list[str]]


def _run(apt: Path, *, check: bool = True, timeout: int = 10) -> Run:
    # Save the stderr pipe on fd 3 before the script redirects apt-cache's
    # streams. Keep stub observations separate from the script's diagnostics.
    result = subprocess.run(
        [
            "bash",
            "-c",
            'exec 3>&2; exec bash "$@"',
            "bash",
            str(SCRIPT),
            str(apt / "qt-libs"),
        ],
        check=check,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    trace: dict[str, list[str]] = {}
    diagnostics = []
    for line in result.stderr.splitlines(keepends=True):
        if line.startswith("trace|"):
            _, key, value = line.rstrip("\n").split("|", 2)
            trace.setdefault(key, []).append(value)
        else:
            diagnostics.append(line)
    return Run(result.returncode, result.stdout, "".join(diagnostics), trace)


FONTS = ("DejaVuSans.ttf", "NotoSans-Regular.ttf", "wqy-microhei.ttc")


@pytest.mark.parametrize(
    "fonts",
    [FONTS, ("DejaVuSans.ttf", "NotoSans[wdth,wght].ttf", "NotoSansCJK-Regular.ttc")],
)
def test_complete_host_bypasses_apt(
    apt: Path,
    commands_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    fonts: tuple[str, ...],
) -> None:
    monkeypatch.setenv("TEST_FONTS", "\n".join(fonts))
    monkeypatch.setenv("PATH", str(commands_dir / "bypass"), prepend=os.pathsep)
    target = apt / "qt-libs"
    run = _run(apt)
    assert run.stdout.splitlines() == [
        f"FONTCONFIG_FILE={target}/fonts.conf",
        "QT_QPA_PLATFORM=offscreen",
    ]
    xml = (target / "fonts.conf").read_text(encoding="utf-8")
    assert "<dir>/usr/share/fonts</dir>" in xml
    assert str(target / "root") not in xml
    assert not (target / "apt").exists()
    assert "update" not in run.trace


@pytest.mark.parametrize(
    "missing",
    [
        "libGL.so.1",
        "libEGL.so.1",
        "libX11.so.6",
        "libxcb.so.1",
        "libfontconfig.so.1",
        "libfreetype.so.6",
        "libdbus-1.so.3",
        "libxkbcommon.so.0",
        "libglib-2.0.so.0",
        "libgthread-2.0.so.0",
        *FONTS,
    ],
)
def test_one_missing_dependency_uses_private_ubuntu_packages(
    apt: Path, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    monkeypatch.setenv("MISSING_LIB", missing)
    monkeypatch.setenv("TEST_FONTS", "\n".join(f for f in FONTS if f != missing))
    monkeypatch.setenv("LD_LIBRARY_PATH", "/existing")
    target = apt / "qt-libs"
    run = _run(apt)
    assert "update" in run.trace
    packages = run.trace["cache"]
    assert {
        "libglib2.0-0t64",
        "fonts-wqy-microhei",
        "fonts-noto-core",
        "fonts-dejavu-core",
    } <= set(packages)
    assert "libglib2.0-0" not in packages
    assert run.trace["unpack"] == [f"-x {target}/apt/mock.deb {target}/root"]
    env = dict(line.split("=", 1) for line in run.stdout.splitlines())
    assert env["QT_QPA_PLATFORM"] == "offscreen"
    assert env["LD_LIBRARY_PATH"].startswith(f"{target}/root/usr/lib/")
    assert env["LD_LIBRARY_PATH"].endswith(":/existing")
    assert f"<dir>{target}/root/usr/share/fonts</dir>" in Path(
        env["FONTCONFIG_FILE"]
    ).read_text(encoding="utf-8")


def test_older_ubuntu_uses_the_pre_time64_glib_package(
    apt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APT_TEST_LEGACY", "1")
    run = _run(apt)
    packages = run.trace["cache"]
    assert "libglib2.0-0" in packages
    assert "libglib2.0-0t64" not in packages


MIRROR = "https://mirror.example.org/pub/ubuntu"
APT_COMMANDS = ("update", "cache", "fonts-wqy-microhei")


def _assert_apt_options(run: Run) -> None:
    update_args = run.trace["update"]
    source_opts = {arg for arg in update_args if arg.startswith("Dir::Etc::Source")}
    assert len(source_opts) == 2
    expected = source_opts | {
        "Acquire::http::Timeout=20",
        "Acquire::https::Timeout=20",
        "Acquire::Retries=3",
    }
    for command in APT_COMMANDS:
        contents = run.trace[command]
        assert expected.issubset(contents)


def test_mirror_preserves_source_metadata_and_reaches_all_apt_commands(
    apt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy = "deb [arch=amd64] http://archive.ubuntu.com/ubuntu/ noble main\n"
    deb822 = (
        "Types: deb\n"
        "URIs: https://security.ubuntu.com/ubuntu/ http://gb.archive.ubuntu.com/ubuntu\n"
        "Suites: noble-security noble-updates\n"
        "Components: main universe\n"
        "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n"
    )
    third_party = "deb https://packages.example.org/ubuntu noble main\n"
    (apt / "sources.list").write_text(legacy, encoding="utf-8")
    (apt / "sources.list.d" / "ubuntu.sources").write_text(deb822, encoding="utf-8")
    (apt / "sources.list.d" / "vendor.list").write_text(third_party, encoding="utf-8")
    monkeypatch.setenv("POLYGLOTIC_APT_MIRROR", MIRROR + "/")

    run = _run(apt)

    assert legacy.replace("http://archive.ubuntu.com/ubuntu/", MIRROR) in run.stderr
    assert (
        deb822.replace(
            "https://security.ubuntu.com/ubuntu/ http://gb.archive.ubuntu.com/ubuntu",
            f"{MIRROR} {MIRROR}",
        )
        in run.stderr
    )
    assert third_party not in run.stderr
    assert (apt / "sources.list").read_text(encoding="utf-8") == legacy
    assert (apt / "sources.list.d" / "ubuntu.sources").read_text(
        encoding="utf-8"
    ) == deb822
    assert "QT_QPA_PLATFORM=offscreen" in run.stdout
    _assert_apt_options(run)


@pytest.mark.parametrize("mirror", [None, MIRROR])
def test_a_third_party_source_cannot_fail_the_update(
    apt: Path, monkeypatch: pytest.MonkeyPatch, mirror: str | None
) -> None:
    legacy = "deb [arch=amd64] http://archive.ubuntu.com/ubuntu/ noble main\n"
    deb822 = (
        "Types: deb\n"
        "URIs: https://security.ubuntu.com/ubuntu/\n"
        " https://packages.example.org/ubuntu\n"
        "Suites: noble-security noble-updates\n"
        "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n"
    )
    third_party_first = (
        "Types: deb\n"
        "URIs: https://ppa.launchpadcontent.net/vendor/stable/ubuntu\n"
        " http://gb.archive.ubuntu.com/ubuntu\n"
        "Suites: noble\n"
        "Components: main universe\n"
        "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n"
    )
    mixed_legacy = (
        legacy
        + "deb [signed-by=/tmp/vendor.gpg] https://packages.example.org/ubuntu noble main\n"
    )
    (apt / "sources.list").write_text(mixed_legacy, encoding="utf-8")
    (apt / "sources.list.d" / "ubuntu.sources").write_text(deb822, encoding="utf-8")
    (apt / "sources.list.d" / "mixed.sources").write_text(
        third_party_first, encoding="utf-8"
    )
    if mirror:
        monkeypatch.setenv("POLYGLOTIC_APT_MIRROR", mirror + "/")

    run = _run(apt)

    expected_uri = mirror or "http://archive.ubuntu.com/ubuntu/"
    assert f"deb [arch=amd64] {expected_uri} noble main" in run.stderr
    assert "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg" in run.stderr
    assert "Components: main universe" in run.stderr
    assert "packages.example.org" not in run.stderr
    assert "ppa.launchpadcontent.net" not in run.stderr
    assert (apt / "sources.list").read_text(encoding="utf-8") == mixed_legacy
    assert (apt / "sources.list.d" / "ubuntu.sources").read_text(
        encoding="utf-8"
    ) == deb822
    assert "QT_QPA_PLATFORM=offscreen" in run.stdout
    _assert_apt_options(run)
    for command in APT_COMMANDS:
        assert not any(
            host in "\n".join(run.trace[command])
            for host in ("packages.example.org", "ppa.launchpadcontent.net")
        )


AZURE_AND_SECURITY = (
    "Types: deb\n"
    "URIs: http://azure.archive.ubuntu.com/ubuntu/\n"
    "Suites: noble noble-updates noble-backports\n"
    "Components: main universe restricted multiverse\n"
    "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n"
    "\n"
    "Types: deb\n"
    "URIs: http://azure.archive.ubuntu.com/ubuntu/\n"
    "Suites: noble-security\n"
    "Components: main universe restricted multiverse\n"
    "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n"
)


@pytest.mark.parametrize("mirror", [None, MIRROR])
def test_azure_archive_stanza_is_kept_and_rewritten_to_the_mirror(
    apt: Path, monkeypatch: pytest.MonkeyPatch, mirror: str | None
) -> None:
    (apt / "sources.list.d" / "ubuntu.sources").write_text(
        AZURE_AND_SECURITY, encoding="utf-8"
    )
    if mirror:
        monkeypatch.setenv("POLYGLOTIC_APT_MIRROR", mirror + "/")

    run = _run(apt)

    updated = "\n".join(run.trace["sources"])
    uri = mirror or "http://azure.archive.ubuntu.com/ubuntu/"
    assert f"URIs: {uri}\nSuites: noble noble-updates noble-backports\n" in updated
    assert f"URIs: {uri}\nSuites: noble-security\n" in updated


def test_a_non_ubuntu_source_is_still_dropped(apt: Path) -> None:
    (apt / "sources.list.d" / "ubuntu.sources").write_text(
        "Types: deb\n"
        "URIs: http://security.ubuntu.com/ubuntu/\n"
        "Suites: noble-security\n"
        "Components: main\n",
        encoding="utf-8",
    )
    (apt / "sources.list.d" / "vendor.sources").write_text(
        "Types: deb\n"
        "URIs: https://ppa.launchpadcontent.net/vendor/stable/ubuntu\n"
        "Suites: noble\n"
        "Components: main\n",
        encoding="utf-8",
    )
    (apt / "sources.list").write_text(
        "deb http://azure.archive.ubuntu.com.example.net/ubuntu noble main\n",
        encoding="utf-8",
    )

    run = _run(apt)

    updated = "\n".join(run.trace["sources"])
    assert "Suites: noble-security" in updated
    assert "ppa.launchpadcontent.net" not in updated
    assert "example.net" not in updated
    assert "deb " not in updated


def _use_archive(apt: Path) -> None:
    (apt / "sources.list").write_text(
        "deb http://archive.ubuntu.com/ubuntu/ noble main\n", encoding="utf-8"
    )


def test_a_failing_apt_cache_fails_the_step(
    apt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_archive(apt)
    monkeypatch.setenv("APT_TEST_FAIL_CACHE", "1")

    run = _run(apt, check=False)

    assert run.returncode != 0
    assert not run.stdout
    assert "Unpacked for Qt" not in run.stderr
    assert "apt-cache could not list the packages' dependencies" in run.stderr


def test_update_failure_stops_before_download_with_the_system_sources(
    apt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("POLYGLOTIC_APT_TIMEOUT_SECONDS", "1")
    _use_archive(apt)
    monkeypatch.setenv("APT_TEST_FAIL_OFFICIAL", "1")

    run = _run(apt, check=False)

    assert run.returncode == 1
    assert not run.stdout
    assert (
        "Qt libraries: image sources failed within 150 s, and the fallback "
        "(archive.ubuntu.com) is the host that failed, so it was not retried"
    ) in run.stderr
    calls = "\n".join(run.trace["sources"])
    assert calls.count("http://archive.ubuntu.com/ubuntu") == 1
    args = run.trace["update"]
    assert "Acquire::http::Timeout=1" in args
    assert "Acquire::https::Timeout=1" in args
    assert "APT::Update::Error-Mode=any" in args
    assert sum(arg.startswith("Dir::Etc::Source") for arg in args) == 2
    assert "cache" not in run.trace and "show" not in run.trace


def test_system_sources_timeout_retries_against_archive(
    apt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (apt / "sources.list").write_text(
        "deb http://gb.archive.ubuntu.com/ubuntu/ noble main\n", encoding="utf-8"
    )
    timeout_bin = apt / "timeout-bin"
    timeout_bin.mkdir()
    wrapper = timeout_bin / "timeout"
    wrapper.write_text(
        '#!/usr/bin/env bash\nset -euo pipefail\nprintf "trace|timeout|%s|%s\\n" "$1" "$2" >&3\nshift 2\nexec "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", str(timeout_bin), prepend=os.pathsep)
    monkeypatch.setenv("POLYGLOTIC_APT_WALL_SECONDS", "2")
    monkeypatch.setenv("APT_TEST_TIMEOUT_DOWNLOAD", "1")

    run = _run(apt, check=False, timeout=30)

    assert run.returncode == 0
    assert run.trace["timeout"] == ["--kill-after=1s|2s", "--kill-after=1s|2s"]
    phases = run.trace["phases"]
    primary = "deb http://gb.archive.ubuntu.com/ubuntu/ noble main"
    fallback = "deb http://archive.ubuntu.com/ubuntu noble main"
    assert [line.split("|", 2)[:2] for line in phases] == [
        ["enter", "update"],
        ["complete", "update"],
        ["enter", "fonts-wqy-microhei"],
        ["enter", "update"],
        ["complete", "update"],
        ["enter", "fonts-wqy-microhei"],
        ["complete", "fonts-wqy-microhei"],
    ]
    assert primary in phases[0]
    assert primary in phases[1]
    assert primary in phases[2]
    assert all(fallback in line for line in phases[3:])
    assert "QT_QPA_PLATFORM=offscreen" in run.stdout


def test_system_sources_real_timeout_stops_slow_download(
    apt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (apt / "sources.list").write_text(
        "deb http://gb.archive.ubuntu.com/ubuntu/ noble main\n", encoding="utf-8"
    )
    monkeypatch.setenv("POLYGLOTIC_APT_WALL_SECONDS", "2")
    monkeypatch.setenv("APT_TEST_SLOW", "system-download")

    deadline = time.monotonic() + 7
    run = _run(apt, check=False, timeout=30)

    assert run.returncode == 0
    assert time.monotonic() < deadline
    phases = run.trace["phases"]
    primary = "deb http://gb.archive.ubuntu.com/ubuntu/ noble main"
    fallback = "deb http://archive.ubuntu.com/ubuntu noble main"
    assert [line.split("|", 2)[:2] for line in phases] == [
        ["enter", "update"],
        ["complete", "update"],
        ["enter", "fonts-wqy-microhei"],
        ["enter", "update"],
        ["complete", "update"],
        ["enter", "fonts-wqy-microhei"],
        ["complete", "fonts-wqy-microhei"],
    ]
    assert all(primary in line for line in phases[:3])
    assert all(fallback in line for line in phases[3:])
    assert "QT_QPA_PLATFORM=offscreen" in run.stdout


def _slow_mirrors(apt: Path, monkeypatch: pytest.MonkeyPatch, which: str) -> None:
    _use_archive(apt)
    monkeypatch.setenv("POLYGLOTIC_APT_MIRROR", "https://mirror.example.org/ubuntu")
    monkeypatch.setenv("POLYGLOTIC_APT_WALL_SECONDS", "2")
    monkeypatch.setenv("APT_TEST_SLOW", which)


def test_a_slow_first_mirror_falls_back_to_the_archive(
    apt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _slow_mirrors(apt, monkeypatch, "first")

    deadline = time.monotonic() + 7
    run = _run(apt, check=False, timeout=30)

    assert run.returncode == 0
    assert time.monotonic() < deadline
    calls = "\n".join(run.trace["sources"])
    assert "https://mirror.example.org/ubuntu" in calls
    assert "http://archive.ubuntu.com/ubuntu" in calls
    assert "QT_QPA_PLATFORM=offscreen" in run.stdout


def test_both_mirrors_slow_fails_by_name_within_the_caps(
    apt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _slow_mirrors(apt, monkeypatch, "both")

    deadline = time.monotonic() + 7
    run = _run(apt, check=False, timeout=30)

    assert run.returncode == 1
    assert time.monotonic() < deadline
    assert (
        "Qt libraries: both mirrors failed within 2 s each "
        "(https://mirror.example.org/ubuntu, archive.ubuntu.com)"
    ) in run.stderr


def _update_phases(run: Run) -> list[str]:
    return [line for line in run.trace["phases"] if line.startswith("enter|update|")]


@pytest.mark.parametrize(
    ("image_source", "mirror"),
    [
        ("deb http://archive.ubuntu.com/ubuntu/ noble main\n", None),
        (
            "deb http://gb.archive.ubuntu.com/ubuntu/ noble main\n",
            "http://archive.ubuntu.com/ubuntu",
        ),
    ],
    ids=("image-sources-on-archive", "mirror-is-archive"),
)
def test_fallback_differs_from_a_failed_archive_primary(
    apt: Path, monkeypatch: pytest.MonkeyPatch, image_source: str, mirror: str | None
) -> None:
    (apt / "sources.list").write_text(image_source, encoding="utf-8")
    if mirror:
        monkeypatch.setenv("POLYGLOTIC_APT_MIRROR", mirror)
    monkeypatch.setenv("APT_TEST_FAIL_OFFICIAL", "1")

    run = _run(apt, check=False)

    assert run.returncode == 1
    assert not run.stdout
    updates = [line.split("|", 2)[2] for line in _update_phases(run)]
    hosts = [re.findall(r"https?://([^/\s]+)", sources) for sources in updates]
    assert hosts == [["archive.ubuntu.com"]]
    primary = mirror or "image sources"
    assert (
        f"Qt libraries: {primary} failed within 150 s, and the fallback "
        "(archive.ubuntu.com) is the host that failed, so it was not retried"
    ) in run.stderr


def test_a_security_host_failure_still_falls_back_to_the_archive(
    apt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stock Ubuntu sources: main on archive.ubuntu.com, security on
    security.ubuntu.com. When only the security host fails, the fallback
    moves every stanza onto archive.ubuntu.com and recovers, so it must run."""
    (apt / "sources.list").write_text(
        "deb http://archive.ubuntu.com/ubuntu/ noble main\n"
        "deb http://security.ubuntu.com/ubuntu/ noble-security main\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("APT_TEST_FAIL_SECURITY", "1")

    run = _run(apt, check=False)

    assert run.returncode == 0
    updates = _update_phases(run)
    assert len(updates) == 2  # the image's sources, then the fallback
    assert "security.ubuntu.com" not in updates[1]
    assert "is the host that failed" not in run.stderr
