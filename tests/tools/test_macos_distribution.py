"""Run the actual distribution steps with stand-ins for Apple and Velopack."""

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "tools/package"
BASH = "C:/Program Files/Git/bin/bash.exe" if sys.platform == "win32" else "bash"
PRIVATE = "Fixture signer"
FINGERPRINT = "A" * 40


def steps() -> list[dict[str, Any]]:
    path = ROOT / ".github/workflows/macos.yml"
    result: list[dict[str, Any]] = yaml.safe_load(path.read_bytes())["jobs"]["macos"][
        "steps"
    ]
    return result


def step(text: str) -> str:
    return next(s["run"] for s in steps() if text in s.get("run", ""))


def tool(root: Path, name: str, script: str) -> None:
    path = root / "bin" / name
    path.write_text("#!/bin/bash\nset -eu\n" + script, encoding="utf-8", newline="\n")
    path.chmod(0o755)


def exercise(
    root: Path, script: str, **values: str
) -> subprocess.CompletedProcess[str]:
    (root / "step.sh").write_text(
        'set -euo pipefail\nexport PATH="$PWD/bin:$PATH" TMPDIR="$PWD"\n'
        'export GITHUB_ENV="$PWD/job" RUNNER_TEMP="$PWD"\n'
        'export POLYGLOTIC_REAL_CODESIGN="$PWD/bin/signer"\n' + script,
        encoding="utf-8",
        newline="\n",
    )
    run = subprocess.run(
        [BASH, "step.sh"],
        cwd=root,
        capture_output=True,
        text=True,
        env={**os.environ, "POLYGLOTIC_CODESIGN_IDENTITY": FINGERPRINT, **values},
        timeout=20,
        check=False,
    )
    assert PRIVATE not in run.stdout + run.stderr
    return run


def test_credential_step_selects_only_the_matching_identity(tmp_path: Path) -> None:
    (tmp_path / "bin").mkdir()
    tool(tmp_path, "openssl", "echo fake")
    tool(
        tmp_path,
        "security",
        r"""
echo "Fixture signer" >&2
if [ "$1" = find-identity ]; then
  printf '  1) %s "Developer ID Application: Fixture signer (TEST)"\n' "$HASH"
fi
""",
    )
    tool(tmp_path, "xcrun", 'test "$1 $2" = "notarytool store-credentials"\n')
    credentials = {
        "IDENTITY": "Developer ID Application: Fixture signer (TEST)",
        "TEAM": "TEST",
        "KEY_ID": "key-id",
        "ISSUER": "issuer",
        "P8": "dGVzdA==",
        "P12": "dGVzdA==",
        "P12_PASSWORD": "test",
        "HASH": FINGERPRINT,
    }
    for change in (
        {"P12": ""},
        {"TEAM": ""},
        {"TEAM": "OTHER"},
        {"IDENTITY": "Developer ID Application: Other (TEST)"},
        {"P8": ""},
        {},
    ):
        job = tmp_path / "job"
        job.unlink(missing_ok=True)
        run = exercise(tmp_path, step("security import"), **(credentials | change))
        assert (run.returncode == 0) == (not change)
        if "IDENTITY" in change:
            assert (
                "Mac credentials failed during Developer ID verification" in run.stderr
            )
        exported = job.read_text() if job.exists() else ""
        assert PRIVATE not in exported
        assert (f"POLYGLOTIC_CODESIGN_IDENTITY={FINGERPRINT}" in exported) == (
            not change
        )
        assert not list(tmp_path.rglob("*.p12")) and not list(tmp_path.rglob("*.p8"))


def tools(root: Path) -> None:
    (root / "bin").mkdir()
    target = root / "tools/package"
    target.mkdir(parents=True)
    for name in (
        "macos_codesign.sh",
        "macos_notary.sh",
        "macos.entitlements",
        "pack.sh",
    ):
        shutil.copyfile(PACKAGE / name, target / name)
    tool(
        root,
        "signer",
        r"""
echo "Fixture signer" >&2
if [ "$1" = --display ]; then
  echo "Authority=Developer ID Application: Fixture signer (TEST)"
  if [ "$RESULT" != NoTimestamp ]; then echo "Timestamp=sample"; fi
  echo "CodeDirectory v=20500 flags=0x10000(runtime)"
elif [ "$1" = --verify ]; then
  if [[ "$2" == -R=* ]]; then
    [[ "$2" == *"certificate leaf = H\"$POLYGLOTIC_CODESIGN_IDENTITY\"" ]]
    test "$RESULT" != WrongSigner
  fi
else
  echo "$*" >> signed
fi
""",
    )
    tool(
        root,
        "xcrun",
        r"""
echo "Fixture signer" >&2
echo "$1 $2" >> calls
case "$1 $2" in
  "notarytool submit")
    [[ "$*" == *" --wait "* && "$*" == *"--keychain-profile polyglotic"* ]]
    if [ "$RESULT" = Invalid ]; then echo '{"status":"Invalid"}'; else echo '{"status":"Accepted"}'; fi ;;
  "stapler staple") touch "$3/ticket" ;;
  "stapler validate") test -f "$3/ticket" ;;
  *) exit 1 ;;
esac
""",
    )
    tool(
        root,
        "jq",
        r"""
test "$*" = '-e .status == "Accepted"'
grep -Fx '{"status":"Accepted"}'
""",
    )
    tool(
        root,
        "spctl",
        r"""
echo "Fixture signer" >&2
echo "$*" >> calls
test "$RESULT" != Refused
""",
    )
    tool(
        root,
        "ditto",
        r"""
if [ "$1" = -x ]; then
  mkdir -p "$4/Polyglotic Preview.app"
  if [ "$RESULT" != Lost ]; then cp "$3" "$4/Polyglotic Preview.app/ticket"; fi
elif [ "$1" = dist/Polyglotic.app ]; then
  cp -r "$1" "$2"
elif [ "$3" = --sequesterRsrc ]; then
  cp "$5/ticket" "$6"
else
  touch "$5"
fi
""",
    )
    tool(
        root,
        "plutil",
        'if [ "$RESULT" != WrongApp ]; then echo io.polyglotic.desktop.preview; fi',
    )
    tool(root, "shasum", 'test -f "$3"\n')


def test_preview_verifies_the_extracted_ticket_before_upload(tmp_path: Path) -> None:
    tools(tmp_path)
    (tmp_path / "build/package").mkdir(parents=True)
    for result in (
        "WrongApp",
        "NoTimestamp",
        "WrongSigner",
        "Invalid",
        "Lost",
        "Refused",
        "Accepted",
    ):
        app = tmp_path / "dist/Polyglotic.app"
        app.mkdir(parents=True, exist_ok=True)
        (app / "ticket").unlink(missing_ok=True)
        script = step("macos_notary.sh submit")
        run = exercise(tmp_path, script, RESULT=result, SIGNING_KEYCHAIN="temporary")
        assert (run.returncode == 0) == (result == "Accepted"), (result, run.stderr)
    uploads = [
        s
        for s in steps()
        if s.get("with", {}).get("path") == "build/package/Polyglotic-macos-arm64.zip"
    ]
    assert len(uploads) == 1 and "success() && inputs.keep_app" in uploads[0]["if"]
    assert "continue-on-error" not in uploads[0]
    assert "POLYGLOTIC_BUILD_FLAVOUR=preview" in step("TAG=v")
    assert "--flavour" in step("tools.package.build")


def test_developer_id_rejects_ad_hoc_and_empty_identities(tmp_path: Path) -> None:
    tools(tmp_path)
    tool(tmp_path, "signer", "touch signed")
    for identity, expected in (("-", FINGERPRINT), ("-", "-"), ("", "")):
        run = exercise(
            tmp_path,
            'bash tools/package/macos_codesign.sh -s "$IDENTITY" Polyglotic.app',
            POLYGLOTIC_DEVELOPER_ID="1",
            POLYGLOTIC_CODESIGN_IDENTITY=expected,
            IDENTITY=identity,
        )
        assert run.returncode == 1, run.stderr
        assert not (tmp_path / "signed").exists()


def test_pack_staples_after_velopack_adds_the_updater(tmp_path: Path) -> None:
    tools(tmp_path)
    tool(tmp_path, "uv", 'echo "id=Polyglotic title=Polyglotic"')
    tool(
        tmp_path,
        "dotnet",
        r"""
app="stage folder/Polyglotic.app"
mkdir -p "$app/Contents/MacOS"
for target in "$app/Contents/MacOS/UpdateMac" "$app"; do
  codesign -s "$POLYGLOTIC_CODESIGN_IDENTITY" -f --timestamp --options runtime --entitlements dotnet "$target"
done
test -f "$app/ticket"
""",
    )
    run = exercise(
        tmp_path,
        "bash tools/package/pack.sh 0.2.0 macos-arm64-alpha source out",
        POLYGLOTIC_CODESIGN_IDENTITY=FINGERPRINT,
        POLYGLOTIC_DEVELOPER_ID="1",
        POLYGLOTIC_NOTARIZE="1",
        SIGNING_KEYCHAIN="temporary",
        RESULT="Accepted",
    )
    assert run.returncode == 0, run.stderr
    updater, app = (tmp_path / "signed").read_text().splitlines()
    assert "--entitlements" not in updater and updater.endswith("/UpdateMac")
    assert "macos.entitlements" in app and app.endswith("/Polyglotic.app")
    for line in (updater, app):
        assert "--timestamp --options runtime" in line and "dotnet" not in line
    assert plistlib.loads((PACKAGE / "macos.entitlements").read_bytes()) == {
        "com.apple.security.device.audio-input": True,
    }
    assert (tmp_path / "calls").read_text().splitlines() == [
        "notarytool submit",
        "stapler staple",
        "stapler validate",
        "-a -vvv --type execute stage folder/Polyglotic.app",
    ]
