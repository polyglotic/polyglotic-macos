"""Keeps this repo's copy of polyglotic-server's protocol examples current (decision 0011).

The server owns the protocol and its examples (`docs/protocol-examples/`);
the app's tests check its messages against a copy in
`tests/protocol_examples/`, with a manifest (`MANIFEST.txt`) of where it
came from - the server's commit - and each file's SHA-256, one
`<sha256>  <path>` line per file, as `sha256sum` writes them.
`tests/test_protocol.py` fails if the copy and its manifest disagree, so
the copy is only ever changed by this tool.

    git -C ../polyglotic-server fetch
    uv run python -m tools.protocol_examples check ../polyglotic-server
    uv run python -m tools.protocol_examples copy ../polyglotic-server

`check` says whether the copy matches the server's examples at `--ref`
(default `origin/main`) and exits 1 on differences. Use `--remote agent-https`
to select that remote's fetched main for both the default and the ancestry
check. Run both tools' `copy` commands with the same `--ref` commit.
Both read the server checkout through git, ignoring its working tree.
"""

import argparse
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
COPY = REPO / "tests" / "protocol_examples"
MANIFEST = COPY / "MANIFEST.txt"
SERVER_PATH = "docs/protocol-examples"
VERSIONS = ("v1",)  # the protocol versions this app speaks


def digest(content: bytes) -> str:
    """SHA-256 of a file with its line endings as LF (git may check text
    out with CRLF on Windows)."""
    return hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest()


def git(server: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(server), *args], check=True, capture_output=True
    ).stdout


def fixture_args(prog: str, argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("command", choices=["check", "copy"])
    parser.add_argument("server", type=Path, help="a polyglotic-server checkout")
    parser.add_argument(
        "--remote",
        choices=("origin", "agent-https"),
        default="origin",
        help="fetched Server remote (default: origin)",
    )
    parser.add_argument(
        "--ref", help="commit on the remote's main branch (default: its tip)"
    )
    args = parser.parse_args(argv)
    if args.ref is None:
        args.ref = f"refs/remotes/{args.remote}/main"
    return args


def server_commit(server: Path, ref: str, remote: str) -> str:
    """Allow older pins, but only from the selected remote's main history."""
    main = f"refs/remotes/{remote}/main"
    tip = git(server, "show-ref", "--verify", "--hash", main).decode().strip()
    commit = (
        git(server, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
        .decode()
        .strip()
    )
    result = subprocess.run(
        ["git", "-C", str(server), "merge-base", "--is-ancestor", commit, tip],
        check=False,
        capture_output=True,
    )
    if result.returncode == 1:
        raise ValueError(
            f"ref resolves to {commit[:7]}, which is not on server main ({main})"
        )
    result.check_returncode()
    return commit


def server_examples(
    server: Path, ref: str, remote: str
) -> tuple[str, dict[str, bytes]]:
    """The server's commit at `ref` and the examples for every supported version."""
    commit = server_commit(server, ref, remote)
    files: dict[str, bytes] = {}
    for version in VERSIONS:
        listing = git(
            server, "ls-tree", "-rz", "--name-only", commit, f"{SERVER_PATH}/{version}"
        )
        paths = [p for p in listing.decode().split("\0") if p.endswith(".json")]
        if not paths:
            raise ValueError(f"No {version} examples at {commit[:7]}")
        for path in paths:
            relative = path.removeprefix(f"{SERVER_PATH}/")
            files[relative] = git(server, "show", f"{commit}:{path}")
    return commit, files


def read_manifest() -> tuple[str, dict[str, str]]:
    """The server commit the copy came from, and each file's SHA-256 by path."""
    commit, digests = "", {}
    for line in MANIFEST.read_text(encoding="utf-8").splitlines():
        if line.startswith("# commit "):
            commit = line.removeprefix("# commit ").strip()
        elif line and not line.startswith("#"):
            sha, path = line.split(maxsplit=1)
            digests[path] = sha
    return commit, digests


def copied_files() -> dict[str, bytes]:
    """The copy's files, by path relative to tests/protocol_examples/."""
    return {
        path.relative_to(COPY).as_posix(): path.read_bytes()
        for path in sorted(COPY.rglob("*.json"))
    }


def check(server: Path, ref: str, remote: str) -> int:
    commit, theirs = server_examples(server, ref, remote)
    ours = copied_files()
    added = sorted(set(theirs) - set(ours))
    removed = sorted(set(ours) - set(theirs))
    changed = sorted(
        p for p in set(ours) & set(theirs) if digest(ours[p]) != digest(theirs[p])
    )
    copied_from, _ = read_manifest()
    if not (added or removed or changed):
        print(f"The copy matches the server's examples at {ref} ({commit[:7]}).")
        return 0
    print(f"The copy (from {copied_from[:7]}) differs from {ref} ({commit[:7]}):")
    for label, paths in (("new", added), ("gone", removed), ("changed", changed)):
        for path in paths:
            print(f"  {label}: {path}")
    print("Run `copy` to take them, then make the app's tests pass.")
    return 1


def copy(server: Path, ref: str, remote: str) -> int:
    commit, theirs = server_examples(server, ref, remote)
    for version in VERSIONS:
        if (COPY / version).exists():
            shutil.rmtree(COPY / version)
    for path, content in theirs.items():
        target = COPY / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.replace(b"\r\n", b"\n"))
    lines = [
        "# Written by tools/protocol_examples.py; don't edit the copy by hand.",
        f"# From polyglotic/polyglotic-server {SERVER_PATH}/ at",
        f"# commit {commit}",
        *(f"{digest(theirs[path])}  {path}" for path in sorted(theirs)),
    ]
    MANIFEST.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"Copied {len(theirs)} examples from {ref} ({commit[:7]}).")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = fixture_args("python -m tools.protocol_examples", argv)
    return (check if args.command == "check" else copy)(
        args.server, args.ref, args.remote
    )


if __name__ == "__main__":
    sys.exit(main())
