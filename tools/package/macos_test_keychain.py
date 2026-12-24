"""Run hosted Mac tests with a disposable, unlocked default keychain."""

import json
import os
import secrets
import shlex
import subprocess
import sys
from pathlib import Path

from tools.macos_ui_lab import hosted_mac

STATE_FILE = "polyglotic-test-keychain-state.json"
KEYCHAIN_FILE = "polyglotic-test.keychain-db"
DEFAULT = ("default-keychain", "-d", "user")
SEARCH = ("list-keychains", "-d", "user")


def _security(*args: str) -> str:
    try:
        result = subprocess.run(
            ["/usr/bin/security", *args],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"security {args[0]} timed out") from None
    if result.returncode:
        raise RuntimeError(f"security {args[0]} exited {result.returncode}")
    return result.stdout


def _restore(folder: Path) -> None:
    state_file = folder / STATE_FILE
    if not state_file.exists():
        return
    default, search = json.loads(state_file.read_text(encoding="utf-8"))
    _security(*DEFAULT, "-s", *default)
    _security(*SEARCH, "-s", *search)
    keychain = folder / KEYCHAIN_FILE
    if keychain.exists():
        _security("delete-keychain", str(keychain))
    state_file.unlink()


def _run_tests(folder: Path, args: list[str]) -> int:
    keychain = str(folder / KEYCHAIN_FILE)
    default = shlex.split(_security(*DEFAULT))
    search = shlex.split(_security(*SEARCH))
    with (folder / STATE_FILE).open("x", encoding="utf-8") as state:
        json.dump([default, search], state)
    try:
        password = secrets.token_hex(24)
        _security("create-keychain", "-p", password, keychain)
        _security("unlock-keychain", "-p", password, keychain)
        _security("set-keychain-settings", keychain)
        _security(*SEARCH, "-s", keychain)
        _security(*DEFAULT, "-s", keychain)
        env = {**os.environ, "POLYGLOTIC_MACOS_TEST_KEYCHAIN_HOME": str(Path.home())}
        if args[:1] == ["--shard"]:
            from tools.package.macos_pytest import run

            return run(args[1:], env)
        tests = subprocess.run(
            [sys.executable, "-m", "pytest", *args], check=False, env=env
        )
        return tests.returncode
    finally:
        _restore(folder)


def main(args: list[str]) -> int:
    if not hosted_mac():
        raise RuntimeError("The test keychain requires a disposable hosted Mac runner")
    folder = Path(os.environ["RUNNER_TEMP"])
    if args == ["--restore"]:
        _restore(folder)
        return 0
    return _run_tests(folder, args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
