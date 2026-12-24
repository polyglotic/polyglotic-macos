"""Move tracked Python modules from the repository root in two clean steps.

    uv run python -m tools.codemod_move_module move-only src/pkg/a.py src/pkg/sub/b.py
    git diff --cached -M100% --name-status
    # Review the R100 entries and commit just the moves.
    uv run python -m tools.codemod_move_module rewrite src/pkg/a.py src/pkg/sub/b.py

Repeat OLD NEW pairs for a batch. Use --dry-run on either step. Only move-only
stages changes. Neither step commits. Use forward slashes and ordinary modules
under the same src package. Package initializers and import stars need review.
The rewrite resolves relatives using the original location, so use the same
pairs after committing the moves. Only tracked files are scanned. Review
computed targets, package aliases, generated code and strings outside the
patch, import and guard contexts separately.

For pytest.MonkeyPatch.context(), use a simple "as name" and call setattr
or delattr directly on that name in the with body. Conflicting imports or
rebinding anywhere in the block require review, even on another branch.
Indirect aliases and uses after the block need manual review.

After review, check the deciding suffix rules and regenerate affected outputs
on the QA machine. Only refresh ownership and startup snapshots for intentional
changes. Verify UI lab design on each reference machine without accepting new
baselines or raising budgets.

    uv run python -m tools.scene_replay deciding --write
    uv run python -m tools.scene_replay rulebook --write
    uv run python -m tools.import_set --update --reason "describe the move"
    uv run python -m tools.i18n update
    uv run python -m tools.literals
"""

import argparse
import ast
import json
import keyword
import os
import re
import subprocess
import tomllib
from collections.abc import Sequence
from importlib.util import resolve_name
from pathlib import Path


def git(*args: str) -> str:
    result = subprocess.run(["git", *args], check=False, capture_output=True)
    if result.returncode:
        raise ValueError(os.fsdecode(result.stderr).strip())
    return os.fsdecode(result.stdout)


def module(path: str) -> str:
    return path.removeprefix("src/").removesuffix(".py").replace("/", ".")


def check_path(name: str) -> None:
    path = Path(name)
    parts = name.removesuffix(".py").split("/")
    if (
        len(parts) < 3
        or parts[0] != "src"
        or path.suffix != ".py"
        or path.stem == "__init__"
        or any(not p.isidentifier() or keyword.iskeyword(p) for p in parts)
        or any(parent.is_reserved() for parent in (path, *path.parents))
    ):
        raise ValueError(f"expected src/package/module.py, got {name!r}")
    for parent in path.parents:
        if (
            parent.is_symlink()
            or parent.is_junction()
            or (parent.exists() and not parent.is_dir())
        ):
            raise ValueError(f"unsafe parent {parent} for {name}")


def preflight(paths: list[str], moving: bool) -> tuple[dict[str, str], list[str]]:
    if git("rev-parse", "--show-prefix").strip():
        raise ValueError("run at the repository root")
    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("need a clean tree and index, including untracked files")
    if len(paths) % 2:
        raise ValueError("supply OLD NEW pairs")
    tracked = git("ls-files", "-z").split("\0")[:-1]
    seen: set[str] = set()
    for name in paths:
        check_path(name)
        if name.casefold() in seen:
            raise ValueError(f"duplicate or overlapping move: {name}")
        seen.add(name.casefold())
    moves = dict(zip(paths[::2], paths[1::2], strict=True))
    if len({p.split("/")[1] for p in paths}) != 1:
        raise ValueError("use one root package per plan")
    existing = {p.casefold() for p in tracked}
    occupied = existing | seen
    for old, new in moves.items():
        present, absent = (old, new) if moving else (new, old)
        if (
            present not in tracked
            or not Path(present).is_file()
            or Path(present).is_symlink()
        ):
            raise ValueError(f"missing tracked regular file: {present}")
        if os.path.lexists(absent) or absent.casefold() in existing:
            raise ValueError(f"path already exists: {absent}")
        if Path(new).with_suffix("").is_dir():
            raise ValueError(f"module collides with directory: {new}")
        for parent in Path(new).parents:
            if parent == Path("src"):
                break
            if parent.with_suffix(".py").as_posix().casefold() in occupied:
                raise ValueError(f"module blocks package: {parent}")
    return moves, tracked


class References:
    def __init__(self, moves: dict[str, str]) -> None:
        self.original = {new: old for old, new in moves.items()}
        self.modules = {module(old): module(new) for old, new in moves.items()}
        self.paths = moves.copy()
        self.short: dict[str, str] = {}
        for old, new in moves.items():
            a, b = old.split("/", 2)[2], new.split("/", 2)[2]
            self.paths[a] = b
            self.short[module(a)] = module(b)

    def target(self, name: str) -> str:
        """A module or a qualified member, never a prefix of another name."""
        for old, new in self.modules.items():
            if name == old or name.startswith(old + "."):
                return new + name[len(old) :]
        return name


class PythonEdits:
    """AST columns are byte offsets. Splice only the changed UTF-8 spans."""

    def __init__(self, file: str, source: bytes, refs: References) -> None:
        self.file = file
        self.refs = refs
        self.source = source
        self.original = refs.original.get(file, file)
        self.moved = self.original != file
        # The parser skips an optional UTF-8 signature on the first line.
        first = 3 if source.startswith(b"\xef\xbb\xbf") else 0
        self.starts = [first, *(m.end() for m in re.finditer(b"\n", source))]
        self.edits: list[tuple[int, int, bytes]] = []

    def start(self, node: ast.expr | ast.stmt | ast.alias) -> int:
        return self.starts[node.lineno - 1] + node.col_offset

    def end(self, node: ast.expr | ast.stmt | ast.alias) -> int:
        assert node.end_lineno and node.end_col_offset is not None
        return self.starts[node.end_lineno - 1] + node.end_col_offset

    def replace(self, node: ast.expr | ast.alias, old: str, new: str) -> None:
        if old == new:
            return
        start = self.start(node)
        end = start + len(old.encode())
        if self.source[start:end] != old.encode():
            raise ValueError(f"{node.lineno}: unsupported spelling of {old}")
        self.edits.append((start, end, new.encode()))

    def from_import(self, node: ast.ImportFrom) -> str:
        base = node.module or ""
        if node.level:
            package = module(self.original).rpartition(".")[0]
            try:
                base = resolve_name("." * node.level + base, package)
            except ImportError as exc:
                raise ValueError(f"{node.lineno}: {exc}") from exc
        parent = self.refs.modules.get(base, base)
        if node.names[0].name == "*" and (
            base != parent
            or any(m.rpartition(".")[0] == base for m in self.refs.modules)
        ):
            raise ValueError(f"{node.lineno}: ambiguous star import from {base}")

        parents = []
        for alias in node.names:
            child = self.refs.modules.get(f"{base}.{alias.name}")
            if child is None:
                parents.append(parent)
                continue
            owner, _, leaf = child.rpartition(".")
            parents.append(owner)
            if alias.name != leaf and not alias.asname:
                leaf += f" as {alias.name}"
            self.replace(alias, alias.name, leaf)

        if not (node.level and self.moved) and all(p == base for p in parents):
            return base
        start = self.start(node)
        header = self.source[start : self.start(node.names[0])]
        match = re.match(rb"from\s+([\w.]+)\s+import\b", header)
        if not match:
            raise ValueError(f"{node.lineno}: unsupported import layout")
        self.edits.append(
            (start + match.start(1), start + match.end(1), parents[0].encode())
        )
        # A grouped import may now have several owners. Split in place, in
        # execution order, keeping each imported binding and its comments.
        indent = self.source[self.starts[node.lineno - 1] : start]
        newline = b"\r\n" if b"\r\n" in self.source else b"\n"
        for i, alias in enumerate(node.names[1:], 1):
            if parents[i] == parents[i - 1]:
                continue
            left = self.end(node.names[i - 1])
            right = self.start(alias)
            gap = self.source[left:right]
            if indent.strip():
                raise ValueError(f"{node.lineno}: split the inline import first")
            prefix = f"from {parents[i]} import ".encode()
            if b"(" in header:
                extra = b""
                if b"\n" in gap:
                    gap, extra = gap.rsplit(b"\n", 1)
                    gap += b"\n" + indent
                    extra = newline + extra
                split = gap + b")" + newline + indent + prefix + b"(" + extra
            else:
                split = newline + indent + prefix
            self.edits.append((left, right, split))
        return base

    def literal(self, node: ast.expr, *, path: bool = False) -> None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            old = node.value
            new = self.refs.paths.get(old, old) if path else self.refs.target(old)
            if new != old:
                start, end = self.start(node), self.end(node)
                raw = self.source[start:end]
                if old.encode() not in raw:
                    raise ValueError(f"{node.lineno}: use one plain string for {old}")
                self.edits.append(
                    (start, end, raw.replace(old.encode(), new.encode(), 1))
                )
        elif any(
            isinstance(part, ast.Constant)
            and isinstance(part.value, str)
            and self.refs.target(part.value) != part.value
            for part in ast.walk(node)
        ):
            raise ValueError(f"{node.lineno}: dynamic target needs review")

    def module_literal(self, node: ast.expr | None) -> None:
        if isinstance(node, ast.Constant) and node.value in self.refs.modules:
            self.literal(node)

    def guard_paths(self, entries: Sequence[ast.expr | None]) -> None:
        seen: dict[str, str] = {}
        for entry in entries:
            if not isinstance(entry, ast.Constant) or not isinstance(entry.value, str):
                continue
            old = entry.value
            new = self.refs.paths.get(old, old)
            if seen.setdefault(new, old) != old:
                raise ValueError(f"{entry.lineno}: guard path collision at {new}")
            self.literal(entry, path=True)

    def display_coverage(self, function: ast.FunctionDef) -> None:
        if (
            self.file != "tests/ui_next/rules/test_instrument.py"
            or function.name != "test_every_display_file_is_scanned"
        ):
            return
        for statement in function.body:
            match statement:
                case ast.Assert(
                    test=ast.Compare(
                        left=ast.Set(elts=entries),
                        ops=[ast.LtE()],
                        comparators=[ast.Name(id="scanned")],
                    )
                ):
                    self.guard_paths(entries)

    def module_inventory(self, name: str, value: ast.expr) -> None:
        inventory = (self.file, name)
        if isinstance(value, ast.Tuple | ast.List):
            if inventory in {
                ("tests/budget_judge.py", "FIRST_TIME_CACHES"),
                ("tests/ui_next/test_budget_judge.py", "DRAWING_CACHES"),
            }:
                for row in value.elts:
                    if isinstance(row, ast.Tuple) and len(row.elts) == 2:
                        self.module_literal(row.elts[0])
            elif inventory == (
                "tests/test_start_imports.py",
                "DEFERRED_UI_AND_DIALOGS",
            ):
                for entry in value.elts:
                    self.module_literal(entry)
        elif isinstance(value, ast.Dict):
            if inventory == ("tests/test_mro.py", "MRO"):
                for key in value.keys:
                    if isinstance(key, ast.Constant):
                        self.literal(key)
            elif inventory == ("tools/facades.py", "SPLITS"):
                for module_name in (*value.keys, *value.values):
                    self.module_literal(module_name)
            elif self.file == "tests/ui/test_retired_settings.py" and name in {
                "READ_HERE",
                "OTHER_USES",
                "RUNTIME_READS",
                "RUNTIME_WRITES",
            }:
                self.guard_paths(value.keys)

    def inventory(self, node: ast.Assign | ast.AnnAssign, *, top_level: bool) -> None:
        names = node.targets if isinstance(node, ast.Assign) else [node.target]
        if node.value is None:
            return
        for name in names:
            if not isinstance(name, ast.Name):
                continue
            paths = self.file == "tools/scene_replay/deciding.py" and name.id in {
                "FILES",
                "LATER",
            }
            if paths or (
                self.file == "tests/test_patch_guard.py"
                and name.id in {"PATCH_MODULES", "SITES"}
            ):
                for item in ast.walk(node.value):
                    if isinstance(item, ast.Constant):
                        self.literal(item, path=paths)
            elif top_level and len(names) == 1:
                self.module_inventory(name.id, node.value)

    def imports(self, tree: ast.Module) -> dict[str, set[str]]:
        """Keep all possible bindings so conflicting local aliases fail closed."""
        bindings: dict[str, set[str]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    bound = alias.asname or alias.name.partition(".")[0]
                    bindings.setdefault(bound, set()).add(
                        alias.name if alias.asname else bound
                    )
                    if alias.name in self.refs.modules:
                        self.replace(alias, alias.name, self.refs.modules[alias.name])
            elif isinstance(node, ast.ImportFrom):
                base = self.from_import(node)
                for alias in node.names:
                    bindings.setdefault(alias.asname or alias.name, set()).add(
                        f"{base}.{alias.name}"
                    )
            elif isinstance(
                node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
            ):
                bindings.setdefault(node.name, set()).add("")
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                bindings.setdefault(node.id, set()).add("")
            elif isinstance(node, ast.arg):
                bindings.setdefault(node.arg, set()).add("")
        return bindings

    def rewrite(self) -> bytes:
        tree = ast.parse(self.source)
        bindings = self.imports(tree)
        top_level = set(tree.body)
        context_calls: dict[ast.Call, bool] = {}
        leaves = {name.rpartition(".")[2] for name in self.refs.modules}
        for node in ast.walk(tree):
            if isinstance(node, ast.With):
                context_calls.update(monkeypatch_calls(node, bindings))
            elif isinstance(node, ast.Attribute) and node.attr in leaves:
                name = ast.unparse(node)
                owners = qualified(name, bindings)
                if owners.intersection(self.refs.modules):
                    if owners != {name}:
                        raise ValueError(
                            f"{node.lineno}: import {name} directly before moving it"
                        )
                    self.replace(node, name, self.refs.modules[name])
            elif isinstance(node, ast.Call) and isinstance(
                node.func, ast.Name | ast.Attribute
            ):
                func = ast.unparse(node.func)
                owners = qualified(func, bindings)
                lookup = "sys.modules.get" in owners and bool(node.args)
                if (
                    node in context_calls
                    or func in {"monkeypatch.setattr", "monkeypatch.delattr"}
                    or owners & TARGET_CALLS
                    or lookup
                ):
                    args = node.args or [
                        k.value
                        for k in node.keywords
                        if k.arg in {"target", "name", "in_dict"}
                    ]
                    if args:
                        count = len(self.edits)
                        if lookup:
                            self.module_literal(args[0])
                        else:
                            self.literal(args[0])
                        ambiguous = context_calls.get(node, len(owners) > 1)
                        if len(self.edits) > count and ambiguous:
                            raise ValueError(
                                f"{node.lineno}: ambiguous binding for {func}"
                            )
            elif isinstance(node, ast.Assign | ast.AnnAssign):
                self.inventory(node, top_level=node in top_level)
            elif isinstance(node, ast.FunctionDef) and node in top_level:
                self.display_coverage(node)

        result = self.source
        for left, right, value in sorted(self.edits, reverse=True):
            result = result[:left] + value + result[right:]
        if self.edits:
            ast.parse(result)
        return result


TARGET_CALLS = {
    "unittest.mock.patch",
    "unittest.mock.patch.dict",
    "unittest.mock.patch.multiple",
    "importlib.import_module",
    "__import__",
}


def qualified(name: str, bindings: dict[str, set[str]]) -> set[str]:
    root, dot, tail = name.partition(".")
    return {base + dot + tail for base in bindings.get(root, {root})}


def binds(node: ast.AST, name: str) -> bool:
    match node:
        case ast.Name(id=bound, ctx=ast.Store() | ast.Del()) | ast.arg(arg=bound):
            return bound == name
        case ast.alias():
            return (node.asname or node.name.partition(".")[0]) == name
        case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
            return node.name == name
        case ast.ExceptHandler() | ast.MatchAs() | ast.MatchStar():
            return node.name == name
        case ast.MatchMapping():
            return node.rest == name
    return False


def monkeypatch_calls(
    block: ast.With, bindings: dict[str, set[str]]
) -> dict[ast.Call, bool]:
    """Map calls in this body to whether the receiver is ambiguous."""
    calls = {}
    for item in block.items:
        expr, receiver = item.context_expr, item.optional_vars
        if not isinstance(receiver, ast.Name) or not isinstance(expr, ast.Call):
            continue
        if not isinstance(expr.func, ast.Attribute) or expr.func.attr != "context":
            continue
        factory = ast.unparse(expr.func)
        owners = qualified(factory, bindings)
        if "pytest.MonkeyPatch.context" not in owners:
            continue
        ambiguous = (
            factory.partition(".")[0] not in bindings
            or len(owners) > 1
            or any(
                part is not receiver and binds(part, receiver.id)
                for part in ast.walk(block)
            )
        )
        methods = {f"{receiver.id}.setattr", f"{receiver.id}.delattr"}
        for stmt in block.body:
            for call in ast.walk(stmt):
                if isinstance(call, ast.Call) and ast.unparse(call.func) in methods:
                    calls[call] = ambiguous
    return calls


DECIDING = "tests/ui_next/rules/deciding.json"
RULES = "tests/ui_next/rules/rules.toml"
BASELINES = {"tools/literals_baseline.json"}
STRING = re.compile(r'"(?:[^"\\]|\\.)*"')


def json_guard(file: str, text: str, refs: References) -> str:
    data = json.loads(text)
    if file == DECIDING:
        for entry in data["deciding"]:
            entry["file"] = refs.paths.get(entry["file"], entry["file"])
        data["files"] = {refs.paths.get(k, k): v for k, v in data["files"].items()}
    elif file in BASELINES:
        data = {refs.paths.get(k, k): v for k, v in data.items()}
    else:
        for i, finding in enumerate(data):
            state, sep, rest = finding.partition(" | ")
            data[i] = refs.short.get(state, refs.target(state)) + sep + rest

    # Only string values and keys can change. Replay them in JSON order
    # over the original tokens so indentation, escapes and numbers survive.
    strings = iter(STRING.findall(json.dumps(data, ensure_ascii=False)))

    def substitute(match: re.Match[str]) -> str:
        token = next(strings, None)
        if token is None:
            raise ValueError("duplicate or colliding guard key")
        return match[0] if json.loads(match[0]) == json.loads(token) else token

    result = STRING.sub(substitute, text)
    if json.loads(result) != data:
        raise ValueError("cannot preserve JSON guard structure")
    return result


# Skip complete comments and quoted prose, including multiline rule statements.
TOML_TOKEN = re.compile(
    r"""#[^\n]*|'{3}[\s\S]*?'{3}|"{3}[\s\S]*?"{3}"""
    r"""|(?P<section>^\s*\[+[^\]\n]+\]+)|(?P<key>\b\w+)\s*="""
    r"""|(?P<string>"(?:[^"\\]|\\.)*"|'[^']*')""",
    re.MULTILINE,
)
CONTRACT_KEYS = {
    "modules",
    "layers",
    "source_modules",
    "forbidden_modules",
    "protected_modules",
    "allowed_importers",
    "ignore_imports",
}


def toml_guard(file: str, text: str, refs: References) -> str:
    tomllib.loads(text)
    section = key = ""

    def substitute(match: re.Match[str]) -> str:
        nonlocal section, key
        token = match[0]
        if match["section"]:
            section = token.strip()
            key = ""
        elif match["key"]:
            key = match["key"]
        elif match["string"]:
            value = token[1:-1]
            if file == RULES and section == "[[rule]]" and key == "function":
                path, sep, member = value.partition("::")
                value = refs.paths.get(path, path) + sep + member
            elif section == "[[tool.importlinter.contracts]]" and key in CONTRACT_KEYS:
                value = re.sub(r"[\w.]+", lambda m: refs.modules.get(m[0], m[0]), value)
            return token[0] + value + token[-1]
        return token

    result = TOML_TOKEN.sub(substitute, text)
    tomllib.loads(result)
    return result


def rewrites(tracked: list[str], refs: References) -> dict[str, bytes]:
    changes = {}
    for file in tracked:
        path = Path(file)
        if not (
            file.endswith(".py")
            or file in {DECIDING, RULES, "pyproject.toml", *BASELINES}
            or re.fullmatch(r"tools/ui_lab/goldens/[^/]+/design_baseline\.json", file)
        ):
            continue
        if path.resolve() != path.absolute() or path.is_symlink():
            raise ValueError(f"refusing to rewrite a link: {file}")
        try:
            before = path.read_bytes()
            if file.endswith(".py"):
                after = PythonEdits(file, before, refs).rewrite()
            elif file.endswith(".toml"):
                after = toml_guard(file, before.decode(), refs).encode()
            else:
                after = json_guard(file, before.decode(), refs).encode()
        except (SyntaxError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"{file}:{exc}") from exc
        if before != after:
            changes[file] = after
    return changes


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("action", choices=("move-only", "rewrite"))
    parser.add_argument(
        "paths", nargs="+", metavar="PATH", help="OLD NEW [OLD NEW ...]"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="check and list without writing"
    )
    args = parser.parse_args(argv)
    try:
        moving = args.action == "move-only"
        moves, tracked = preflight(args.paths, moving)
        if moving:
            for old, new in moves.items():
                print(f"git mv {old} {new}")
                if not args.dry_run:
                    Path(new).parent.mkdir(parents=True, exist_ok=True)
                    git("mv", "--", old, new)
        else:
            for file, content in rewrites(tracked, References(moves)).items():
                print(f"rewrite {file}")
                if not args.dry_run:
                    Path(file).write_bytes(content)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
