"""Run the last release's own settings code from git in its own process.

Extracts `src/polyglotic_desktop` at `LAST_RELEASE_REF` (the newest row of
`RELEASE_WRITERS`) via `git archive` and executes that release's `AppSettings`
and `use_presets` readers/writers in an isolated child Python process. A
checkout without that history (a public snapshot) archives the row's public
alias instead, once its desktop tree matches the row's; `provision` fetches
missing aliases. This proves that:
1. the last release rejects no existing key written by the candidate build;
2. every choice the last release can hold comes back unchanged; and
3. saving an unrelated change in the last release leaves every candidate choice
   and foreign/future key intact when the candidate reopens the file.
"""

import io
import json
import os
import re
import secrets
import subprocess
import sys
import tarfile
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from polyglotic_desktop.ui.settings import RETIRED, saved_file
from tools.release_src_cache import (
    RELEASE_SRC_CACHE_ENV,
    rmtree_writable,
)
from tools.settings_corpus.corpus import resolve_stored

REPO_ROOT = Path(__file__).resolve().parents[2]
PUBLIC_REMOTE = "https://github.com/polyglotic/polyglotic-macos.git"
"""The public macOS snapshots contain the shipped writers in their main history."""
PROVISION_COMMAND = "python -m tools.settings_corpus provision"


@dataclass(frozen=True, slots=True)
class ReleaseWriter:
    """A shipped release whose own code must reopen today's files.

    `commit` is the release on main; `tree` is its `src/polyglotic_desktop`
    tree; `alias` is a public commit with that same tree (or None when there
    is none yet, in which case only a checkout with main's history has it).
    """

    version: str
    commit: str
    tree: str
    alias: str | None


RELEASE_WRITERS: dict[str, ReleaseWriter] = {
    writer.version: writer
    for writer in (
        # 0.1.12 (#1205): the reader with a planted hotkey fault and the
        # across-versions rollback test are about.
        ReleaseWriter(
            "0.1.12",
            "c51062c4a82cf91a3aef4edfff254cf4bb1d9d54",
            "46e27a9df3762565294e4a058181f0352e2e8d24",
            "fb1187fdac637b917ed8e080a0d83dde28a3f611",
        ),
        ReleaseWriter(  # 0.1.14 (#1332)
            "0.1.14",
            "4155a70ead4c0dcf4c863fdd2fbb72402b52f36d",
            "313d1f47e62e927f628116f44e0014501868bb56",
            "7f07a3b5550d85a7ed899f158784b317fbb49c99",
        ),
        ReleaseWriter(  # 0.1.15 (notes cut, #1498)
            "0.1.15",
            "279ea9b2c21ba117a999dbb6bbc562594dbd3253",
            "95f9d30750e66d614f496474fe3a1fc66d96caea",
            "dc5f9045afdd0cd88759f2936b34fb695c70787e",
        ),
        # 0.1.17 also covers 0.1.16 (#1524). All 43 modules loaded by the
        # settings round trip are byte-identical across these two releases.
        ReleaseWriter(  # 0.1.17 (notes cut, #1791)
            "0.1.17",
            "089a111768ac6dc7285d6d475edbf609d699521f",
            "5d8ba3b4d82e7d49d9cbd922dace9a22c00ec33f",
            "709b4d5d90cc7efad55aec319c49028ab7b372aa",
        ),
        ReleaseWriter(  # 0.2.0 (notes cut): the tried commit; the cut adds only notes
            "0.2.0",
            "95c6004d5783fe480efb022302c0e8ffa832bed9",
            "941d74659a2501be363e8056544d4f44e8f92385",
            "70969a65f2371a941ee0dfb52afc02a08bcdc8b3",
        ),
        ReleaseWriter(  # 0.2.1: the History fix; later commits add only tests and notes
            "0.2.1",
            "3f970516f988a5ca1fa0be2ece7c813e8f91c1cd",
            "82525afc95c9f2e156d9968eabe3d399fca98abe",
            "d8423cc5b47536d15df8b528e978387db42e193b",
        ),
    )
}
"""Distinct release writers and their tree-verified macOS snapshot aliases."""


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


LAST_RELEASE = max(RELEASE_WRITERS, key=_version_key)
"""The newest release: the build a rollback republishes."""
LAST_RELEASE_REF = RELEASE_WRITERS[LAST_RELEASE].commit

_NOTES_RELEASE = re.compile(
    r"^## (\d+\.\d+\.\d+) - \d{4}-\d{2}-\d{2}\s*$", re.MULTILINE
)


def newest_release_writer(
    notes: Path, writers: Mapping[str, ReleaseWriter] | None = None
) -> ReleaseWriter:
    """The writer for the newest `## 0.1.N - date` release heading in `notes`."""
    table = RELEASE_WRITERS if writers is None else writers
    found = _NOTES_RELEASE.search(notes.read_text(encoding="utf-8"))
    if found is None:
        raise LookupError(f"{notes} has no '## 0.1.N - date' release heading")
    version = found.group(1)
    if version not in table:
        raise LookupError(
            f"release {version} (newest in {notes.name}) has no row in "
            "RELEASE_WRITERS: add its commit, src/polyglotic_desktop tree and "
            "public alias"
        )
    return table[version]


def release_writer_required() -> bool:
    """On CI a writer that can't be loaded fails the test instead of skipping."""
    return os.environ.get("CI", "").strip().lower() not in {"", "0", "false", "no"}


class ReleaseSourceUnavailable(RuntimeError):
    """Raised when a release writer cannot be extracted from git."""


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=repo_root, capture_output=True, text=True, check=False
    )


def _has_commit(repo_root: Path, ref: str) -> bool:
    try:
        found = _git(repo_root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    except OSError:
        return False
    return found.returncode == 0


def _writer_for(ref: str, writers: Mapping[str, ReleaseWriter]) -> ReleaseWriter | None:
    for writer in writers.values():
        if len(ref) >= 7 and writer.commit.startswith(ref):
            return writer
    return None


def _verified_alias(writer: ReleaseWriter, repo_root: Path) -> str:
    """Return the writer's alias once its desktop tree is the writer's tree."""
    if writer.alias is None:
        raise ReleaseSourceUnavailable(
            f"No snapshot alias for {writer.version}. "
            f"Use a checkout with history containing {writer.commit}."
        )
    try:
        shown = _git(repo_root, "rev-parse", f"{writer.alias}:src/polyglotic_desktop")
    except OSError as exc:
        raise ReleaseSourceUnavailable(f"git is missing: {exc}") from exc
    if shown.returncode:
        raise ReleaseSourceUnavailable(
            f"cannot load {writer.version} ({writer.commit[:12]}): public snapshot "
            f"{writer.alias[:12]} is unavailable; run `{PROVISION_COMMAND}`"
        )
    actual = shown.stdout.strip()
    if actual != writer.tree:
        raise ReleaseSourceUnavailable(
            f"cannot load {writer.version}: public snapshot {writer.alias[:12]} has "
            f"desktop tree {actual}, expected {writer.tree}"
        )
    return writer.alias


def _fetched_from_origin(
    writer: ReleaseWriter, repo_root: Path, depth: Sequence[str]
) -> bool:
    """Try the original commit first. A shallow checkout without access
    to origin can still use a verified snapshot."""
    if _git(repo_root, "remote", "get-url", "origin").returncode:
        return False
    _git(
        repo_root,
        "fetch",
        "--no-tags",
        "--no-write-fetch-head",
        *depth,
        "origin",
        writer.commit,
    )
    return _has_commit(repo_root, writer.commit)


def provision_release_writers(
    remote: str = PUBLIC_REMOTE,
    *,
    repo_root: Path = REPO_ROOT,
    writers: Mapping[str, ReleaseWriter] | None = None,
) -> tuple[str, ...]:
    """Use local originals or verified aliases before trying either remote.

    A complete Desktop checkout returns (). A full macOS snapshot verifies
    its aliases offline. Only missing writers need a fetch from `origin`
    or, if unavailable there, the public snapshot repository. Each
    fetch writes neither a ref nor `FETCH_HEAD`; it only makes the writer
    objects available to `extract_release_src`. Raises
    `ReleaseSourceUnavailable` naming the first writer that fails.
    """
    table = RELEASE_WRITERS if writers is None else writers
    shallow = _git(repo_root, "rev-parse", "--is-shallow-repository")
    depth = ["--depth=1"] if shallow.stdout.strip() == "true" else []
    provisioned: list[str] = []
    for writer in table.values():
        if _has_commit(repo_root, writer.commit):
            continue
        local_alias = writer.alias is not None and _has_commit(repo_root, writer.alias)
        if not local_alias and _fetched_from_origin(writer, repo_root, depth):
            continue
        if writer.alias is not None and not local_alias:
            fetched = _git(
                repo_root,
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                *depth,
                remote,
                writer.alias,
            )
            if fetched.returncode:
                raise ReleaseSourceUnavailable(
                    f"cannot provision {writer.version}: fetching public snapshot "
                    f"{writer.alias[:12]} from {remote} failed: "
                    f"{fetched.stderr.strip()[:200]}"
                )
        provisioned.append(_verified_alias(writer, repo_root))
    return tuple(provisioned)


@dataclass(frozen=True, slots=True)
class ReopenOutcome:
    """Result of reopening and saving one settings document in the last release."""

    name: str
    rejected: dict[str, Any]
    reopened: dict[str, Any]
    saved: dict[str, Any]
    unknown_keys: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RoundTripFailure:
    """One failure found when checking candidate -> last release -> candidate."""

    name: str
    reason: str
    details: dict[str, Any]


def _shared_cache_root(repo_root: Path) -> Path | None:
    """Share extracted release sources only for the real repository checkout."""
    if repo_root.resolve() != REPO_ROOT.resolve():
        return None
    configured = os.environ.get(RELEASE_SRC_CACHE_ENV, "").strip()
    return Path(configured).resolve() if configured else None


def _resolve_archive_ref(
    ref: str,
    repo_root: Path,
    writers: Mapping[str, ReleaseWriter] | None,
) -> str:
    if _has_commit(repo_root, ref):
        return ref
    writer = _writer_for(ref, RELEASE_WRITERS if writers is None else writers)
    if writer is None:
        raise ReleaseSourceUnavailable(
            f"cannot load {ref} from git (git missing or shallow/snapshot "
            f"checkout) and it is no row of RELEASE_WRITERS"
        )
    return _verified_alias(writer, repo_root)


def _desktop_tree_sha(repo_root: Path, archive_ref: str, ref: str) -> str:
    try:
        shown = _git(
            repo_root, "rev-parse", "--verify", f"{archive_ref}:src/polyglotic_desktop"
        )
    except OSError as exc:
        raise ReleaseSourceUnavailable(f"git is missing: {exc}") from exc
    if shown.returncode:
        raise ReleaseSourceUnavailable(
            f"cannot archive {archive_ref} for {ref}: "
            f"{shown.stderr.strip()}; run `{PROVISION_COMMAND}`"
        )
    return shown.stdout.strip()


def _archive_desktop_py(repo_root: Path, archive_ref: str, ref: str) -> bytes:
    try:
        archived = subprocess.run(
            [
                "git",
                "archive",
                "--format=tar",
                archive_ref,
                "--",
                ":(glob)src/polyglotic_desktop/**/*.py",
            ],
            cwd=repo_root,
            capture_output=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ReleaseSourceUnavailable(
            f"cannot archive {archive_ref} for {ref}: {exc}; run `{PROVISION_COMMAND}`"
        ) from exc
    return archived.stdout


def _extract_python_members(
    archive_bytes: bytes, dest: Path, *, archive_ref: str, ref: str
) -> Path:
    with tarfile.open(fileobj=io.BytesIO(archive_bytes)) as archive:
        # Filter in addition to the git-archive glob so non-.py or special files
        # from any source never land in the extracted tree.
        members = [
            member
            for member in archive.getmembers()
            if member.isreg()
            and member.name.startswith("src/polyglotic_desktop/")
            and member.name.endswith(".py")
        ]
        if not any(
            member.name == "src/polyglotic_desktop/__init__.py" for member in members
        ):
            raise ReleaseSourceUnavailable(
                f"cannot archive {archive_ref} for {ref}: "
                f"missing src/polyglotic_desktop/__init__.py; run `{PROVISION_COMMAND}`"
            )
        dest.mkdir(parents=True, exist_ok=True)
        archive.extractall(dest, members=members, filter="data")
    return dest / "src"


def _set_readonly_tree(root: Path) -> None:
    """Lock cached entries bottom-up so child imports cannot write into the cache."""
    for current, _dirs, files in os.walk(root, topdown=False, followlinks=False):
        current_path = Path(current)
        for name in files:
            file_path = current_path / name
            if not file_path.is_symlink():
                file_path.chmod(0o444)
        if not current_path.is_symlink():
            current_path.chmod(0o555)


def _cache_entry_valid(entry_dir: Path) -> bool:
    return (
        entry_dir.is_dir()
        and (entry_dir / ".ready").is_file()
        and (entry_dir / "src" / "polyglotic_desktop" / "__init__.py").is_file()
    )


def _cached_release_src(
    cache_root: Path,
    tree_sha: str,
    repo_root: Path,
    archive_ref: str,
    ref: str,
    dest: Path,
) -> Path:
    entry_dir = cache_root / tree_sha
    if _cache_entry_valid(entry_dir):
        return entry_dir / "src"

    archive_bytes = _archive_desktop_py(repo_root, archive_ref, ref)
    cache_root.mkdir(parents=True, exist_ok=True)
    staging = cache_root / f"{tree_sha}.tmp.{os.getpid()}.{secrets.token_hex(4)}"
    try:
        _extract_python_members(
            archive_bytes, staging, archive_ref=archive_ref, ref=ref
        )
        (staging / ".ready").write_text(f"{tree_sha}\n", encoding="utf-8")
        _set_readonly_tree(staging)
        try:
            staging.rename(entry_dir)
            return entry_dir / "src"
        except OSError:
            if _cache_entry_valid(entry_dir):
                return entry_dir / "src"
            # Another worker may have raced or left an incomplete directory:
            # re-check validity right before moving aside, and re-check again
            # if a peer swapped or removed it first.
            broken = (
                cache_root / f"{tree_sha}.broken.{os.getpid()}.{secrets.token_hex(4)}"
            )
            if not _cache_entry_valid(entry_dir):
                with suppress(FileNotFoundError, OSError):
                    entry_dir.rename(broken)
                rmtree_writable(broken)
            if _cache_entry_valid(entry_dir):
                return entry_dir / "src"
            try:
                staging.rename(entry_dir)
                return entry_dir / "src"
            except OSError:
                if _cache_entry_valid(entry_dir):
                    return entry_dir / "src"
                return _extract_python_members(
                    archive_bytes, dest, archive_ref=archive_ref, ref=ref
                )
    finally:
        rmtree_writable(staging)


def extract_release_src(
    ref: str = LAST_RELEASE_REF,
    dest: Path | None = None,
    *,
    repo_root: Path = REPO_ROOT,
    writers: Mapping[str, ReleaseWriter] | None = None,
) -> Path:
    """Extract Python sources under `src/polyglotic_desktop` at `ref` into `dest`.

    When `ref` is missing (a public snapshot) and it is a writer in
    `RELEASE_WRITERS`, the writer's tree-verified public alias is archived.
    When `repo_root` is `REPO_ROOT` and `POLYGLOTIC_RELEASE_SRC_CACHE` is set,
    verified read-only extractions are shared by desktop tree SHA.
    """
    if dest is None:
        raise ValueError("dest directory is required")
    target_src = dest / "src"
    if (target_src / "polyglotic_desktop" / "__init__.py").is_file():
        return target_src
    archive_ref = _resolve_archive_ref(ref, repo_root, writers)
    cache_root = _shared_cache_root(repo_root)
    if cache_root is not None:
        tree_sha = _desktop_tree_sha(repo_root, archive_ref, ref)
        return _cached_release_src(
            cache_root, tree_sha, repo_root, archive_ref, ref, dest
        )
    archive_bytes = _archive_desktop_py(repo_root, archive_ref, ref)
    return _extract_python_members(
        archive_bytes, dest, archive_ref=archive_ref, ref=ref
    )


def load_release_src(
    ref: str,
    dest: Path,
    *,
    repo_root: Path = REPO_ROOT,
    remote: str | None = None,
) -> Path:
    """`extract_release_src`, provisioning a missing writer on first use.

    The entry the reopen tests use, so a fresh shallow clone (the desktop's own
    CI) needs no separate `provision` step. `remote` defaults to
    `PUBLIC_REMOTE`. If provisioning fails too, the `ReleaseSourceUnavailable`
    says so first.
    """
    try:
        return extract_release_src(ref, dest, repo_root=repo_root)
    except ReleaseSourceUnavailable as unavailable:
        writer = _writer_for(ref, RELEASE_WRITERS)
        if writer is None or _has_commit(repo_root, ref):
            raise
        try:
            provision_release_writers(
                PUBLIC_REMOTE if remote is None else remote,
                repo_root=repo_root,
                writers={writer.version: writer},
            )
        except ReleaseSourceUnavailable as failed:
            raise ReleaseSourceUnavailable(
                f"provisioning on first use failed: {failed}; {unavailable}"
            ) from failed
    return extract_release_src(ref, dest, repo_root=repo_root)


_BATCH_REOPEN_SCRIPT = """
import json
import sys
from dataclasses import fields, replace
from pathlib import Path

old_src = Path(sys.argv[1]).resolve()
in_path = Path(sys.argv[2])
out_path = Path(sys.argv[3])

sys.path.insert(0, str(old_src))
import polyglotic_desktop
try:
    from polyglotic_desktop.ui import use_presets
except ImportError:  # a writer from 0.2.0 on: no presets
    use_presets = None
from polyglotic_desktop.ui.settings import _INVALID, _valid, AppSettings, with_changed

loaded_from = Path(polyglotic_desktop.__file__).resolve()
assert loaded_from.is_relative_to(old_src), (
    f"imported polyglotic_desktop from {loaded_from}, expected under {old_src}"
)

cases = json.loads(in_path.read_text(encoding="utf-8"))
defaults = AppSettings()
app_fields = fields(AppSettings)
known = {f.name for f in app_fields}

results = []
for entry in cases:
    name = entry["name"]
    stored = entry["stored"]
    rejected = {
        f.name: stored[f.name]
        for f in app_fields
        if f.name in stored
        and _valid(f.name, stored[f.name], getattr(defaults, f.name)) is _INVALID
    }
    read = AppSettings.from_stored(stored)
    value = read if use_presets is None else use_presets.from_flat(
        use_presets.follow_reading_defaults(read, stored),
        before_presets="preset" not in stored,
        built_ins=read.built_ins if "built_ins" in stored else 1,
    )
    reopened = value.to_stored()
    unknown = {k: v for k, v in stored.items() if k not in known}
    # A shipped writer owns this retired field. Candidate-tree fixtures do not, so retain
    # their prior harmless edit for the provisioning test.
    edit_name = (
        "transcript_ask_at_quit"
        if hasattr(value, "transcript_ask_at_quit")
        else "interface_text_size"
    )
    edit_value = (
        not value.transcript_ask_at_quit
        if edit_name == "transcript_ask_at_quit"
        else ("normal" if value.interface_text_size != "normal" else "larger")
    )
    edited = with_changed(value, replace(value, **{edit_name: edit_value}))
    saved = {**unknown, **edited.to_stored()}
    results.append(
        {
            "name": name,
            "rejected": rejected,
            "reopened": reopened,
            "saved": saved,
            "unknown_keys": sorted(unknown),
        }
    )

out_path.write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")
"""


def reopen_batch(
    old_src: Path,
    cases: Sequence[tuple[str, Mapping[str, object]]],
    work_dir: Path,
    *,
    stem: str = "reopen_batch",
) -> list[ReopenOutcome]:
    """Run the extracted release's reader/writer in a fresh child process over `cases`."""
    work_dir.mkdir(parents=True, exist_ok=True)
    in_path = work_dir / f"{stem}_in.json"
    out_path = work_dir / f"{stem}_out.json"
    payload = [{"name": name, "stored": dict(stored)} for name, stored in cases]
    in_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    # Strip any ambient PYTHONPATH so only `old_src` is importable as polyglotic_desktop.
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONPATH"] = str(old_src.resolve())
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    done = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            _BATCH_REOPEN_SCRIPT,
            str(old_src.resolve()),
            str(in_path),
            str(out_path),
        ],
        cwd=work_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise RuntimeError(
            f"last-release reopen subprocess failed (exit {done.returncode}):\n"
            f"STDOUT:\n{done.stdout}\nSTDERR:\n{done.stderr}"
        )
    raw_results = json.loads(out_path.read_text(encoding="utf-8"))
    return [
        ReopenOutcome(
            name=item["name"],
            rejected=item["rejected"],
            reopened=item["reopened"],
            saved=item["saved"],
            unknown_keys=tuple(item["unknown_keys"]),
        )
        for item in raw_results
    ]


# The two timings the last release takes for chosen in a file whose
# presets were before version 7 (`built_ins`, retired in 0.2.0 and kept as
# filed) when they aren't its old 3 s: the candidate migrated that 3 s to
# today's default, which the last release then keeps as chosen - the same
# number, pinned.
PINNED_ON_ROLLBACK = ("max_wait_for_text", "text_settles_after")


def _read_back(
    key: str, values: Mapping[str, Any], written: Mapping[str, Any] | None = None
) -> object:
    """`values[key]`, with `changed` free of `PINNED_ON_ROLLBACK` when the
    file was before the presets' version 7."""
    value = values.get(key)
    built = (written if written is not None else values).get("built_ins", 0)
    before_7 = not (isinstance(built, int) and built >= 7)
    if key == "changed" and isinstance(value, list) and before_7:
        return [name for name in value if name not in PINNED_ON_ROLLBACK]
    return value


def _listed(value: object) -> dict[str, Any]:
    """A settings value's fields, `changed` as a list (`_read_back`)."""
    fields = {key: getattr(value, key) for key in value.__dataclass_fields__}  # type: ignore[attr-defined]
    if isinstance(fields.get("changed"), tuple):
        fields["changed"] = list(fields["changed"])
    return fields


def verify_round_trip_batch(
    old_src: Path,
    cases: Sequence[tuple[str, Mapping[str, object]]],
    work_dir: Path,
    *,
    stem: str = "round_trip",
) -> list[RoundTripFailure]:
    """Check candidate -> last release reopen & save -> candidate reopen for `cases`."""
    prepared: list[tuple[str, Any, dict[str, Any]]] = []
    batch_input: list[tuple[str, dict[str, Any]]] = []
    for name, raw in cases:
        snap = resolve_stored(raw)
        # The real Settings serializer, normalized as the JSON store writes it.
        written: dict[str, Any] = json.loads(json.dumps(saved_file(raw, snap.value)))
        prepared.append((name, snap, written))
        batch_input.append((name, written))

    outcomes = reopen_batch(old_src, batch_input, work_dir, stem=stem)
    # The same files as filed, before the candidate saved them: a value the
    # last release reads from the candidate's file as it read it from the
    # file as filed is no rollback fault - it came from the presets and
    # timings 0.2.0 retired, which the candidate keeps as filed (the
    # chosen preset's values, its built-ins' moves).
    as_filed = reopen_batch(
        old_src, [(name, dict(raw)) for name, raw in cases], work_dir,
        stem=f"{stem}_as_filed",
    )  # fmt: skip
    failures: list[RoundTripFailure] = []

    for (name, snap, written), outcome, filed in zip(
        prepared, outcomes, as_filed, strict=True
    ):
        # A retired key's value as filed is the last release's own file's:
        # it rejects it as it would there (`RETIRED`).
        rejected = {k: v for k, v in outcome.rejected.items() if k not in RETIRED}
        if rejected:
            failures.append(
                RoundTripFailure(
                    name=name,
                    reason="last release rejected existing keys written by candidate",
                    details={"rejected": rejected},
                )
            )
            continue

        # A retired key (`RETIRED`) is the last release's own setting, which
        # the candidate keeps as filed: the last release reads it as it read
        # its own file, normalising it as it always did.
        changed_in_old = {
            key: {"written": written.get(key), "reopened": old_val}
            for key, old_val in outcome.reopened.items()
            if _read_back(key, written) != _read_back(key, {key: old_val}, written)
            and key not in RETIRED
            and not (key in filed.reopened and filed.reopened[key] == old_val)
        }
        if changed_in_old:
            failures.append(
                RoundTripFailure(
                    name=name,
                    reason="last release did not read back candidate's legacy keys unchanged",
                    details={"diffs": changed_in_old},
                )
            )
            continue

        after = resolve_stored(outcome.saved)
        expected_value = snap.value
        wanted, got = _listed(expected_value), _listed(after.value)
        # ... and where the round trip of the file as filed ends, too
        filed_after = _listed(resolve_stored(filed.saved).value)
        field_diffs = {
            key: {"expected": wanted[key], "actual": got[key]}
            for key in wanted
            # The historical writer deliberately records its retired-field
            # edit.  It is raw provenance in the candidate, not active typed
            # state, and is asserted separately by the boundary regression.
            if key != "changed"
            and _read_back(key, wanted, written) != _read_back(key, got, written)
            and got[key] != filed_after[key]
        }
        if field_diffs:
            failures.append(
                RoundTripFailure(
                    name=name,
                    reason="candidate lost choices after last release saved an unrelated edit",
                    details={"field_diffs": field_diffs},
                )
            )
            continue

        lost_foreign = {
            k: {"expected": v, "actual": outcome.saved.get(k)}
            for k, v in snap.foreign_keys.items()
            if outcome.saved.get(k) != v
            and outcome.saved.get(k) != filed.saved.get(k)
            and k not in RETIRED
        }
        if lost_foreign:
            failures.append(
                RoundTripFailure(
                    name=name,
                    reason="last release dropped or altered foreign/side-store keys on save",
                    details={"lost_foreign": lost_foreign},
                )
            )

    return failures
