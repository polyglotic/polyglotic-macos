"""Run the actual distribution steps with stand-ins for Apple and Velopack."""

import hashlib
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
        "macos_dmg.sh",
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
  elif [ "$2" = --strict ]; then
    echo "verify $*" >> dmg-calls
    test "$RESULT" != BadDmgSig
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
    if [ "$RESULT" = Invalid ] || { [ "$RESULT" = DmgInvalid ] && [[ "$3" == *.dmg ]]; }; then
      echo '{"status":"Invalid"}'
    else
      echo '{"status":"Accepted"}'
    fi ;;
  "stapler staple")
    if [ -d "$3" ]; then
      touch "$3/ticket"
    elif [ "$RESULT" != MissingTicket ]; then
      touch "${3}.ticket"
    fi ;;
  "stapler validate")
    if [ -d "$3" ]; then
      test -f "$3/ticket"
    else
      test -f "${3}.ticket"
    fi ;;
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
if [ "$RESULT" = DmgRefused ] && [[ "$*" == *.dmg ]]; then exit 1; fi
""",
    )
    tool(
        root,
        "ditto",
        r"""
if [ "$1" = -x ]; then
  if [[ "$3" == *-Portable.zip ]]; then
    mkdir -p "$4/Polyglotic.app/Contents/MacOS"
    cp "$3" "$4/Polyglotic.app/ticket"
    touch "$4/Polyglotic.app/Contents/MacOS/UpdateMac"
  else
    mkdir -p "$4/Polyglotic Preview.app"
    if [ "$RESULT" != Lost ]; then cp "$3" "$4/Polyglotic Preview.app/ticket"; fi
  fi
elif [ $# -eq 2 ]; then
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
        "ln",
        r"""
echo "ln $*" >> dmg-calls
test "$1" = -s
printf '%s\n' "$2" > "$3"
""",
    )
    tool(
        root,
        "sleep",
        'echo "sleep $*" >> dmg-calls\n',
    )
    tool(
        root,
        "hdiutil",
        r"""
echo "Fixture signer" >&2
echo "hdiutil $*" >> dmg-calls
test "$1" = create
if [ "${RESULT:-}" = BadHdiutil ]; then exit 1; fi
if [ "${RESULT:-}" = TransientHdiutil ]; then
  echo x >> hdiutil-attempts
  if [ "$(wc -l < hdiutil-attempts)" -lt 3 ]; then exit 1; fi
fi
shift
volname="" srcfolder="" fmt="" ov="" out=""
while [ $# -gt 0 ]; do
  case "$1" in
    -volname) volname=$2; shift 2 ;;
    -srcfolder) srcfolder=$2; shift 2 ;;
    -format) fmt=$2; shift 2 ;;
    -ov) ov=1; shift ;;
    *) out=$1; shift ;;
  esac
done
test -n "$volname" && test -d "$srcfolder" && test "$fmt" = UDZO && test "$ov" = 1 && test -n "$out"
test "$(cat "$srcfolder/Applications")" = "/Applications"
app_dir=$(find "$srcfolder" -maxdepth 1 -mindepth 1 -type d -name '*.app' | head -n 1)
test -n "$app_dir"
has_update_mac=no
if [ -f "$app_dir/Contents/MacOS/UpdateMac" ]; then has_update_mac=yes; fi
has_ticket=no
if [ -f "$app_dir/ticket" ]; then has_ticket=yes; fi
rm -f "${out}.ticket"
printf 'volname=%s\nformat=%s\napp=%s\nlinks=%s\nhas_update_mac=%s\nhas_ticket=%s\n' \
  "$volname" "$fmt" "$(basename "$app_dir")" "$(cat "$srcfolder/Applications")" \
  "$has_update_mac" "$has_ticket" > "$out"
""",
    )
    tool(
        root,
        "plutil",
        'if [ "$RESULT" != WrongApp ]; then echo io.polyglotic.desktop.preview; fi',
    )
    tool(
        root,
        "shasum",
        r"""
test "$1" = -a && test "$2" = 256
shift 2
if [ "$1" = -c ]; then
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum -c "$2"
  else
    /usr/bin/shasum -a 256 -c "$2"
  fi
else
  test -f "$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | sed 's/ \*/  /'
  else
    /usr/bin/shasum -a 256 "$1"
  fi
fi
""",
    )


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
        "BadDmgSig",
        "DmgInvalid",
        "MissingTicket",
        "DmgRefused",
        "Accepted",
    ):
        app = tmp_path / "dist/Polyglotic.app"
        app.mkdir(parents=True, exist_ok=True)
        (app / "ticket").unlink(missing_ok=True)
        (tmp_path / "build/package/Polyglotic-macos-arm64.dmg").unlink(missing_ok=True)
        (tmp_path / "build/package/Polyglotic-macos-arm64.dmg.ticket").unlink(
            missing_ok=True
        )
        script = step("macos_notary.sh submit")
        run = exercise(tmp_path, script, RESULT=result, SIGNING_KEYCHAIN="temporary")
        assert (run.returncode == 0) == (result == "Accepted"), (result, run.stderr)
    dmg = tmp_path / "build/package/Polyglotic-macos-arm64.dmg"
    assert dmg.read_text(encoding="utf-8").splitlines() == [
        "volname=Polyglotic Preview",
        "format=UDZO",
        "app=Polyglotic Preview.app",
        "links=/Applications",
        "has_update_mac=no",
        "has_ticket=yes",
    ]
    uploads = [
        s
        for s in steps()
        if s.get("with", {}).get("path") == "build/package/Polyglotic-macos-arm64.zip"
    ]
    assert len(uploads) == 1 and "success() && inputs.keep_app" in uploads[0]["if"]
    assert "continue-on-error" not in uploads[0]
    dmg_uploads = [
        s
        for s in steps()
        if s.get("with", {}).get("path") == "build/package/Polyglotic-macos-arm64.dmg"
    ]
    assert len(dmg_uploads) == 1
    assert (
        dmg_uploads[0]["name"]
        == "Keep the packed preview's dmg (only when asked; 1 day)"
    )
    assert "success() && inputs.keep_app" in dmg_uploads[0]["if"]
    assert dmg_uploads[0]["with"] == {
        "name": "macos-preview-dmg-${{ github.run_id }}",
        "path": "build/package/Polyglotic-macos-arm64.dmg",
        "retention-days": 1,
        "if-no-files-found": "error",
        "compression-level": 0,
    }
    assert "continue-on-error" not in dmg_uploads[0]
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


def test_macos_notary_rejects_invalid_identities(tmp_path: Path) -> None:
    tools(tmp_path)
    tool(tmp_path, "signer", "touch signed")
    app = tmp_path / "dist/Polyglotic.app"
    app.mkdir(parents=True)
    for identity in ("", "-", "A" * 39, "G" * 40, "A" * 39 + "\n"):
        run = exercise(
            tmp_path,
            "bash tools/package/macos_notary.sh signed dist/Polyglotic.app",
            POLYGLOTIC_CODESIGN_IDENTITY=identity,
            SIGNING_KEYCHAIN="temporary",
            RESULT="Accepted",
        )
        assert run.returncode != 0, (identity, run.stderr)
        assert "Mac distribution failed during signature verification" in run.stderr
        assert not (tmp_path / "signed").exists()
        assert not (tmp_path / "calls").exists()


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


def test_macos_dmg_signs_notarises_and_verifies_without_app_entitlements(
    tmp_path: Path,
) -> None:
    tools(tmp_path)
    app = tmp_path / "dist/Polyglotic.app"
    app.mkdir(parents=True)
    (app / "ticket").write_text("stapled", encoding="utf-8")

    # Rejects missing app bundle, invalid or empty identities and unset keychain.
    for target, identity, keychain in (
        ("dist/Missing.app", FINGERPRINT, "temporary"),
        ("dist/Polyglotic.app", "", "temporary"),
        ("dist/Polyglotic.app", "-", "temporary"),
        ("dist/Polyglotic.app", "A" * 39, "temporary"),
        ("dist/Polyglotic.app", "G" * 40, "temporary"),
        ("dist/Polyglotic.app", "A" * 39 + "\n", "temporary"),
        ("dist/Polyglotic.app", FINGERPRINT, ""),
    ):
        run = exercise(
            tmp_path,
            f'bash tools/package/macos_dmg.sh "{target}" build/out.dmg',
            POLYGLOTIC_CODESIGN_IDENTITY=identity,
            SIGNING_KEYCHAIN=keychain,
            RESULT="Accepted",
        )
        assert run.returncode != 0
        assert "Mac DMG distribution failed during input validation" in run.stderr
        assert not (tmp_path / "build/out.dmg").exists()
        assert not (tmp_path / "signed").exists()
        assert not (tmp_path / "dmg-calls").exists()

    # Rejects creation, signature verification, notarisation, ticket and Gatekeeper failures.
    for result, expected_stage in (
        ("BadHdiutil", "DMG creation"),
        ("BadDmgSig", "DMG signature verification"),
        ("Invalid", "Apple notarisation"),
        ("MissingTicket", "ticket validation"),
        ("Refused", "Gatekeeper assessment"),
    ):
        for artifact in (
            "calls",
            "dmg-calls",
            "signed",
            "hdiutil-attempts",
            "build/out.dmg",
        ):
            (tmp_path / artifact).unlink(missing_ok=True)
        run = exercise(
            tmp_path,
            "bash tools/package/macos_dmg.sh dist/Polyglotic.app build/out.dmg",
            SIGNING_KEYCHAIN="temporary",
            RESULT=result,
        )
        assert run.returncode != 0, (result, run.stderr)
        assert f"Mac DMG distribution failed during {expected_stage}" in run.stderr
        if result == "BadHdiutil":
            bad_calls = (
                (tmp_path / "dmg-calls").read_text(encoding="utf-8").splitlines()
            )
            assert sum(line.startswith("hdiutil ") for line in bad_calls) == 3
            assert bad_calls.count("sleep 2") == 2
            assert not (tmp_path / "build/out.dmg").exists()
            assert not (tmp_path / "signed").exists()

    # Retries transient hdiutil create failures up to 3 attempts and succeeds.
    for artifact in (
        "calls",
        "dmg-calls",
        "signed",
        "hdiutil-attempts",
        "build/out.dmg",
    ):
        (tmp_path / artifact).unlink(missing_ok=True)
    run = exercise(
        tmp_path,
        "bash tools/package/macos_dmg.sh dist/Polyglotic.app build/out.dmg",
        SIGNING_KEYCHAIN="temporary",
        RESULT="TransientHdiutil",
    )
    assert run.returncode == 0, run.stderr
    retry_calls = (tmp_path / "dmg-calls").read_text(encoding="utf-8").splitlines()
    assert sum(line.startswith("hdiutil ") for line in retry_calls) == 3
    assert retry_calls.count("sleep 2") == 2

    # Happy path: default volume name from .app, UDZO, /Applications link, no entitlements.
    for artifact in (
        "calls",
        "dmg-calls",
        "signed",
        "hdiutil-attempts",
        "build/out.dmg",
    ):
        (tmp_path / artifact).unlink(missing_ok=True)
    run = exercise(
        tmp_path,
        "bash tools/package/macos_dmg.sh dist/Polyglotic.app build/out.dmg",
        SIGNING_KEYCHAIN="temporary",
        RESULT="Accepted",
    )
    assert run.returncode == 0, run.stderr
    assert (
        "Developer ID DMG signature, ticket and Gatekeeper checks passed" in run.stderr
    )
    assert (tmp_path / "build/out.dmg").read_text(encoding="utf-8").splitlines() == [
        "volname=Polyglotic",
        "format=UDZO",
        "app=Polyglotic.app",
        "links=/Applications",
        "has_update_mac=no",
        "has_ticket=yes",
    ]
    signed_lines = (tmp_path / "signed").read_text(encoding="utf-8").splitlines()
    assert signed_lines == [
        f"--force --timestamp --sign {FINGERPRINT} --keychain temporary build/out.dmg"
    ]
    assert "--entitlements" not in signed_lines[0]
    assert "macos.entitlements" not in signed_lines[0]
    assert "--options" not in signed_lines[0]
    assert "runtime" not in signed_lines[0]
    dmg_calls = (tmp_path / "dmg-calls").read_text(encoding="utf-8").splitlines()
    assert any(line.startswith("ln -s /Applications ") for line in dmg_calls)
    assert any(
        line.startswith("hdiutil create -volname Polyglotic -srcfolder ")
        and "-ov -format UDZO build/out.dmg" in line
        for line in dmg_calls
    )
    assert "verify --verify --strict build/out.dmg" in dmg_calls
    assert (tmp_path / "calls").read_text(encoding="utf-8").splitlines() == [
        "notarytool submit",
        "stapler staple",
        "stapler validate",
        "-a -t open --context context:primary-signature -vvv build/out.dmg",
    ]


def test_release_dmg_step_packages_portable_app_and_updates_checksums(
    tmp_path: Path,
) -> None:
    tools(tmp_path)
    (tmp_path / "dist/Polyglotic.app/Contents/MacOS").mkdir(parents=True)
    channel = "macos-arm64-alpha"
    release_dir = tmp_path / "build/package/release"
    release_dir.mkdir(parents=True)
    portable = release_dir / f"Polyglotic-{channel}-Portable.zip"
    portable_bytes = b"portable zip payload"
    portable.write_bytes(portable_bytes)
    portable_hash = hashlib.sha256(portable_bytes).hexdigest()
    sums = release_dir / "SHA256SUMS"

    script = step("Polyglotic-$CHANNEL.dmg")
    for result in ("BadDmgSig", "Invalid", "MissingTicket", "Refused", "Accepted"):
        sums.write_text(
            f"{portable_hash}  {portable.name}\n", encoding="utf-8", newline="\n"
        )
        dmg = release_dir / f"Polyglotic-{channel}.dmg"
        dmg.unlink(missing_ok=True)
        (release_dir / f"Polyglotic-{channel}.dmg.ticket").unlink(missing_ok=True)
        (tmp_path / "signed").unlink(missing_ok=True)
        run = exercise(
            tmp_path,
            script,
            CHANNEL=channel,
            SIGNING_KEYCHAIN="temporary",
            RESULT=result,
        )
        assert (run.returncode == 0) == (result == "Accepted"), (result, run.stderr)

    dmg = release_dir / f"Polyglotic-{channel}.dmg"
    assert dmg.read_text(encoding="utf-8").splitlines() == [
        "volname=Polyglotic",
        "format=UDZO",
        "app=Polyglotic.app",
        "links=/Applications",
        "has_update_mac=yes",
        "has_ticket=yes",
    ]
    dmg_hash = hashlib.sha256(dmg.read_bytes()).hexdigest()
    assert sums.read_text(encoding="utf-8").splitlines() == [
        f"{portable_hash}  {portable.name}",
        f"{dmg_hash}  {dmg.name}",
    ]
    signed_lines = (tmp_path / "signed").read_text(encoding="utf-8").splitlines()
    assert len(signed_lines) == 1
    assert "--entitlements" not in signed_lines[0]
    assert "--options" not in signed_lines[0]

    workflow_steps = steps()
    runs = [s.get("run", "") for s in workflow_steps]
    pack_idx = next(i for i, r in enumerate(runs) if "tools/package/pack.sh" in r)
    dmg_idx = next(i for i, r in enumerate(runs) if "Polyglotic-$CHANNEL.dmg" in r)
    upload_idx = next(
        i
        for i, s in enumerate(workflow_steps)
        if s.get("with", {}).get("path") == "build/package/release/"
    )
    assert pack_idx < dmg_idx < upload_idx
    assert workflow_steps[dmg_idx]["if"] == "${{ success() && inputs.release }}"
