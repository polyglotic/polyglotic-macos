"""Pytest plugin that enforces in-memory I/O by default via a single audit hook.

Tests that intentionally exercise real filesystem I/O must either carry
`@pytest.mark.real_fs(reason="...")` with a non-empty reason or appear in the
frozen ratchet allowlist `tests/real_fs_allowlist.txt`.

Environment controls:
- `POLYGLOTIC_FS_GUARD=0`: explicit escape hatch disabling general enforcement (default ON).
- `POLYGLOTIC_FS_GUARD_RECORD=<file>`: record offending repo-relative test files
  instead of failing, for empirical allowlist generation.

`install_real_profile_guard` enforces unconditional in-process blocking of
writes to real learner `Polyglotic*` profile folders regardless of
`POLYGLOTIC_FS_GUARD`, `@pytest.mark.real_fs`, or session fixtures.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import unquote

import pytest

_F = TypeVar("_F", bound=Callable[..., Any])

_REPO_ROOT = Path(__file__).resolve().parents[1]
_REPO_PREFIX = str(_REPO_ROOT).replace("\\", "/").rstrip("/") + "/"
ALLOWLIST_PATH = _REPO_ROOT / "tests" / "real_fs_allowlist.txt"

_WRITE_FLAGS = (
    os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | getattr(os, "O_APPEND", 0)
)
_WRITE_MODES = frozenset("wax+")
_MUTATION_EVENTS = frozenset(
    {
        "os.mkdir",
        "os.rename",
        "os.remove",
        "os.rmdir",
        "os.link",
        "os.symlink",
        "os.truncate",
        "os.chmod",
        "os.utime",
        "os.chown",
        "shutil.copyfile",
    }
)
_SYSTEM_PREFIXES = ("/dev/", "/proc/", "/sys/", "//./")
_CASE_INSENSITIVE = sys.platform in ("win32", "darwin")
_REAL_PROFILE_SUBDIRS = (
    "AppData/Roaming",
    "AppData/Local",
    ".local/share",
    ".local/state",
    ".config",
    ".cache",
    "Library/Application Support",
    "Library/Caches",
    "Library/Preferences",
)
_HARNESS_MARKERS = (
    "/_pytest/",
    "/pluggy/",
    "/importlib/",
    "/coverage/",
    "/hypothesis/",
    "faulthandler_kept.py",
    "windows_left.py",
    "windows_exit.py",
)
_WRAPPER_BASENAMES = frozenset(
    {
        "pytest_fs_guard.py",
        "pathlib.py",
        "shutil.py",
        "tempfile.py",
        "posixpath.py",
        "ntpath.py",
        "genericpath.py",
        "io.py",
        "codecs.py",
        "threading.py",
        "contextlib.py",
    }
)

_lock = threading.Lock()
_hook_installed = False
_active = False
_current_file = ""
_current_nodeid = ""
_exempt = False
_record_path: Path | None = None
_allowlist: frozenset[str] = frozenset()
_allowed_prefixes: tuple[str, ...] = ()
_allowed_exact: frozenset[str] = frozenset()
_real_profile_bases: tuple[str, ...] = ()
_violations: list[str] = []
_recorded: set[str] = set()


def load_allowlist(path: Path = ALLOWLIST_PATH) -> list[str]:
    """Return non-empty, non-comment repo-relative entries from the ratchet file."""
    if not path.is_file():
        return []
    entries: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            entries.append(line)
    return entries


def _norm(value: object) -> str | None:
    if isinstance(value, int) or value is None:
        return None
    if isinstance(value, bytes):
        try:
            text = os.fsdecode(value)
        except Exception:  # noqa: BLE001
            return None
    elif isinstance(value, str):
        text = value
    elif isinstance(value, os.PathLike):
        raw = os.fspath(value)
        text = os.fsdecode(raw) if isinstance(raw, bytes) else raw
    else:
        return None
    return text.replace("\\", "/")


def _is_allowed_sqlite(target: str) -> bool:
    if target == ":memory:":
        return True
    if not target.startswith("file:"):
        return False
    _, sep, tail = target.split("#", 1)[0].partition("?")
    if not sep:
        return False
    # SQLite applies duplicate URI query parameters last-value-wins and
    # percent-decodes keys/values without treating '+' as a space.
    params: dict[str, str] = {}
    for part in tail.split("&"):
        if "=" in part:
            key, value = part.split("=", 1)
            params[unquote(key)] = unquote(value)
    return (
        params.get("vfs") == "memdb"
        or params.get("mode") == "memory"
        or params.get("mode") == "ro"
    )


def _is_allowed_path(path: str) -> bool:
    if not path or path.lower() == "nul":
        return True
    if path in _allowed_exact:
        return True
    for prefix in _SYSTEM_PREFIXES:
        if path.startswith(prefix):
            return True
    for prefix in _allowed_prefixes:
        if path.startswith(prefix):
            return True
    return (
        path.endswith(
            (
                ".pyc",
                ".pyo",
                ".qm",
                "build/faulthandler.log",
                "/__pycache__",
                "/.pytest_cache",
            )
        )
        or "/__pycache__/" in path
        or "/.pytest_cache/" in path
        or "/fontconfig/" in path
        or "/.cache/fontconfig" in path
    )


def _is_writable_open(mode: object, flags: object) -> bool:
    if isinstance(mode, str):
        if any(ch in _WRITE_MODES for ch in mode):
            return True
        return isinstance(flags, int) and bool(flags & _WRITE_FLAGS)
    if isinstance(flags, int):
        return bool(flags & _WRITE_FLAGS)
    return False


def _from_harness_frame() -> bool:
    frame: Any = sys._getframe(2).f_back
    while frame is not None:
        filename = frame.f_code.co_filename.replace("\\", "/")
        basename = filename.rsplit("/", 1)[-1]
        if basename in _WRAPPER_BASENAMES or filename.startswith("<"):
            frame = frame.f_back
            continue
        for marker in _HARNESS_MARKERS:
            if marker in filename:
                return True
        # Cached Qt checkbox SVG temp directory created once per process in ui_next/kit/style.py.
        return (
            filename.endswith("ui_next/kit/style.py") and frame.f_code.co_name == "tick"
        )
    return False


def _record_violation(detail: str) -> None:
    if _from_harness_frame():
        return
    with _lock:
        if _record_path is not None:
            if _current_file:
                _recorded.add(_current_file)
            return
        if len(_violations) < 10:
            _violations.append(detail)


def _profile_base_prefixes(real_profile: Mapping[str, str | None]) -> tuple[str, ...]:
    candidates = [
        value
        for key, value in real_profile.items()
        if value and key not in ("HOME", "USERPROFILE")
    ]
    home_text = real_profile.get("USERPROFILE") or real_profile.get("HOME")
    if home_text:
        home = Path(home_text)
        candidates.extend(str(home / sub) for sub in _REAL_PROFILE_SUBDIRS)
    prefixes: set[str] = set()
    for candidate in candidates:
        try:
            resolved = os.path.realpath(candidate).replace("\\", "/").rstrip("/") + "/"
        except (OSError, ValueError):
            continue
        prefixes.add(resolved.casefold() if _CASE_INSENSITIVE else resolved)
    return tuple(sorted(prefixes))


def _sqlite_fs_path(target: str) -> str:
    if not target.startswith("file:"):
        return target
    path = target[5:].split("#", 1)[0].split("?", 1)[0]
    if path.startswith("//localhost/"):
        path = path[len("//localhost") :]
    elif path.startswith("//"):
        path = path[2:]
    path = unquote(path)
    if (
        sys.platform == "win32"
        and len(path) >= 3
        and path[0] == "/"
        and path[2] == ":"
        and path[1].isalpha()
    ):
        path = path[1:]
    return path


def _is_real_profile_polyglotic_path(raw: str) -> bool:
    if (
        not _real_profile_bases
        or not raw
        or raw.lower() == "nul"
        or raw.startswith(_SYSTEM_PREFIXES)
    ):
        return False
    try:
        resolved = os.path.realpath(raw).replace("\\", "/")
    except (OSError, ValueError):
        return False
    cmp_path = resolved.casefold() if _CASE_INSENSITIVE else resolved
    for base in _real_profile_bases:
        if cmp_path.startswith(base):
            first = cmp_path[len(base) :].split("/", 1)[0]
            if first.casefold().startswith("polyglotic"):
                return True
    return False


def _block_real_profile(event: str, args: tuple[Any, ...]) -> None:
    paths: list[str] = []
    if event == "open":
        if len(args) >= 3 and _is_writable_open(args[1], args[2]):
            path = _norm(args[0])
            if path is not None:
                paths.append(path)
    elif event == "sqlite3.connect":
        if args:
            target = _norm(args[0])
            if target is not None and not _is_allowed_sqlite(target):
                paths.append(_sqlite_fs_path(target))
    elif event in _MUTATION_EVENTS and args:
        if event in ("shutil.copyfile", "os.symlink"):
            selected = args[1:2]
        elif event in ("os.rename", "os.link"):
            selected = args[:2]
        else:
            selected = args[:1]
        for arg in selected:
            path = _norm(arg)
            if path is not None:
                paths.append(path)
    for path in paths:
        if _is_real_profile_polyglotic_path(path):
            raise PermissionError(
                f"Blocked write to real learner Polyglotic folder ({event}): {path}"
            )


def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if _real_profile_bases:
        _block_real_profile(event, args)
    if not _active or _exempt:
        return
    if event == "open":
        if len(args) < 3:
            return
        path_raw, mode, flags = args[0], args[1], args[2]
        if not _is_writable_open(mode, flags):
            return
        path = _norm(path_raw)
        if path is None or _is_allowed_path(path):
            return
        _record_violation(f"open({path!r}, mode={mode!r})")
    elif event == "sqlite3.connect":
        if not args:
            return
        target = _norm(args[0])
        if target is None or _is_allowed_sqlite(target):
            return
        if _is_allowed_path(target):
            return
        _record_violation(f"sqlite3.connect({target!r})")
    elif event in _MUTATION_EVENTS:
        if not args:
            return
        paths = [_norm(arg) for arg in args[:2]]
        checked = [p for p in paths if p is not None and not _is_allowed_path(p)]
        if not checked:
            return
        _record_violation(f"{event}({', '.join(repr(p) for p in checked)})")


def _install_hook() -> None:
    global _hook_installed
    if not _hook_installed:
        sys.addaudithook(_audit_hook)
        _hook_installed = True


def install_real_profile_guard(real_profile: Mapping[str, str | None]) -> None:
    """Block in-process writes to real learner `Polyglotic*` profile folders."""
    global _real_profile_bases
    _real_profile_bases = _profile_base_prefixes(real_profile)
    _install_hook()


def _repo_relative(item: pytest.Item) -> str:
    full = str(item.path).replace("\\", "/")
    if full.startswith(_REPO_PREFIX):
        return full[len(_REPO_PREFIX) :]
    return full


def real_fs_session(*, reason: str) -> Callable[[_F], _F]:
    """Allow an immutable session-scoped fixture to write its shared seed once."""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("real_fs_session requires a non-empty reason=... string")

    def mark(func: _F) -> _F:
        func._real_fs_session_reason = reason  # type: ignore[attr-defined]
        return func

    return mark


def _real_fs_reason(item: pytest.Item) -> tuple[bool, str | None]:
    """Return `(has_marker, error_message_if_invalid)`."""
    marker = item.get_closest_marker("real_fs")
    if marker is None:
        return False, None
    reason = marker.kwargs.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        return True, (
            f"{item.nodeid}: @pytest.mark.real_fs requires a non-empty reason=... string"
        )
    return True, None


def _configure_allowed_paths(config: pytest.Config) -> None:
    global _allowed_exact, _allowed_prefixes
    exact: set[str] = set()
    prefixes: list[str] = []
    for env_key in ("CI_METRICS_PATH",):
        raw = os.environ.get(env_key)
        if raw:
            norm = raw.replace("\\", "/")
            exact.add(norm)
            exact.add(norm + ".syncs")
    for env_key in ("POLYGLOTIC_TIMING_RECORD",):
        raw = os.environ.get(env_key)
        if raw:
            prefixes.append(raw.replace("\\", "/"))
    xmlpath = getattr(config.option, "xmlpath", None)
    if xmlpath:
        exact.add(str(xmlpath).replace("\\", "/"))
    cache_dir = config.cache._cachedir if getattr(config, "cache", None) else None
    if cache_dir is not None:
        prefixes.append(str(cache_dir).replace("\\", "/"))
    if _record_path is not None:
        exact.add(str(_record_path).replace("\\", "/"))
    _allowed_exact = frozenset(exact)
    _allowed_prefixes = tuple(prefixes)


def pytest_configure(config: pytest.Config) -> None:
    global _allowlist, _record_path
    if os.environ.get("POLYGLOTIC_FS_GUARD", "1") == "0":
        return
    record = os.environ.get("POLYGLOTIC_FS_GUARD_RECORD")
    _record_path = Path(record) if record else None
    _allowlist = (
        frozenset() if _record_path is not None else frozenset(load_allowlist())
    )
    _configure_allowed_paths(config)
    _install_hook()


def _exit_item(phase: str) -> None:
    global _active, _exempt
    _active = False
    with _lock:
        found = list(_violations)
        _violations.clear()
    _exempt = False
    if found and _record_path is None:
        joined = "\n  ".join(found)
        pytest.fail(
            f"Unexpected real filesystem I/O during {phase} of {_current_nodeid}:\n"
            f"  {joined}\n"
            "Keep test data in memory (:memory: / file:...?vfs=memdb / BytesIO), or mark "
            'the test with @pytest.mark.real_fs(reason="...").',
            pytrace=False,
        )


def _enabled() -> bool:
    return _hook_installed and os.environ.get("POLYGLOTIC_FS_GUARD", "1") != "0"


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(
    fixturedef: pytest.FixtureDef[Any], request: pytest.FixtureRequest
) -> Any:
    _ = request
    reason = getattr(fixturedef.func, "_real_fs_session_reason", None)
    if not _enabled() or reason is None:
        return (yield)
    if fixturedef.scope != "session":
        pytest.fail(
            f"{fixturedef.argname}: real_fs_session is only allowed on scope='session' fixtures",
            pytrace=False,
        )
    if not isinstance(reason, str) or not reason.strip():
        pytest.fail(
            f"{fixturedef.argname}: real_fs_session requires a non-empty reason=... string",
            pytrace=False,
        )
    global _exempt
    was_exempt = _exempt
    _exempt = True
    try:
        return (yield)
    finally:
        _exempt = was_exempt


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item: pytest.Item) -> Any:
    if not _enabled():
        return (yield)
    has_marker, error = _real_fs_reason(item)
    if error is not None:
        pytest.fail(error, pytrace=False)
    _current_file_rel = _repo_relative(item)
    global _active, _current_file, _current_nodeid, _exempt
    with _lock:
        _violations.clear()
    _current_file = _current_file_rel
    _current_nodeid = item.nodeid
    _exempt = has_marker or (_current_file_rel in _allowlist)
    _active = True
    try:
        result = yield
    except BaseException:
        _active = False
        _exempt = False
        with _lock:
            _violations.clear()
        raise
    _exit_item("setup")
    return result


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Any:
    if not _enabled():
        return (yield)
    has_marker, _ = _real_fs_reason(item)
    rel = _repo_relative(item)
    global _active, _current_file, _current_nodeid, _exempt
    with _lock:
        _violations.clear()
    _current_file = rel
    _current_nodeid = item.nodeid
    _exempt = has_marker or (rel in _allowlist)
    _active = True
    try:
        result = yield
    except BaseException:
        _active = False
        _exempt = False
        with _lock:
            _violations.clear()
        raise
    _exit_item("call")
    return result


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Any:
    if not _enabled():
        return (yield)
    has_marker, _ = _real_fs_reason(item)
    rel = _repo_relative(item)
    global _active, _current_file, _current_nodeid, _exempt
    with _lock:
        _violations.clear()
    _current_file = rel
    _current_nodeid = item.nodeid
    _exempt = has_marker or (rel in _allowlist)
    _active = True
    try:
        result = yield
    except BaseException:
        _active = False
        _exempt = False
        with _lock:
            _violations.clear()
        raise
    _exit_item("teardown")
    return result


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    global _active
    _active = False
    _ = session, exitstatus
    if _record_path is None or not _recorded:
        return
    _record_path.parent.mkdir(parents=True, exist_ok=True)
    payload = "".join(f"{name}\n" for name in sorted(_recorded)).encode("utf-8")
    with _record_path.open("a+b", buffering=0) as stream:
        if sys.platform == "linux":
            import fcntl

            fcntl.flock(stream, fcntl.LOCK_EX)
        stream.write(payload)
