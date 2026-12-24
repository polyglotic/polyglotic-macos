"""A learner's Mac on GitHub's Mac: the parts that judge,
on any OS - what a Mach-O file loads and whether a learner's Mac has it,
Gatekeeper's verdict, the quarantine a browser writes, what may be hidden.
The checks themselves run on GitHub's Mac (the macOS job's learner part)."""

import json
import os
import re
import struct
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from tools import macos_learner_checks as learner

LC_LOAD_DYLIB, LC_RPATH, LC_SEGMENT_64 = 0xC, 0x8000001C, 0x19


def _command(cmd: int, name: str) -> bytes:
    text = name.encode() + b"\0"
    size = (12 + len(text) + 7) // 8 * 8
    return struct.pack("<III", cmd, size, 12) + text.ljust(size - 12, b"\0")


def macho(*names: str, rpaths: tuple[str, ...] = ()) -> bytes:
    """A thin 64-bit Mach-O with these libraries and rpaths (and a segment
    command, which is skipped)."""
    commands = [struct.pack("<II", LC_SEGMENT_64, 72) + bytes(64)]
    commands += [_command(LC_LOAD_DYLIB, n) for n in names]
    commands += [_command(LC_RPATH, r) for r in rpaths]
    body = b"".join(commands)
    header = struct.pack(
        "<IiiIIIII", 0xFEEDFACF, 0x0100000C, 0, 6, len(commands), len(body), 0, 0
    )
    return header + body


def fat(*slices: bytes) -> bytes:
    """A universal binary of these slices (fat_arch, big-endian)."""
    head = struct.pack(">II", 0xCAFEBABE, len(slices))
    offset = 4096
    arches = b""
    data = b""
    for piece in slices:
        arches += struct.pack(
            ">iiIII", 0x0100000C, 0, offset + len(data), len(piece), 12
        )
        data += piece
    return (head + arches).ljust(offset, b"\0") + data


def test_a_mach_o_says_what_it_loads() -> None:
    found = learner.loads(
        macho(
            "@rpath/QtCore.framework/QtCore",
            "/usr/lib/libSystem.B.dylib",
            rpaths=("@loader_path/../Frameworks",),
        )
    )
    assert found == (
        ["@rpath/QtCore.framework/QtCore", "/usr/lib/libSystem.B.dylib"],
        ["@loader_path/../Frameworks"],
    )


def test_every_slice_of_a_universal_binary_is_read() -> None:
    found = learner.loads(
        fat(macho("/usr/lib/libz.1.dylib"), macho("/opt/homebrew/lib/x"))
    )
    assert found == (["/usr/lib/libz.1.dylib", "/opt/homebrew/lib/x"], [])


def test_what_isnt_a_mach_o_is_none() -> None:
    assert learner.loads(b"PK\x03\x04 a zip") is None
    # a Java class file starts 0xcafebabe too, with a version where a count is
    assert learner.loads(struct.pack(">II", 0xCAFEBABE, 0x34)) is None


@pytest.mark.parametrize(
    ("reference", "outside"),
    [
        ("@rpath/libpython3.12.dylib", False),
        ("@loader_path/../Frameworks/libssl.3.dylib", False),
        ("/usr/lib/libSystem.B.dylib", False),
        ("/System/Library/Frameworks/AVFoundation.framework/AVFoundation", False),
        ("/opt/homebrew/opt/libsndfile/lib/libsndfile.1.dylib", True),
        ("/usr/local/lib/libportaudio.2.dylib", True),
        ("/Library/Frameworks/Python.framework/Versions/3.12/Python", True),
        ("/Users/runner/.local/share/uv/python/cpython-3.12.15/lib", True),
    ],
)
def test_only_the_app_and_macos_are_where_a_learner_has_them(
    reference: str, outside: bool
) -> None:
    assert learner.outside(reference) is outside


def test_an_app_that_loads_from_homebrew_is_named_with_what(tmp_path: Path) -> None:
    app = tmp_path / "Polyglotic.app" / "Contents"
    (app / "MacOS").mkdir(parents=True)
    (app / "Frameworks").mkdir()
    (app / "MacOS" / "Polyglotic").write_bytes(macho("/usr/lib/libSystem.B.dylib"))
    (app / "Frameworks" / "_soundfile.so").write_bytes(
        macho("@rpath/x.dylib", "/opt/homebrew/lib/libsndfile.1.dylib")
    )
    (app / "Resources").mkdir()
    (app / "Resources" / "notes.txt").write_text("not a binary", encoding="utf-8")
    found = learner.linkage_of(tmp_path / "Polyglotic.app")
    assert found == {
        str(Path("Contents/Frameworks/_soundfile.so")): [
            "/opt/homebrew/lib/libsndfile.1.dylib"
        ]
    }
    (app / "Frameworks" / "_soundfile.so").write_bytes(macho("@rpath/x.dylib"))
    assert learner.linkage_of(tmp_path / "Polyglotic.app") == {}


@pytest.mark.parametrize(
    ("said", "verdict"),
    [
        ("Polyglotic.app: rejected\nsource=no usable signature", "rejected"),
        ("Polyglotic.app: rejected\nsource=Unnotarized Developer ID", "rejected"),
        ("Polyglotic.app: accepted\nsource=Notarized Developer ID", "accepted"),
        ("Polyglotic.app: a sealed resource is missing or invalid", "broken"),
        (
            "Polyglotic.app: invalid signature (code or signature have been modified)",
            "broken",
        ),
    ],
)
def test_gatekeepers_verdict_tells_a_broken_seal_from_no_developer_id(
    said: str, verdict: str
) -> None:
    assert learner.gatekeeper_said(said) == verdict


def test_the_quarantine_is_a_browsers() -> None:
    value = learner.quarantine_value(at=0x6730A1B2)
    assert re.fullmatch(r"0083;6730a1b2;Safari;[0-9A-F-]{36}", value)


def _download(
    home: Path,
    *,
    fallback: bool = False,
    failed_write: str = "",
    read: tuple[int, str, str] = (0, "0183;6730a1b2;Safari;private-id\n", ""),
    rejected: bool = False,
) -> tuple[learner.Result, Path | None]:
    # The real copy, extraction probe and cleanup need a disposable Downloads.
    package = home / "release.zip"
    package.write_bytes(b"synthetic package")
    built = home / "Polyglotic.app"
    built.mkdir()
    downloads = home / "Downloads"
    target = downloads / "Polyglotic-macos-arm64-alpha.zip"
    app = downloads / "Polyglotic.app"
    executable = app / "Contents/MacOS/Polyglotic"
    writes: list[str] = []
    signatures: list[Path] = []

    def run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        code, out, err = 0, "", ""
        match cmd:
            case ["xattr", "-w", "com.apple.quarantine", _, path]:
                assert Path(path) == target
                writes.append("zip")
                if failed_write == "zip":
                    code, err = 1, "private-error"
            case ["open", "-a", "Archive Utility", path]:
                assert (
                    Path(path) == target and target.read_bytes() == b"synthetic package"
                )
                if not fallback:
                    executable.parent.mkdir(parents=True)
                    executable.touch()
            case ["pgrep", "-x", "Archive Utility"]:
                code = 1
            case ["ls", *_]:
                out = "private-listing"
            case ["chmod", "-R", "u+rwx", path]:
                assert fallback and Path(path) == app
            case ["ditto", "-x", "-k", source, dest]:
                assert fallback and Path(source) == target and Path(dest) == downloads
                executable.parent.mkdir(parents=True)
                executable.touch()
            case ["xattr", "-r", "-w", "com.apple.quarantine", _, path]:
                assert fallback and Path(path) == app
                writes.append("app")
                if failed_write == "app":
                    code, err = 1, "private-error"
            case ["xattr", "-p", "com.apple.quarantine", path]:
                assert Path(path) == app
                code, out, err = read
            case ["codesign", "--verify", "--deep", "--strict", "-vv", path]:
                assert Path(path) == app
                signatures.append(Path(path))
            case ["codesign", "--display", "--requirements", "-", path]:
                signatures.append(Path(path))
                out = "designated => identifier example"
            case ["spctl", "-a", "-vv", "-t", "exec", path]:
                assert Path(path) == app
                assert signatures == [app, built, app]
                code, err = (1, "rejected") if rejected else (0, "accepted")
            case _:
                raise AssertionError(cmd)
        return subprocess.CompletedProcess(cmd, code, out, err)

    with (
        patch.object(Path, "home", return_value=home),
        patch.object(subprocess, "run", run),
        patch.object(time, "sleep"),
        patch.dict(os.environ, POLYGLOTIC_DEVELOPER_ID="1"),
    ):
        assert Path.home() == home
        check = learner.Learner(home, built, package)
        check.downloaded()
    (result,) = check.results
    assert result.check == "downloaded"
    assert writes == (["zip", "app"] if fallback else ["zip"])
    return result, check.unpacked


@pytest.mark.parametrize(
    "read",
    [
        pytest.param((1, "", "private-error"), id="error"),
        pytest.param((1, "0183;partial", "private-error"), id="partial"),
        pytest.param((0, "", ""), id="empty"),
        pytest.param((0, " \n", ""), id="blank"),
        pytest.param((0, "", "private-warning"), id="stderr-only"),
    ],
)
def test_download_requires_quarantine_evidence(
    tmp_path: Path, read: tuple[int, str, str]
) -> None:
    result, unpacked = _download(tmp_path, read=read)
    assert result.outcome == "fail"
    assert unpacked is None
    assert "quarantine" in result.said
    assert "private-" not in repr(result)


@pytest.mark.parametrize("stage", ["zip", "app"])
def test_failed_quarantine_write_blocks_download(tmp_path: Path, stage: str) -> None:
    result, unpacked = _download(tmp_path, fallback=stage == "app", failed_write=stage)
    assert result.outcome == "fail"
    assert unpacked is None
    assert "quarantine" in result.said and stage in result.said
    assert "private-" not in repr(result)


@pytest.mark.parametrize("fallback", [False, True])
def test_quarantined_download_passes_on_either_route(
    tmp_path: Path, fallback: bool
) -> None:
    result, unpacked = _download(tmp_path, fallback=fallback)
    assert result.outcome == "pass"
    assert unpacked == tmp_path / "Downloads/Polyglotic.app"
    assert result.facts["unpacked_by"].startswith(
        "ditto" if fallback else "Archive Utility"
    )
    assert result.facts["gatekeeper"] == "accepted"
    assert result.facts["quarantine"] == "present"
    assert "private-" not in repr(result)


def test_quarantine_does_not_override_signed_rejection(tmp_path: Path) -> None:
    result, _ = _download(tmp_path, rejected=True)
    assert result.outcome == "fail"
    assert "Gatekeeper rejected" in result.said


def test_what_the_checks_run_on_is_never_hidden() -> None:
    kept = ["/Library/Frameworks/Python.framework/Versions/3.12"]
    assert not learner.hideable("/Library/Frameworks/Python.framework", kept)
    assert learner.hideable("/opt/homebrew", kept)


def test_the_plan_runs_anywhere_and_the_checks_only_on_a_mac(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert learner.main([str(tmp_path), "--dry-run"]) == 0
    assert "fresh_account" in capsys.readouterr().out
    if sys.platform != "darwin":
        assert learner.main([str(tmp_path), "--app", str(tmp_path)]) == 2
    # nothing hidden: nothing to put back
    assert learner.main([str(tmp_path), "--show"]) == 0
    assert "put back: nothing" in capsys.readouterr().out


def test_a_path_that_cant_be_seen_yet_isnt_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert learner.there(tmp_path)
    assert not learner.there(tmp_path / "missing")

    def refused(_self: Path, **_kw: object) -> bool:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "exists", refused)
    assert not learner.there(tmp_path)


def test_the_move_is_clicked_on_the_apps_own_offer() -> None:
    """The app brought to the front by its PID, then its own button - the
    label `ui.move_to_applications` gives it - else Return."""
    from polyglotic_desktop.ui.move_to_applications import move_button

    script = learner.press_move(4321)
    assert "first process whose unix id is 4321" in script
    assert "set frontmost of p to true" in script
    assert f'click button "{move_button()}"' in script
    assert "keystroke return" in script


PROMPT = (
    "“Polyglotic” is an app downloaded from the Internet. "
    "Are you sure you want to open it?"
)
PRIVATE = "/Users/example/private-key"


class Mac:
    """Only the OS boundaries of a double-click and the subsequent move."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.text: str | None = PROMPT
        self.buttons = ["Cancel", "Open"]
        self.clicks = 0
        self.launched = False
        self.started = False
        self.moved = False
        self.approved = False
        self.fault = ""
        monkeypatch.setenv("POLYGLOTIC_DEVELOPER_ID", "1")
        monkeypatch.setattr(learner, "sh", self.sh)
        monkeypatch.setattr(learner, "pids_of", self.pids)
        monkeypatch.setattr(learner, "_tail", self.tail)
        monkeypatch.setattr(
            learner,
            "there",
            lambda path: self.moved and Path("/Applications") in path.parents,
        )
        monkeypatch.setattr(learner.time, "sleep", lambda seconds: None)
        monkeypatch.setattr(learner.shutil, "rmtree", lambda *args, **kw: None)
        monkeypatch.setattr(Path, "home", lambda: Path("fake-home"))

    def pids(self, app: Path) -> list[int]:
        if self.started and self.fault == "crash":
            return []
        return [42] if self.launched and self.fault != "exit" else []

    def tail(self, log: Path, before: int) -> str:
        assert log.name == "polyglotic.log"
        if self.started and self.fault != "stalled":
            return PRIVATE + (
                " running" if self.fault == "no offer" else learner.OFFERED
            )
        return ""

    def sh(
        self, command: list[str], seconds: float = 120, **kw: str
    ) -> dict[str, object]:
        tool = command[0]
        if tool == "open":
            self.launched = True
            self.started = self.approved or self.fault == "immediate"
            return {"code": None, "out": "timed out after 25 s"}
        if tool == "pgrep":
            assert command[-1] == "CoreServicesUIAgent"
            return {"code": 0, "out": "31" if self.text else ""}
        if tool == "osascript" and "JavaScript" in command:
            script = kw["input"]
            assert "CoreServicesUIAgent" in script and "System Events" in script
            assert seconds <= 5
            if self.fault == "denied":
                return {"code": 1, "out": PRIVATE}
            if self.fault == "malformed":
                return {"code": 0, "out": PRIVATE}
            if ".click()" in script:
                assert 'if (label === "Open")' in script
                assert script.index("snapshot !==") < script.index(".click()")
                if self.fault == "changed":
                    return {"code": 1, "out": PRIVATE}
                self.clicks += 1
                self.started = True
                return {"code": 0, "out": "clicked"}
            return {
                "code": 0,
                "out": json.dumps(
                    {"texts": [self.text, PRIVATE], "buttons": self.buttons}
                ),
            }
        if tool == "log":
            assert "syspolicyd" in command[-1] and "--last" in command
            return {"code": 0, "out": (PRIVATE + " syspolicyd denied\n") * 200}
        if tool == "ps":
            where = str(Path("/Applications") / learner.APP_NAME)
            if self.fault == "no reopen" or (
                not self.moved and self.fault != "in place"
            ):
                where = "/AppTranslocation/" + PRIVATE
            return {"code": 0, "out": where}
        if tool == "osascript":
            assert "Move to Applications" in command[-1]
            self.moved = True
        elif tool == "xattr" and "-w" in command:
            assert command[-2].startswith("00c3;")
            self.approved = True
        elif tool == "xattr" and "-p" in command:
            assert self.moved
            return {"code": int(self.fault != "quarantined"), "out": PRIVATE}
        else:
            assert tool == "kill"
        return {"code": 0, "out": PRIVATE}

    def run(self) -> learner.Result:
        check = learner.Learner(Path("out"), None, None)
        check.unpacked = Path("Downloads/Polyglotic.app")
        check.opened_from_downloads()
        (result,) = check.results
        assert result.check == "opened_from_downloads"
        assert PRIVATE not in json.dumps(learner.report(check.results))
        return result


def test_developer_id_failure_records_open_diagnostics_and_syspolicyd_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mac = Mac(monkeypatch)
    mac.text = None
    result = mac.run()
    assert result.outcome == "fail"
    assert result.facts["open_first"] == "timeout"
    assert result.facts["held_first"] is True
    assert result.facts["gatekeeper_dialog_first"] is False
    assert result.facts["dialog_kind"] == "no_dialog"
    policy = json.dumps(result.facts["policy"])
    assert "denied" in policy and len(policy) <= 1500
    assert not mac.approved


def test_developer_id_ordinary_internet_download_prompt_clicks_open_and_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mac = Mac(monkeypatch)
    result = mac.run()
    assert result.outcome == "pass"
    assert result.facts["dialog_kind"] == "developer_id_confirm"
    assert result.facts["dialog_buttons"] == ["Cancel", "Open"]
    assert result.facts["gatekeeper_dialog_first"] is True
    assert mac.clicks == 1 and mac.moved and not mac.approved
    assert result.facts["quarantine_left"] is False
    assert result.facts["reopened"] is True


def test_signed_download_can_start_without_a_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mac = Mac(monkeypatch)
    mac.fault = "immediate"
    result = mac.run()
    assert result.outcome == "pass"
    assert result.facts["dialog_kind"] == "no_dialog"
    assert not mac.approved and not mac.clicks


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        *[
            (PROMPT + " " + reason, "gatekeeper_rejected")
            for reason in (
                "cannot be opened",
                "cannot be verified",
                "damaged",
                "Move to Trash",
            )
        ],
        (PROMPT.replace("Polyglotic", "Other Polyglotic"), "other_app_dialog"),
        ("Polyglotic wants to open a file", "unknown_dialog"),
        (None, "no_dialog"),
    ],
)
def test_developer_id_gatekeeper_rejection_or_unknown_dialog_fails_without_xattr_bypass(
    monkeypatch: pytest.MonkeyPatch, text: str | None, kind: str
) -> None:
    mac = Mac(monkeypatch)
    mac.text = text
    if kind == "unknown_dialog":
        mac.buttons.append(PRIVATE)
    if text is None:
        mac.fault = "exit"
    result = mac.run()
    assert result.outcome == "fail"
    assert mac.clicks == 0 and not mac.approved
    assert result.facts["dialog_kind"] == kind
    assert result.facts["held_first"] is (text is not None)
    assert "policy" in result.facts


@pytest.mark.parametrize(
    "fault",
    [
        "denied",
        "malformed",
        "changed",
        "no Open",
        "trash button",
        "stalled",
        "crash",
        "in place",
        "no offer",
        "quarantined",
        "no reopen",
    ],
)
def test_confirmation_cannot_replace_launch_and_move_checks(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    mac = Mac(monkeypatch)
    mac.fault = fault
    if fault == "no Open":
        mac.buttons = ["Open Anyway"]
    if fault == "trash button":
        mac.buttons.append("Move to Trash")
    result = mac.run()
    assert result.outcome == "fail"
    assert not mac.approved
    assert mac.clicks == int(
        fault not in {"denied", "malformed", "changed", "no Open", "trash button"}
    )
    assert mac.moved == (fault in {"quarantined", "no reopen"})
    if fault in {"crash", "stalled"}:
        assert result.facts["log_started"] is (fault == "crash")


def test_only_an_ad_hoc_build_retries_with_open_anyway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mac = Mac(monkeypatch)
    monkeypatch.delenv("POLYGLOTIC_DEVELOPER_ID")
    result = mac.run()
    assert mac.approved and not mac.clicks
    assert result.outcome == "pass"
    assert result.facts["gatekeeper_refused"] is True
