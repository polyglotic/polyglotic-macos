"""Use real working trees for Git's index, rename detection and Python's importer."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

CLI = Path(__file__).resolve().parents[2] / "tools/codemod_move_module.py"
UI = "src/polyglotic_desktop/ui_next"
OLD = f"{UI}/tiles.py"
NEW = f"{UI}/views/cards.py"
SOURCE = b"from .theme import INK\r\nVALUE = INK + 1\r\n"


def run(root: Path, *args: str, ok: bool = True) -> str:
    # In particular, never inherit the outer checkout's index or work tree.
    result = subprocess.run(
        args,
        cwd=root,
        check=False,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        capture_output=True,
        text=True,
    )
    if ok:
        assert result.returncode == 0, result.stderr
        return result.stdout
    assert result.returncode == 2, result.stdout
    assert "Traceback" not in result.stderr
    return result.stderr


def git(root: Path, *args: str) -> str:
    return run(root, "git", *args).strip()


def cli(root: Path, action: str, *extra: str, ok: bool = True) -> str:
    return run(root, sys.executable, "-IB", str(CLI), action, OLD, NEW, *extra, ok=ok)


def commit(root: Path, message: str) -> None:
    git(root, "add", ".")
    git(root, "commit", "-qm", message)


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Fixture")
    git(tmp_path, "config", "user.email", "fixture@example.invalid")
    git(tmp_path, "config", "core.autocrlf", "false")
    write(
        tmp_path,
        {
            "src/polyglotic_desktop/__init__.py": "",
            f"{UI}/__init__.py": "",
            f"{UI}/views/__init__.py": "",
            f"{UI}/theme.py": "INK = 41\n",
        },
    )
    (tmp_path / OLD).write_bytes(SOURCE)
    commit(tmp_path, "seed")
    return tmp_path


def snapshot(root: Path) -> dict[str, bytes]:
    return {
        path: (root / path).read_bytes()
        for path in git(root, "ls-files", "-co", "--exclude-standard").splitlines()
    }


def test_move_only_preserves_blob_and_follow(repo: Path) -> None:
    caller = b"from .tiles import VALUE\n"
    (repo / UI / "caller.py").write_bytes(caller)
    commit(repo, "caller")
    before = git(repo, "rev-parse", "HEAD")
    assert NEW in cli(repo, "move-only", "--dry-run")
    assert git(repo, "status", "--porcelain") == ""
    cli(repo, "move-only")
    assert git(repo, "rev-parse", "HEAD") == before
    assert (repo / NEW).read_bytes() == SOURCE
    assert not (repo / OLD).exists()
    assert (repo / UI / "caller.py").read_bytes() == caller
    assert git(repo, "diff", "--cached", "-M100%", "--name-status") == (
        f"R100\t{OLD}\t{NEW}"
    )
    assert git(repo, "diff") == ""
    git(repo, "commit", "-qm", "move")
    assert git(repo, "log", "--follow", "--format=%s", "--", NEW) == "move\nseed"


def test_rewrite_resolves_imports_and_patch_targets(repo: Path) -> None:
    untouched = (
        "# polyglotic_desktop.ui_next.tiles.VALUE\r\n"
        'label = "polyglotic_desktop.ui_next.tiles.VALUE"\r\n'
        'other = "polyglotic_desktop.ui_next.tiles_more"\r\n'
        "def patch(text): return text\r\n"
        'assert patch("polyglotic_desktop.ui_next.tiles.VALUE") == label\r\n'
    )
    write(
        repo,
        {
            f"{UI}/caller.py": "from .tiles import VALUE as direct\n"
            "from . import tiles\n"
            "from . import theme, tiles as renamed\n"
            "assert direct == tiles.VALUE == renamed.VALUE == theme.INK + 1 == 42\n",
            f"{UI}/views/relative.py": "from ..tiles import VALUE\nassert VALUE == 42\n",
            "check.py": "import sys\nsys.path.insert(0, 'src')\n"
            "from unittest.mock import patch as replace\n"
            "from unittest import mock\n"
            "from importlib import import_module\n"
            "import pytest\n"
            "import polyglotic_desktop.ui_next.tiles\n"
            "import polyglotic_desktop.ui_next.tiles as alias\n"
            "from polyglotic_desktop.ui_next.tiles import (\n"
            "    VALUE as number,  # keep me\n)\n"
            "from polyglotic_desktop.ui_next import (\n"
            "    tiles,  # module\n    theme as palette,\n)\n"
            "from polyglotic_desktop.ui_next import caller\n"
            "from polyglotic_desktop.ui_next.views import relative\n"
            "assert number == palette.INK + 1 == 42\n"
            "assert polyglotic_desktop.ui_next.tiles is alias is tiles\n"
            "assert import_module('polyglotic_desktop.ui_next.tiles') is alias\n"
            "with replace('polyglotic_desktop.ui_next.tiles.VALUE', 7):\n"
            "    assert alias.VALUE == 7\n"
            "with mock.patch(target='polyglotic_desktop.ui_next.tiles.VALUE', new=9):\n"
            "    assert alias.VALUE == 9\n"
            "with pytest.MonkeyPatch.context() as monkeypatch:\n"
            "    monkeypatch.setattr('polyglotic_desktop.ui_next.tiles.VALUE', 8)\n"
            "    assert tiles.VALUE == 8\n"
            "assert alias.VALUE == 42\n" + untouched,
        },
    )
    commit(repo, "callers")
    cli(repo, "move-only")
    git(repo, "commit", "-qm", "move")
    before = git(repo, "rev-parse", "HEAD")
    assert "check.py" in cli(repo, "rewrite", "--dry-run")
    assert git(repo, "status", "--porcelain") == ""
    cli(repo, "rewrite")
    assert git(repo, "rev-parse", "HEAD") == before
    assert git(repo, "diff", "--cached") == ""
    run(repo, sys.executable, "-IB", "check.py")
    caller = (repo / "check.py").read_bytes()
    assert caller.endswith(untouched.encode())
    assert b"VALUE as number,  # keep me\n" in caller and b"# module\n" in caller
    assert (repo / NEW).read_bytes().endswith(b"\r\nVALUE = INK + 1\r\n")


def test_rewrite_monkeypatch_context_alias(repo: Path) -> None:
    ordinary = (
        "class Recorder:\n"
        "    def setattr(self, name, value): return name\n"
        "patch = Recorder()\n"
        "assert patch.setattr('polyglotic_desktop.ui_next.tiles.VALUE', 9)"
        " == 'polyglotic_desktop.ui_next.tiles.VALUE'\n"
    )
    write(
        repo,
        {
            "check.py": "import sys\nsys.path.insert(0, 'src')\n"
            "import pytest\n"
            "from polyglotic_desktop.ui_next.views import cards\n"
            "assert cards.VALUE == 42\n"
            "with pytest.MonkeyPatch.context() as patch:\n"
            "    patch.setattr('polyglotic_desktop.ui_next.tiles.VALUE', 7)\n"
            "    assert cards.VALUE == 7\n"
            "    patch.delattr('polyglotic_desktop.ui_next.tiles.VALUE')\n"
            "    assert not hasattr(cards, 'VALUE')\n"
            "assert cards.VALUE == 42\n" + ordinary,
        },
    )
    commit(repo, "context caller")
    cli(repo, "move-only")
    git(repo, "commit", "-qm", "move")
    before = snapshot(repo)
    assert "check.py" in cli(repo, "rewrite", "--dry-run")
    assert snapshot(repo) == before
    assert git(repo, "status", "--porcelain") == ""
    cli(repo, "rewrite")
    assert (repo / "check.py").read_bytes().endswith(ordinary.encode())
    run(repo, sys.executable, "-IB", "check.py")
    commit(repo, "rewrite")
    assert cli(repo, "rewrite") == ""
    assert git(repo, "status", "--porcelain") == ""


def test_ambiguous_monkeypatch_context_leaves_tree_clean(repo: Path) -> None:
    write(
        repo,
        {
            "z.py": "import pytest\n"
            "with pytest.MonkeyPatch.context() as local:\n"
            "    local = other\n"
            "    local.setattr('polyglotic_desktop.ui_next.tiles.VALUE', 7)\n"
        },
    )
    commit(repo, "reassigned context receiver")
    cli(repo, "move-only")
    git(repo, "commit", "-qm", "move")
    before = snapshot(repo)
    error = cli(repo, "rewrite", ok=False)
    assert "z.py:4" in error and "ambiguous" in error
    assert snapshot(repo) == before
    assert git(repo, "status", "--porcelain") == ""


def test_rewrite_module_inventories(repo: Path) -> None:
    cold = "tests/budget_judge.py"
    drawing = "tests/ui_next/test_budget_judge.py"
    startup = "tests/test_start_imports.py"
    mro = "tests/test_mro.py"
    facades = "tools/facades.py"
    other = (
        'OTHER = "polyglotic_desktop.ui_next.tiles"\n'
        "def example():\n"
        '    FIRST_TIME_CACHES = (("polyglotic_desktop.ui_next.tiles", "_LOCAL"),)\n'
    )
    peer = '    ("polyglotic_desktop.ui_next.tiles_more", "_PEER"),\n)\n'
    caches = '(\n    ("polyglotic_desktop.ui_next.tiles", "_DRAWN"),  # keep\n' + peer
    moved = (
        '(\n    ("polyglotic_desktop.ui_next.views.cards", "_DRAWN"),  # keep\n' + peer
    )
    files = {
        cold: "FIRST_TIME_CACHES = " + caches + "DRAWING_CACHES = " + caches,
        drawing: "DRAWING_CACHES = " + caches,
        startup: 'DEFERRED_UI_AND_DIALOGS = ("polyglotic_desktop.ui_next.tiles",)\n',
        mro: 'MRO = {"polyglotic_desktop.ui_next.tiles.Canvas": ["Canvas", "Base"]}\n',
        facades: "SPLITS = {\n"
        '    "polyglotic_desktop.ui_next.tiles": "polyglotic_desktop.ui_next.theme",\n'
        '    "polyglotic_desktop.ui_next.panel": "polyglotic_desktop.ui_next.tiles",\n}\n',
    }
    unrelated = "".join(files.values())
    write(repo, {name: text + other for name, text in files.items()})
    write(repo, {"examples.py": unrelated})
    commit(repo, "module inventories")
    cli(repo, "move-only")
    git(repo, "commit", "-qm", "move")
    cli(repo, "rewrite")
    expected = {
        cold: "FIRST_TIME_CACHES = " + moved + "DRAWING_CACHES = " + caches,
        drawing: "DRAWING_CACHES = " + moved,
        startup: 'DEFERRED_UI_AND_DIALOGS = ("polyglotic_desktop.ui_next.views.cards",)\n',
        mro: 'MRO = {"polyglotic_desktop.ui_next.views.cards.Canvas": ["Canvas", "Base"]}\n',
        facades: "SPLITS = {\n"
        '    "polyglotic_desktop.ui_next.views.cards": "polyglotic_desktop.ui_next.theme",\n'
        '    "polyglotic_desktop.ui_next.panel": "polyglotic_desktop.ui_next.views.cards",\n}\n',
    }
    for name, text in expected.items():
        assert (repo / name).read_bytes() == (text + other).encode(), name
    assert (repo / "examples.py").read_bytes() == unrelated.encode()
    commit(repo, "rewrite")
    assert cli(repo, "rewrite") == ""
    assert git(repo, "status", "--porcelain") == ""


def test_rewrite_loaded_module_lookup(repo: Path) -> None:
    ordinary = (
        'mapping = {"polyglotic_desktop.ui_next.tiles": 42}\n'
        'assert mapping.get("polyglotic_desktop.ui_next.tiles") == 42\n'
        'assert sys.modules.get("polyglotic_desktop.ui_next.tiles.VALUE") is None\n'
        'assert sys.modules.get("polyglotic_desktop.ui_next.tiles" + "_more") is None\n'
    )
    write(
        repo,
        {
            "tests/conftest.py": "import sys\nsys.path.insert(0, 'src')\n"
            "from polyglotic_desktop.ui_next.views import cards\n"
            'assert sys.modules.get("polyglotic_desktop.ui_next.tiles") is cards\n'
            + ordinary,
        },
    )
    commit(repo, "loaded module lookup")
    cli(repo, "move-only")
    git(repo, "commit", "-qm", "move")
    cli(repo, "rewrite")
    run(repo, sys.executable, "-IB", "tests/conftest.py")
    assert (repo / "tests/conftest.py").read_bytes().endswith(ordinary.encode())


RETIRED = "tests/ui/test_retired_settings.py"
DISPLAY = "tests/ui_next/rules/test_instrument.py"


def check_guard_rewrite(repo: Path, file: str, before: str, expected: str) -> None:
    write(repo, {file: before, "examples.py": before})
    commit(repo, "guard and unrelated copy")
    cli(repo, "move-only")
    git(repo, "commit", "-qm", "move")
    cli(repo, "rewrite")
    assert (repo / file).read_bytes() == expected.encode()
    assert (repo / "examples.py").read_bytes() == before.encode()
    commit(repo, "rewrite")
    assert cli(repo, "rewrite") == ""
    assert git(repo, "status", "--porcelain") == ""


def test_rewrite_retired_setting_paths(repo: Path) -> None:
    peers = (
        '    "ui_next/theme.py": {"look.ink", "ui_next/tiles.py"},\n'
        '    "ui_next/tiles_more.py": {"look.detail"},\n'
        "}\n"
        "def example():\n"
        '    READ_HERE = {"ui_next/tiles.py": {"local"}}\n'
    )
    check_guard_rewrite(
        repo,
        RETIRED,
        'RUNTIME_WRITES = {"ui_next/tiles.py": {"Panel": {"ink"}}}\n'
        'READ_HERE = {"ui_next/tiles.py": {"preset"}}\n'
        "OTHER_USES = {'ui_next/tiles.py': FIELDS}  # ui_next/tiles.py\n"
        "RUNTIME_READS: dict[str, set[str]] = {\n"
        '    "ui_next/tiles.py": {"options.detail", "look.ink"},\n' + peers,
        'RUNTIME_WRITES = {"ui_next/views/cards.py": {"Panel": {"ink"}}}\n'
        'READ_HERE = {"ui_next/views/cards.py": {"preset"}}\n'
        "OTHER_USES = {'ui_next/views/cards.py': FIELDS}  # ui_next/tiles.py\n"
        "RUNTIME_READS: dict[str, set[str]] = {\n"
        '    "ui_next/views/cards.py": {"options.detail", "look.ink"},\n' + peers,
    )


@pytest.mark.parametrize("annotation", ["", ": dict[str, dict[str, set[str]]]"])
def test_runtime_write_paths_follow_surface_moves(repo: Path, annotation: str) -> None:
    second = (f"{UI}/labels.py", f"{UI}/views/tags.py")
    header = f"RUNTIME_WRITES{annotation} = {{\r\n"
    before = (
        header + '    "ui_next/tiles.py": {  # ui_next/tiles.py\r\n'
        '        "Panel": {"ink", "ui_next/labels.py"},\r\n'
        '        "ui_next/tiles.py": {"shade"},\r\n'
        "    },\r\n"
        '    "ui_next/theme.py": {"Palette": {"ink"}},\r\n'
        "    'ui_next/labels.py': {'replace(look)': {'ink', 'shade'}},\r\n"
        "}\r\n"
        'NOTE = "ui_next/tiles.py"\r\n'
        "def example():\r\n"
        '    RUNTIME_WRITES = {"ui_next/labels.py": {"Local": {"ink"}}}\r\n'
    )
    expected = (
        header + '    "ui_next/views/cards.py": {  # ui_next/tiles.py\r\n'
        '        "Panel": {"ink", "ui_next/labels.py"},\r\n'
        '        "ui_next/tiles.py": {"shade"},\r\n'
        "    },\r\n"
        '    "ui_next/theme.py": {"Palette": {"ink"}},\r\n'
        "    'ui_next/views/tags.py': {'replace(look)': {'ink', 'shade'}},\r\n"
        "}\r\n"
        'NOTE = "ui_next/tiles.py"\r\n'
        "def example():\r\n"
        '    RUNTIME_WRITES = {"ui_next/labels.py": {"Local": {"ink"}}}\r\n'
    )
    write(
        repo,
        {
            OLD: "VALUE = 1\n",
            second[0]: "TAG = 2\n",
            RETIRED: before,
            "peer.py": before,
        },
    )
    commit(repo, "write exceptions and peer")
    cli(repo, "move-only", *second)
    git(repo, "commit", "-qm", "move")
    original = snapshot(repo)
    assert cli(repo, "rewrite", *second, "--dry-run") == f"rewrite {RETIRED}\n"
    assert snapshot(repo) == original
    assert git(repo, "status", "--porcelain") == ""
    assert cli(repo, "rewrite", *second) == f"rewrite {RETIRED}\n"
    assert snapshot(repo) == {**original, RETIRED: expected.encode()}
    commit(repo, "rewrite")
    assert cli(repo, "rewrite", *second) == ""
    assert git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("destination_first", [False, True])
@pytest.mark.parametrize("options", [("--dry-run",), ()], ids=["preview", "apply"])
def test_runtime_write_path_collision_is_atomic(
    repo: Path, destination_first: bool, options: tuple[str, ...]
) -> None:
    entries = [
        '"ui_next/tiles.py": {"Panel": {"ink"}}',
        '"ui_next/views/cards.py": {"Card": {"shade"}}',
    ]
    if destination_first:
        entries.reverse()
    write(
        repo,
        {
            "caller.py": "from polyglotic_desktop.ui_next.tiles import VALUE\n",
            RETIRED: "RUNTIME_WRITES = {" + ", ".join(entries) + "}\n",
        },
    )
    commit(repo, "conflicting write exceptions and pending import")
    cli(repo, "move-only")
    git(repo, "commit", "-qm", "move")
    before = snapshot(repo)
    index = git(repo, "ls-files", "--stage")
    error = cli(repo, "rewrite", *options, ok=False)
    assert (
        RETIRED in error and "guard path collision at ui_next/views/cards.py" in error
    )
    assert snapshot(repo) == before
    assert git(repo, "ls-files", "--stage") == index
    assert git(repo, "status", "--porcelain") == ""


def test_rewrite_display_coverage_paths(repo: Path) -> None:
    start = (
        "def test_every_display_file_is_scanned():\n"
        '    note = "ui_next/tiles.py"\n'
        '    assert {"ui_next/tiles.py"} <= declared\n'
        '    assert {"ui_next/tiles.py"} == scanned\n'
        "    assert {\n"
    )
    end = (
        '        "ui_next/theme.py", "ui_next/tiles_more.py",\n'
        "    } <= scanned\n"
        "def another_test():\n"
        '    assert {"ui_next/tiles.py"} <= scanned\n'
    )
    check_guard_rewrite(
        repo,
        DISPLAY,
        start + '        "ui_next/tiles.py",  # keep\n' + end,
        start + '        "ui_next/views/cards.py",  # keep\n' + end,
    )


@pytest.mark.parametrize(
    ("file", "source"),
    [
        (RETIRED, 'READ_HERE = {"ui_next/tiles.py": A, "ui_next/views/cards.py": B}\n'),
        (
            DISPLAY,
            (
                "def test_every_display_file_is_scanned():\n"
                '    assert {"ui_next/views/cards.py", "ui_next/tiles.py"} <= scanned\n'
            ),
        ),
    ],
    ids=["retired", "display"],
)
def test_guard_path_collision_leaves_tree_clean(
    repo: Path, file: str, source: str
) -> None:
    write(repo, {file: source})
    commit(repo, "conflicting guard paths")
    cli(repo, "move-only")
    git(repo, "commit", "-qm", "move")
    before = snapshot(repo)
    error = cli(repo, "rewrite", ok=False)
    assert file in error and "collision" in error
    assert snapshot(repo) == before
    assert git(repo, "status", "--porcelain") == ""


def test_rewrite_covers_guard_files_once(repo: Path) -> None:
    deciding = "tests/ui_next/rules/deciding.json"
    rules = "tests/ui_next/rules/rules.toml"
    patch = "tests/test_patch_guard.py"
    inventory = "tools/scene_replay/deciding.py"
    literals = "tools/literals_baseline.json"
    machines = [
        "tools/ui_lab/goldens/a/design_baseline.json",
        "tools/ui_lab/goldens/b/design_baseline.json",
    ]
    note = 'note = "ui_next/tiles.py::paint"'
    title = 'name = "polyglotic_desktop.ui_next.tiles"\n'
    write(
        repo,
        {
            deciding: '{"deciding": [{"file": "ui_next/tiles.py", "choices": 4}],\n'
            ' "files": {"ui_next/tiles.py": {"lines": 19}}}\n',
            inventory: 'FILES = ("ui_next/tiles.py",)\nLATER = ("ui_next/theme.py",)\n',
            rules: '[[rule]]\ndecided = [\n { function = "ui_next/tiles.py::paint", '
            + note
            + " },\n]\n# ui_next/tiles.py::paint\n",
            "pyproject.toml": "[[tool.importlinter.contracts]]\n"
            + title
            + 'source_modules = [\n "polyglotic_desktop.ui_next.tiles", # keep\n]\n'
            'layers = ["misc | polyglotic_desktop.ui_next.tiles"]\n'
            'forbidden_modules = ["polyglotic_desktop.ui_next.tiles_more"]\n',
            patch: 'PATCH_MODULES = {"polyglotic_desktop.ui_next.tiles"}\n'
            'SITES = {"polyglotic_desktop.ui_next.tiles.paint"}\n'
            'text = "polyglotic_desktop.ui_next.tiles.paint"\n',
            literals: '{"ui_next/tiles.py":7}\n',
            **{
                p: '[\n "ui_next.tiles | type_scale | tiles (QLabel)"\n]\n'
                for p in machines
            },
        },
    )
    commit(repo, "guards")
    cli(repo, "move-only")
    git(repo, "commit", "-qm", "move")
    cli(repo, "rewrite")
    expected = {
        deciding: '{"deciding": [{"file": "ui_next/views/cards.py", "choices": 4}],\n'
        ' "files": {"ui_next/views/cards.py": {"lines": 19}}}\n',
        inventory: 'FILES = ("ui_next/views/cards.py",)\nLATER = ("ui_next/theme.py",)\n',
        rules: '[[rule]]\ndecided = [\n { function = "ui_next/views/cards.py::paint", '
        + note
        + " },\n]\n# ui_next/tiles.py::paint\n",
        "pyproject.toml": "[[tool.importlinter.contracts]]\n"
        + title
        + 'source_modules = [\n "polyglotic_desktop.ui_next.views.cards", # keep\n]\n'
        'layers = ["misc | polyglotic_desktop.ui_next.views.cards"]\n'
        'forbidden_modules = ["polyglotic_desktop.ui_next.tiles_more"]\n',
        patch: 'PATCH_MODULES = {"polyglotic_desktop.ui_next.views.cards"}\n'
        'SITES = {"polyglotic_desktop.ui_next.views.cards.paint"}\n'
        'text = "polyglotic_desktop.ui_next.tiles.paint"\n',
        literals: '{"ui_next/views/cards.py":7}\n',
        **{
            p: '[\n "ui_next.views.cards | type_scale | tiles (QLabel)"\n]\n'
            for p in machines
        },
    }
    for name, text in expected.items():
        assert (repo / name).read_bytes() == text.encode(), name
    commit(repo, "references")
    first = snapshot(repo)
    cli(repo, "rewrite")
    assert snapshot(repo) == first
    assert git(repo, "status", "--porcelain") == ""


def test_invalid_plan_leaves_tree_unchanged(repo: Path) -> None:
    theme = f"{UI}/theme.py"
    write(repo, {f"{UI}/used.py": "thing = None\n"})
    commit(repo, "occupied")
    before = snapshot(repo)
    for extra, reason in [
        ((theme, NEW), "duplicate"),
        ((theme, f"{UI}/used.py"), "used.py"),
        ((theme, f"{UI}/__init__.py"), "__init__"),
        ((theme, f"{UI}/used/blocked.py"), "used"),
        ((f"{UI}/missing.py", f"{UI}/other.py"), "missing.py"),
        ((theme, "src/../../escape.py"), "escape.py"),
    ]:
        assert reason in cli(repo, "move-only", *extra, ok=False)
        assert snapshot(repo) == before
        assert git(repo, "status", "--porcelain") == ""
    assert "theme.py" in run(
        repo, sys.executable, "-IB", str(CLI), "move-only", OLD, theme, ok=False
    )
    assert snapshot(repo) == before
    write(repo, {theme: "INK = 0\n"})
    dirty = snapshot(repo)
    status = git(repo, "status", "--porcelain")
    assert "clean" in cli(repo, "move-only", ok=False)
    assert git(repo, "status", "--porcelain") == status
    assert snapshot(repo) == dirty
    write(repo, {"z.py": "from polyglotic_desktop.ui_next import *\n"})
    commit(repo, "ambiguous")
    cli(repo, "move-only")
    git(repo, "commit", "-qm", "move")
    moved = snapshot(repo)
    assert "z.py:1" in cli(repo, "rewrite", ok=False)
    assert snapshot(repo) == moved
    assert git(repo, "status", "--porcelain") == ""
    write(
        repo,
        {
            "z.py": "from unittest.mock import patch\n"
            "patch(f'polyglotic_desktop.ui_next.tiles.{name}')\n"
        },
    )
    commit(repo, "dynamic")
    assert "z.py:2" in cli(repo, "rewrite", ok=False)
    assert git(repo, "status", "--porcelain") == ""
    write(
        repo,
        {"z.py": "from polyglotic_desktop import ui_next as ui\nx = ui.tiles.VALUE\n"},
    )
    commit(repo, "indirect access")
    assert "z.py:2" in cli(repo, "rewrite", ok=False)
    assert git(repo, "status", "--porcelain") == ""
    write(
        repo,
        {
            "z.py": "",
            "tools/literals_baseline.json": '{"ui_next/tiles.py":3, "ui_next/views/cards.py":1}\n',
        },
    )
    commit(repo, "colliding budgets")
    assert "literals_baseline.json" in cli(repo, "rewrite", ok=False)
    assert git(repo, "status", "--porcelain") == ""
