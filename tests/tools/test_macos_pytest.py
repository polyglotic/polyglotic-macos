"""Exercise the hosted wrapper with real child pytest sessions and a fake keychain."""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

ROOT = Path(__file__).resolve().parents[2]
ARGS = shlex.split(
    "-v --tb=short -p no:cacheprovider -o faulthandler_timeout=120 "
    '-o faulthandler_exit_on_timeout=true -m "not timing"'
)
FIRST = "tests/ui_next/test_recording_playback_everywhere.py"
SECOND = "tests/test_captions.py"
NATIVE = "tests/test_macos_adapters.py"

# Keep the host and security doubles inside the disposable wrapper process.
# An audit hook can deny a real spawn without replacing the process runner.
HOST = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from tools.package import macos_test_keychain as wrapper

def security(command, *args):
    if command == "create-keychain":
        Path(args[-1]).touch()
    if command in ("default-keychain", "list-keychains"):
        if "-s" not in args:
            return "original"
        if args[-1] == "original":
            with open("events", "a") as f:
                print(command, file=f)
    if command == "delete-keychain":
        Path(args[-1]).unlink()
        with open("events", "a") as f:
            print("deleted", file=f)
    return ""

def deny(event, args):
    if event == "subprocess.Popen" and "tests/test_captions.py" in args[1]:
        raise OSError("spawn denied")

if os.getenv("DENY_START"):
    sys.addaudithook(deny)
with patch.object(wrapper, "hosted_mac", return_value=True), patch.object(
    wrapper, "_security", security
):
    raise SystemExit(wrapper.main(sys.argv[1:]))
"""


def _write(root: Path, name: str, source: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dedent(source), encoding="utf-8")


def _run(
    root: Path, *, serial: bool = False, deny: bool = False
) -> subprocess.CompletedProcess[str]:
    # Use real files for discovery, cross-process rendezvous and cleanup.
    _write(
        root,
        "pytest.ini",
        "[pytest]\ntestpaths = tests\naddopts = --import-mode=importlib --strict-markers\nmarkers = timing\n",
    )
    env = dict(
        os.environ,
        RUNNER_TEMP=str(root),
        PYTHONPATH=str(ROOT),
        GITHUB_STEP_SUMMARY=str(root / "summary"),
        PYTEST_ADDOPTS="",
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
    )
    if deny:
        env["DENY_START"] = "1"
    return subprocess.run(
        [sys.executable, "-c", HOST, *([] if serial else ["--shard"]), *ARGS],
        cwd=root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=60,
        check=False,
    )


def test_mac_pytest_shards_preserve_serial_collection(tmp_path: Path) -> None:
    runs = []
    for serial in (True, False):
        root = tmp_path / ("serial" if serial else "parallel")
        _write(
            root,
            "conftest.py",
            """
            import json, os
            def pytest_runtest_logreport(report):
                if report.when == "call" or report.skipped:
                    with open(f"{os.getpid()}.nodes", "a") as f:
                        print(json.dumps([report.nodeid, report.outcome,
                                          hasattr(report, "wasxfail")]), file=f)
        """,
        )
        _write(
            root,
            SECOND,
            """
            import pytest
            @pytest.mark.parametrize("x", [1, pytest.param(2, marks=pytest.mark.timing), 3])
            def test_case(x):
                assert x != 2
            @pytest.mark.skip(reason="skip")
            def test_skip(): pass
        """,
        )
        _write(
            root,
            "tests/ui_next/test_flow.py",
            """
            import pytest
            @pytest.mark.xfail(strict=True)
            def test_expected(): assert False
        """,
        )
        _write(root, "tests/new/nested/test_captions.py", "def test_new(): pass")
        result = _run(root, serial=serial)
        assert result.returncode == 0, result.stdout
        nodes = sorted(
            json.loads(line)
            for path in root.glob("*.nodes")
            for line in path.read_text().splitlines()
        )
        assert len({node[0] for node in nodes}) == len(nodes) == 5
        runs.append(nodes)
    assert runs[0] == runs[1]
    workflow = ROOT / ".github/workflows/macos.yml"
    if workflow.exists():
        command = next(
            line
            for line in workflow.read_text(encoding="utf-8").splitlines()
            if " -m tools.package.macos_test_keychain " in line
        )
        assert shlex.split(command.split("macos_test_keychain ")[1]) == [
            "--shard",
            *ARGS,
        ]


def test_mac_pytest_isolates_native_tests_and_worker_outputs(tmp_path: Path) -> None:
    protected = (
        NATIVE,
        "tests/test_macos_capture.py",
        "tests/ui_next/test_session_page_focus.py",
        "tests/tools/test_macos_window_qa.py",
        "tests/tools/test_macos_settings_sweep.py",
        "tests/ui_next/test_new.py",
    )
    for name in protected:
        _write(
            tmp_path,
            name,
            """
            from pathlib import Path
            def test_exclusive():
                assert not Path("started").exists()
                with open("protected", "a") as f:
                    print(__file__, file=f)
        """,
        )
    for name, own, other in ((FIRST, "a", "b"), (SECOND, "b", "a")):
        _write(
            tmp_path,
            name,
            f"""
            import json, os, tempfile, time
            from pathlib import Path
            def test_independent(pytestconfig, tmp_path_factory):
                assert len(Path("protected").read_text().splitlines()) == {len(protected)}
                Path("started").touch()
                outputs = [str(tmp_path_factory.getbasetemp()), tempfile.gettempdir(),
                           str(pytestconfig.getoption("ci_batch")), os.environ["GITHUB_STEP_SUMMARY"]]
                Path("{own}").write_text(json.dumps(outputs))
                for _ in range(500):
                    if Path("{other}").exists():
                        break
                    time.sleep(0.01)
                else:
                    assert False, "workers did not overlap"
                with open(outputs[-1], "a") as f:
                    print("{own}", file=f)
        """,
        )
    result = _run(tmp_path)
    assert result.returncode == 0, result.stdout
    a, b = (json.loads((tmp_path / name).read_text()) for name in "ab")
    assert set(a).isdisjoint(b)
    assert sorted((tmp_path / "summary").read_text().splitlines()) == ["a", "b"]


def test_mac_pytest_waits_before_keychain_restore_and_fails_closed(
    tmp_path: Path,
) -> None:
    for fault, diagnostic in (
        ("failure", "worker failed"),
        ("missing", "missing pytest results"),
        ("partial", "test_vanished"),
        ("start", "spawn denied"),
        ("collection", "bad collection"),
    ):
        root = tmp_path / fault
        _write(root, NATIVE, "def test_protected(): pass")
        if fault == "partial":
            _write(
                root,
                "conftest.py",
                """
                def pytest_collection_modifyitems(config, items):
                    if "tests/test_captions.py" in config.args:
                        items[:] = [i for i in items if i.name != "test_vanished"]
            """,
            )
        _write(
            root,
            FIRST,
            """
            import atexit, os, time
            from pathlib import Path
            def test_first(pytestconfig):
                assert pytestconfig.getini("faulthandler_timeout") == 120
                assert pytestconfig.getini("faulthandler_exit_on_timeout")
                assert pytestconfig.option.verbose and pytestconfig.option.tbstyle == "short"
                assert not hasattr(pytestconfig, "cache")
                if Path.cwd().name == "start":
                    time.sleep(0.2)
                    with open("events", "a") as f:
                        print("finished", file=f)
                    return
                if Path.cwd().name == "missing":
                    os._exit(0)
                if Path.cwd().name == "partial":
                    return
                atexit.register(Path("exited").touch)
                assert False, "worker failed"
        """,
        )
        _write(
            root,
            SECOND,
            """
            import time
            from pathlib import Path
            if Path.cwd().name == "collection":
                raise ValueError("bad collection")
            def test_vanished(): pass
            def test_last():
                if Path.cwd().name == "failure":
                    for _ in range(500):
                        if Path("exited").exists():
                            break
                        time.sleep(0.01)
                    else:
                        assert False, "first child never exited"
                    with open("events", "a") as f:
                        print("finished", file=f)
        """,
        )
        result = _run(root, deny=fault == "start")
        assert result.returncode != 0 and diagnostic in result.stdout, result.stdout
        finished = ["finished"] if fault in ("failure", "start") else []
        assert (root / "events").read_text().splitlines() == [
            *finished,
            "default-keychain",
            "list-keychains",
            "deleted",
        ]
        assert not list(root.glob("polyglotic-test*"))
