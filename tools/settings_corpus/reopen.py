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
import subprocess
import sys
import tarfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from polyglotic_desktop.ui.settings import RETIRED, saved_file
from tools.settings_corpus.corpus import resolve_stored

REPO_ROOT = Path(__file__).resolve().parents[2]
PUBLIC_REMOTE = "https://github.com/polyglotic/polyglotic-linux-spike.git"
"""The archived Linux snapshot whose `linux-release-0.1.N` branches hold the aliases."""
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
        # 0.1.12 (#1205): the reader 977's planted hotkey fault and the
        # across-versions rollback test are about.
        ReleaseWriter(
            "0.1.12",
            "c51062c4a82cf91a3aef4edfff254cf4bb1d9d54",
            "46e27a9df3762565294e4a058181f0352e2e8d24",
            "aa3aa27949042c333e3d5f7d54ea9eae1c60da7d",
        ),
        ReleaseWriter(  # 0.1.14 (#1332)
            "0.1.14",
            "4155a70ead4c0dcf4c863fdd2fbb72402b52f36d",
            "313d1f47e62e927f628116f44e0014501868bb56",
            "ba8d1e948cd9d4581d20f173f8c9a0e3aa8873d1",
        ),
        ReleaseWriter(  # 0.1.15 (notes cut, #1498)
            "0.1.15",
            "279ea9b2c21ba117a999dbb6bbc562594dbd3253",
            "95f9d30750e66d614f496474fe3a1fc66d96caea",
            "994da365e1d798dff59396db81f7846af4416561",
        ),
        ReleaseWriter(  # 0.1.16 (notes cut, #1524)
            "0.1.16",
            "fd62d892ab87c20b5f0c988bb40dd79785fd4a55",
            "da2b2e1323da156f45b39d01c89c4420984603ac",
            "47acb2ef2aa04b6a4b3716b9292143d8a5cc71ce",
        ),
        ReleaseWriter(  # 0.1.17 (notes cut, #1791)
            "0.1.17",
            "089a111768ac6dc7285d6d475edbf609d699521f",
            "5d8ba3b4d82e7d49d9cbd922dace9a22c00ec33f",
            "fa26a97979c2456363d7b665418b944b69adb312",
        ),
    )
}
"""Version -> writer; trees checked against main and the aliases against the
public `linux-release-0.1.N` branch tips on 2026-12-05 (AEDT)."""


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
            f"cannot load {writer.version} ({writer.commit[:12]}): no public alias; "
            "alias needed: run scripts/remote_test.py on a worktree at that commit"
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
    """Fetch the writer's own commit from `origin` (the private repo CI checked
    out, whose credentials the checkout keeps); False when there is no origin
    or it doesn't serve the commit."""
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
    """Fetch every missing writer from `origin`, else its public alias, and
    verify the alias's desktop tree.

    A checkout with every writer's history stays offline and returns (). The
    fetch writes neither a ref nor `FETCH_HEAD`; it only makes the alias
    objects available to `extract_release_src`. Raises
    `ReleaseSourceUnavailable` naming the first writer that fails.
    """
    table = RELEASE_WRITERS if writers is None else writers
    shallow = _git(repo_root, "rev-parse", "--is-shallow-repository")
    depth = ["--depth=1"] if shallow.stdout.strip() == "true" else []
    provisioned: list[str] = []
    for writer in table.values():
        if _has_commit(repo_root, writer.commit) or _fetched_from_origin(
            writer, repo_root, depth
        ):
            continue
        if writer.alias is not None and not _has_commit(repo_root, writer.alias):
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


def extract_release_src(
    ref: str = LAST_RELEASE_REF,
    dest: Path | None = None,
    *,
    repo_root: Path = REPO_ROOT,
    writers: Mapping[str, ReleaseWriter] | None = None,
) -> Path:
    """Extract `src/polyglotic_desktop` at git commit `ref` into `dest`.

    When `ref` is missing (a public snapshot) and it is a writer in
    `RELEASE_WRITERS`, the writer's tree-verified public alias is archived.
    """
    if dest is None:
        raise ValueError("dest directory is required")
    target_src = dest / "src"
    if (target_src / "polyglotic_desktop" / "__init__.py").is_file():
        return target_src
    archive_ref = ref
    if not _has_commit(repo_root, ref):
        writer = _writer_for(ref, RELEASE_WRITERS if writers is None else writers)
        if writer is None:
            raise ReleaseSourceUnavailable(
                f"cannot load {ref} from git (git missing or shallow/snapshot "
                f"checkout) and it is no row of RELEASE_WRITERS"
            )
        archive_ref = _verified_alias(writer, repo_root)
    try:
        archived = subprocess.run(
            ["git", "archive", "--format=tar", archive_ref, "src/polyglotic_desktop"],
            cwd=repo_root,
            capture_output=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ReleaseSourceUnavailable(
            f"cannot archive {archive_ref} for {ref}: {exc}; run `{PROVISION_COMMAND}`"
        ) from exc
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(archived.stdout)) as archive:
        archive.extractall(dest, filter="data")
    return target_src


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
except ImportError:  # a writer from 0.2.0 on: no presets (DECISIONS #325)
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

    done = subprocess.run(
        [
            sys.executable,
            "-I",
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
# number, pinned (polyglotic-hq 2301's report).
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
    # chosen preset's values, its built-ins' moves; polyglotic-hq 2301).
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
