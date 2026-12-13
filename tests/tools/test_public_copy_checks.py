"""`tools/public_copy_checks.py`: CI's Checks (Linux) on the public copy's
machines, sent and waited for from the light runner (polyglotic-hq 981).
What goes public is remote_test.py's tree and no more, scanned first; the
token never reaches a command line or the storage an artifact redirects
to; a failed test, a missing report or a missing secret is never a pass.
A stand-in GitHub here; the real one was run by hand (981's report)."""

import base64
import io
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import zipfile
import zlib
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from tools import public_copy_checks as checks


@pytest.fixture(autouse=True)
def _synthetic_public_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(checks, "PUBLIC", "example/public-copy")


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


def repo(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True)
    git(root, "init", "-q")
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    git(
        root,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "commit",
        "-q",
        "-m",
        "x",
    )
    return root


class StandIn:
    """GitHub's API as the tool calls it: answers by (method, path) prefix,
    every call recorded."""

    def __init__(self, answers: dict[tuple[str, str], Any]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, path, body))
        for (m, prefix), answer in self.answers.items():
            if m == method and path.startswith(prefix):
                return answer(path) if callable(answer) else answer
        return None

    def read(self, path: str) -> Any:
        return self.call("GET", path)

    def quietly(self, method: str, path: str) -> None:
        self.call(method, path)


def stand_in(answers: dict[tuple[str, str], Any]) -> Any:
    """A StandIn where the tool wants its GitHub."""
    return StandIn(answers)


def decoded(plan: checks.Plan) -> dict[str, Any]:
    return json.loads(zlib.decompress(base64.b64decode(plan.encoded())))


def test_the_plan_runs_every_test_file_once_in_pytests_order(tmp_path: Path) -> None:
    files = {
        "tests/test_a.py": "x" * 9000,
        "tests/test_schema_versions.py": "x",
        "tests/tools/test_b.py": "x" * 3000,
        "tests/ui_next/test_c.py": "x" * 6000,
        "tests/ui_next/test_d.py": "x" * 6000,
        "tests/helper.py": "x",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    plan = checks.make_plan(tmp_path, 4, {}, 2, {})
    slices = [args for machine in plan.shards for args in machine]
    flat = [arg for args in slices for arg in args]
    assert flat == [
        "tests/test_a.py",
        "tests/tools/test_b.py",
        "tests/ui_next/test_c.py",
        "tests/ui_next/test_d.py",
    ]  # contiguous, once each; no schema test (the copy has no tags), no helper
    assert len(plan.shards) == 2 and all(len(m) == 2 for m in plan.shards)
    assert decoded(plan) == {"common": [], "shards": plan.shards}


def test_a_long_file_with_known_tests_is_cut_by_its_tests(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_long.py").write_text("x", encoding="utf-8")
    (tmp_path / "tests/test_short.py").write_text("x", encoding="utf-8")
    nodes = {
        "tests/test_long.py": [[f"tests/test_long.py::t{i}", 10.0] for i in range(4)]
    }
    times = {"tests/test_long.py": 40.0, "tests/test_short.py": 1.0}
    plan = checks.make_plan(tmp_path, 2, times, 1, nodes)
    first, second = (machine[0] for machine in plan.shards)
    assert first[0] == second[0] == "tests/test_long.py"
    assert "--deselect" in first and "--deselect" in second
    kept_first = {f"tests/test_long.py::t{i}" for i in range(4)} - set(first)
    kept_second = {f"tests/test_long.py::t{i}" for i in range(4)} - set(second)
    assert kept_first.isdisjoint(kept_second)  # each test runs in one slice


def _collected(root: Path, plan: checks.Plan) -> list[str]:
    """Run every encoded pytest invocation as remote-test.yml does."""
    found: list[str] = []
    for machine in plan.shards:
        for arguments in machine:
            done = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "--collect-only",
                    "-q",
                    *plan.common,
                    *arguments,
                ],
                cwd=root,
                env={**os.environ, "PYTHONPATH": str(checks.ROOT)},
                capture_output=True,
                text=True,
                check=False,
            )
            assert done.returncode == 0, done.stdout + done.stderr
            found += [line for line in done.stdout.splitlines() if "::" in line]
    return found


def test_ordinary_and_timing_plans_execute_as_one_disjoint_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mixed files, duplicate parameter IDs, unknown times, and an empty shard."""
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers = timing: wall clock\n")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_a_mixed.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('value', ['same', 'other'])\n"
        "def test_functional(value): assert value\n"
        "@pytest.mark.timing\n"
        "@pytest.mark.parametrize('value', ['same', 'other'])\n"
        "def test_budget(value): assert value\n"
    )
    (tests / "test_b_duplicate.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('value', ['same', 'other'])\n"
        "def test_functional(value): assert value\n"
    )
    # Large enough to occupy an ordinary shard by itself, while selecting no case.
    (tests / "test_c_timing_only.py").write_text(
        "import pytest\n@pytest.mark.timing\ndef test_only_budget(): assert True\n"
        + "# pad\n" * 500
    )
    monkeypatch.setattr(checks, "SHARDS", 3)
    monkeypatch.setattr(checks, "PROCESSES", 1)
    plans = checks.test_plans(tmp_path, {}, {})  # unknown timing cache
    ordinary = _collected(tmp_path, plans["tests"])
    timing = _collected(tmp_path, plans["timing"])
    full = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "tests"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    all_ids = [line for line in full.stdout.splitlines() if "::" in line]
    assert len(ordinary) == 4 and len(timing) == 3 and len(all_ids) == 7
    assert set(ordinary).isdisjoint(timing)
    assert sorted(ordinary + timing) == sorted(all_ids)
    assert len(ordinary + timing) == len(set(ordinary + timing))  # none ran twice
    assert plans["timing"].processes == checks.TIMING_PROCESSES == 1


def test_an_entirely_empty_timing_plan_succeeds_but_errors_and_failures_do_not(
    tmp_path: Path,
) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers = timing: wall clock\n")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_plain.py").write_text("def test_plain(): assert True\n")
    assert _collected(tmp_path, checks.test_plans(tmp_path, {}, {})["timing"]) == []
    plugin = str(Path(checks.__file__).with_name("pytest_empty_ok.py"))
    base = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "tools.pytest_empty_ok",
        "--empty-selection-ok",
    ]
    env = {**os.environ, "PYTHONPATH": str(Path(plugin).parents[1])}
    (tests / "test_plain.py").write_text("def test_plain(): assert False\n")
    assert (
        subprocess.run([*base, "tests"], cwd=tmp_path, env=env, check=False).returncode
        == 1
    )
    (tests / "test_broken.py").write_text("this is not python\n")
    assert (
        subprocess.run([*base, "tests"], cwd=tmp_path, env=env, check=False).returncode
        == 2
    )


def test_the_static_checks_are_one_machines_commands() -> None:
    plan = checks.static_plan()
    data = decoded(plan)
    assert data["each"] == "{}" and data["processes"] == 1
    assert data["shards"] == [list(checks.STATIC)]
    assert checks.missing_reports(plan, []) == ["0"]


def test_the_public_tree_leaves_out_what_a_public_copy_never_carries(
    tmp_path: Path,
) -> None:
    root = repo(
        tmp_path / "r",
        {
            "src/a.py": "a = 1\n",
            "CLAUDE.md": "agent notes\n",
            "AGENTS.md": "agent notes\n",
            ".claude/settings.json": "{}\n",
            ".github/dependabot.yml": "x\n",
            ".github/workflows/ci.yml": "x\n",
        },
    )
    (root / "untracked.txt").write_text("a note at the root\n", encoding="utf-8")
    work = tmp_path / "w"
    work.mkdir()
    tree = checks.public_tree(root, work)
    names = git(root, "ls-tree", "-r", "--name-only", tree).splitlines()
    assert names == [".github/workflows/ci.yml", "src/a.py"]
    assert (
        git(root, "status", "--porcelain") == "?? untracked.txt"
    )  # its index unchanged


def scanned(tmp_path: Path, files: dict[str, str], gitleaks_code: int = 0) -> None:
    root = repo(tmp_path / "r", files)
    work = tmp_path / "w"
    work.mkdir()
    tree = checks.public_tree(root, work)
    real = subprocess.run

    def run(command: list[str], **kwargs: Any) -> Any:
        if command[0] == "gitleaks-stand-in":
            return subprocess.CompletedProcess(
                command, gitleaks_code, "leak: src/a.py", ""
            )
        return real(command, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(checks.subprocess, "run", run)
        checks.scan(
            root,
            tree,
            work,
            "gitleaks-stand-in",
            re.compile("ex owner|exowner", re.IGNORECASE),
        )


def test_the_owners_details_stop_the_push_and_are_never_printed(tmp_path: Path) -> None:
    with pytest.raises(checks.CheckError) as raised:
        scanned(tmp_path, {"src/a.py": "a = 1\n", "docs/b.md": "by Ex Owner\n"})
    assert "docs/b.md" in str(raised.value) and "Ex Owner" not in str(raised.value)
    scanned(tmp_path / "clean", {"src/a.py": "a = 1\n"})  # nothing found: no error


def test_a_gitleaks_finding_stops_the_push(tmp_path: Path) -> None:
    with pytest.raises(checks.CheckError, match="gitleaks"):
        scanned(tmp_path, {"src/a.py": "a = 1\n"}, gitleaks_code=1)


def test_no_secret_no_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails closed: without a target repo or the owner's patterns nothing is pushed."""
    monkeypatch.setenv("PUBLIC_COPY_TOKEN", "t")
    monkeypatch.setenv("GITLEAKS", "g")
    monkeypatch.delenv("PUBLIC_COPY_SCAN", raising=False)
    with pytest.raises(checks.CheckError, match="PUBLIC_COPY_SCAN not set"):
        checks.settings()
    monkeypatch.setenv("PUBLIC_COPY_SCAN", "a|b")
    assert checks.settings()[0] == "t"
    monkeypatch.setattr(checks, "PUBLIC", "")
    monkeypatch.delenv("PUBLIC_COPY_REPO", raising=False)
    with pytest.raises(checks.CheckError, match="PUBLIC_COPY_REPO not set"):
        checks.settings()
    monkeypatch.setenv("PUBLIC_COPY_REPO", "example/other")
    assert checks.public_repo() == "example/other"
    assert checks.settings()[0] == "t"


def test_the_token_goes_to_git_through_its_environment_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[list[str], dict[str, str]]] = []

    def run(command: list[str], **kwargs: Any) -> Any:
        seen.append((command, kwargs["env"]))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(checks.subprocess, "run", run)
    checks.push(
        Path("."),
        "abc",
        ["remote-test/ci-x-tests", "remote-test/ci-x-static"],
        "s3cret",
    )
    ((command, env),) = seen
    assert not any("s3cret" in arg for arg in command)
    assert command[-2:] == [
        "abc:refs/heads/remote-test/ci-x-tests",
        "abc:refs/heads/remote-test/ci-x-static",
    ]
    header = env["GIT_CONFIG_VALUE_0"].removeprefix("AUTHORIZATION: basic ")
    assert base64.b64decode(header).decode() == "x-access-token:s3cret"
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"


def test_a_run_is_found_by_its_id_or_else_by_its_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(checks.time, "sleep", lambda s: None)
    dispatches = ("POST", f"/repos/{checks.PUBLIC}/actions/workflows/")
    github = stand_in({dispatches: {"workflow_run_id": 7, "run_url": "x"}})
    assert checks.start(github, "remote-test/b", checks.static_plan()) == 7
    body = github.calls[0][2]
    assert body["ref"] == "main" and body["inputs"]["ref"] == "remote-test/b"
    assert body["inputs"]["os"] == "linux" and body["inputs"]["shards"] == "[0]"
    runs = {
        "workflow_runs": [
            {"id": 5, "display_title": "other"},
            {"id": 9, "display_title": "remote-test/b"},
        ]
    }
    older = stand_in(
        {dispatches: None, ("GET", f"/repos/{checks.PUBLIC}/actions/workflows/"): runs}
    )
    assert checks.start(older, "remote-test/b", checks.static_plan()) == 9


def junit(cases: str) -> bytes:
    return f"<testsuites><testsuite>{cases}</testsuite></testsuites>".encode()


def zipped(name: str, data: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, data)
    return buffer.getvalue()


def test_reports_come_back_without_the_token_and_are_deleted(tmp_path: Path) -> None:
    report = junit(
        '<testcase file="tests/test_a.py" classname="tests.test_a" name="t" time="1"/>'
    )
    artifacts = f"/repos/{checks.PUBLIC}/actions/artifacts/"
    github = stand_in({
        ("GET", f"/repos/{checks.PUBLIC}/actions/runs/3/artifacts"): {"artifacts": [{"id": 11}]},
        ("GET", artifacts): {"location": "https://storage.example/blob?sig=1"},
    })  # fmt: skip
    fetched: list[str] = []

    def download(url: str) -> bytes:
        fetched.append(url)  # a plain download: GitHub's token isn't passed to it
        return zipped("junit-0-1.xml", report)

    found = checks.fetch_reports(github, 3, tmp_path, download)
    assert [p.name for p in found] == ["junit-0-1.xml"]
    assert fetched == ["https://storage.example/blob?sig=1"]
    assert ("DELETE", artifacts + "11", None) in github.calls


def test_the_token_isnt_sent_after_a_redirect() -> None:
    """The API's artifact link answers 302 to storage: the tool reads the
    Location itself instead of following it with the token."""
    sent: list[Any] = []

    def opener(request: Any, timeout: float) -> Any:
        sent.append(request)
        headers = Message()
        headers["Location"] = "https://s/x"
        raise urllib.error.HTTPError(request.full_url, 302, "Found", headers, None)

    github = checks.GitHub("tok", opener)
    assert github.call("GET", "/repos/x/actions/artifacts/1/zip") == {
        "location": "https://s/x"
    }
    assert len(sent) == 1 and sent[0].get_header("Authorization") == "Bearer tok"


def test_a_failure_or_a_missing_report_is_never_a_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    passing = tmp_path / "junit-0-0.xml"
    passing.write_bytes(
        junit(
            '<testcase file="tests/test_a.py" classname="tests.test_a" name="t" time="2"/>'
        )
    )
    failing = tmp_path / "junit-0.xml"
    failing.write_bytes(junit(
        '<testcase classname="each" name="uv run --no-sync mypy" file="each" time="9">'
        '<failure message="exit 1">src/x.py:1: error: no</failure></testcase>'
    ))  # fmt: skip
    results = checks.read_reports([passing])
    assert checks.report(results, []) == 0
    assert checks.report(results, ["tests 0-1"]) == 1
    results = checks.read_reports([failing], results)
    assert checks.report(results, []) == 1
    said = capsys.readouterr().out
    assert (
        "FAILED each::uv run --no-sync mypy - exit 1" in said
        and "src/x.py:1: error: no" in said
    )
    assert checks.summary(results, []) == "1 failed, 1 passed"


def test_missing_reports_name_the_failed_step_and_show_its_log_tail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    timing = tmp_path / "junit-0.xml"
    timing.write_bytes(
        junit(
            '<testcase file="tests/test_t.py" classname="tests.test_t" name="b" time="1">'
            '<failure message="over its 8 ms (any one run 20 ms)">slow</failure>'
            "</testcase>"
        )
    )
    plan = checks.Plan([], [["uv run pytest"]], each="{}")
    missing = [f"static {name}" for name in checks.missing_reports(plan, [])]
    jobs = {
        "jobs": [
            {
                "id": 91,
                "name": "linux 0",
                "conclusion": "failure",
                "html_url": "https://github.example/public/jobs/91",
                "steps": [
                    {"name": "Set up job", "conclusion": "success"},
                    {"name": "Install Qt libraries", "conclusion": "failure"},
                ],
            }
        ]
    }
    secret = "not-labelled-as-a-secret-7a912"
    arbitrary = "private workflow input supplied by a caller"
    github = stand_in(
        {
            ("GET", f"/repos/{checks.PUBLIC}/actions/runs/8/jobs"): jobs,
            ("GET", f"/repos/{checks.PUBLIC}/actions/jobs/91/logs"): (
                f"last setup output: {secret}\n{arbitrary}\n"
                "Error: Process completed with exit code 100.\n"
            ),
        }
    )

    checks.diagnose_missing_reports(github, {"static": 8}, missing)
    results = checks.read_reports([timing])
    assert checks.report(results, missing) == 1
    said = capsys.readouterr().out
    assert "NO REPORT static 0" in said
    assert "linux 0" in said and "Install Qt libraries" in said
    assert "https://github.example/public/jobs/91" in said
    assert "process exit code 100" in said
    assert secret not in said and arbitrary not in said
    assert "Over a timing budget" in said

    def diagnostic_failure(path: str) -> Any:
        raise http_error(503)

    broken = stand_in(
        {("GET", f"/repos/{checks.PUBLIC}/actions/runs/8/jobs"): diagnostic_failure}
    )
    checks.diagnose_missing_reports(broken, {"static": 8}, missing)
    assert checks.report(checks.Results(), missing) == 1


def test_the_times_are_kept_for_the_next_cut(tmp_path: Path) -> None:
    results = checks.Results(
        file_times={"tests/test_a.py": 70.0, "each": 9.0},
        node_times={"tests/test_a.py::t1": 30.0, "tests/test_a.py::t2": 40.0},
    )
    checks.remember(results, tmp_path / "times.json", tmp_path / "nodes.json")
    assert checks.load(tmp_path / "times.json") == {"tests/test_a.py": 70.0}
    assert checks.load(tmp_path / "nodes.json") == {
        "tests/test_a.py": [
            ["tests/test_a.py::t1", 30.0],
            ["tests/test_a.py::t2", 40.0],
        ]
    }


def test_waiting_ends_when_every_run_has(monkeypatch: pytest.MonkeyPatch) -> None:
    looks = {"n": 0}

    def status(path: str) -> dict[str, str]:
        looks["n"] += 1
        return {"status": "completed" if looks["n"] > 2 else "in_progress"}

    github = stand_in({
        ("GET", f"/repos/{checks.PUBLIC}/actions/runs/1/jobs"): {"jobs": [{"name": "linux 0", "status": "completed", "conclusion": "success"}]},
        ("GET", f"/repos/{checks.PUBLIC}/actions/runs/2/jobs"): {"jobs": []},
        ("GET", f"/repos/{checks.PUBLIC}/actions/runs/"): status,
    })  # fmt: skip
    slept: list[float] = []
    checks.wait(github, {"tests": 1, "static": 2}, slept.append)
    assert slept == [checks.POLL_S]


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://api.github.test/run", code, "error", Message(), None
    )


def test_wait_treats_two_404s_as_not_ready(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    good_jobs = {
        "jobs": [
            {},
            {"name": "not-ready"},
            {"status": "queued"},
            {"name": "linux 0", "status": "completed", "conclusion": "success"},
        ]
    }
    # 1997: the run is read first and its jobs only once it completes - a
    # 404 on each, then both answer: still two looks not ready
    jobs_answers: list[Any] = [http_error(404), good_jobs]
    run_answers: list[Any] = [
        http_error(404),
        {"status": "completed"},
        {"status": "completed"},
    ]

    def jobs(path: str) -> Any:
        answer = jobs_answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def run(path: str) -> Any:
        answer = run_answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(checks.time, "monotonic", lambda: 0.0)
    github = stand_in({
        ("GET", f"/repos/{checks.PUBLIC}/actions/runs/1/jobs"): jobs,
        ("GET", f"/repos/{checks.PUBLIC}/actions/runs/1"): run,
    })  # fmt: skip
    slept: list[float] = []
    checks.wait(github, {"tests": 1}, slept.append)
    assert slept == [checks.POLL_S, checks.POLL_S]
    assert "tests / linux 0: success" in capsys.readouterr().out


def test_wait_treats_a_non_object_jobs_answer_as_not_ready(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers: list[Any] = [
        None,
        {"jobs": [{"name": "linux 0", "status": "completed", "conclusion": "success"}]},
    ]
    monkeypatch.setattr(checks.time, "monotonic", lambda: 0.0)
    github = stand_in({
        ("GET", f"/repos/{checks.PUBLIC}/actions/runs/1/jobs"): lambda path: answers.pop(0),
        ("GET", f"/repos/{checks.PUBLIC}/actions/runs/1"): {"status": "completed"},
    })  # fmt: skip
    checks.wait(github, {"tests": 1}, lambda seconds: None)
    assert "tests / linux 0: success" in capsys.readouterr().out


def test_wait_rejects_a_run_missing_past_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = iter((0.0, 0.0, checks.MISSING_S + 1))
    monkeypatch.setattr(checks.time, "monotonic", lambda: next(now))

    def missing(path: str) -> Any:
        raise http_error(404)

    github = stand_in(
        {
            ("GET", f"/repos/{checks.PUBLIC}/actions/runs/7/jobs"): missing,
            # 1997: each look reads the run first
            ("GET", f"/repos/{checks.PUBLIC}/actions/runs/7"): missing,
        }
    )
    with pytest.raises(checks.CheckError, match="tests.*7"):
        checks.wait(github, {"tests": 7}, lambda seconds: None)


@pytest.mark.parametrize("code", [401, 403])
def test_wait_does_not_hide_an_authentication_error(code: int) -> None:
    def denied(path: str) -> Any:
        raise http_error(code)

    github = stand_in(
        {
            ("GET", f"/repos/{checks.PUBLIC}/actions/runs/1/jobs"): denied,
            # 1997: each look reads the run first
            ("GET", f"/repos/{checks.PUBLIC}/actions/runs/1"): denied,
        }
    )
    with pytest.raises(urllib.error.HTTPError) as raised:
        checks.wait(github, {"tests": 1}, lambda seconds: None)
    assert raised.value.code == code


def polls_until_done(after: int) -> tuple[Any, dict[str, int]]:
    """A stand-in GitHub with three plans pending for `after` reads of each
    run, then completed; the calls counted by kind."""
    looks: dict[str, int] = {}

    def run(path: str) -> dict[str, str]:
        run_id = path.rsplit("/", 1)[1]
        looks[run_id] = looks.get(run_id, 0) + 1
        return {"status": "completed" if looks[run_id] > after else "in_progress"}

    jobs = {
        "jobs": [{"name": "linux 0", "status": "completed", "conclusion": "success"}]
    }
    answers: dict[tuple[str, str], Any] = {}
    for run_id in (1, 2, 3):
        answers["GET", f"/repos/{checks.PUBLIC}/actions/runs/{run_id}/jobs"] = jobs
    answers["GET", f"/repos/{checks.PUBLIC}/actions/runs/"] = run
    return stand_in(answers), looks


def counted(github: Any) -> dict[str, int]:
    """Run reads and jobs reads, one count per plan."""
    counts: dict[str, int] = {}
    for _, path, _ in github.calls:
        kind = "jobs" if "/jobs" in path else "run"
        run_id = path.split("/actions/runs/")[1].split("/")[0]
        counts[f"{kind} {run_id}"] = counts.get(f"{kind} {run_id}", 0) + 1
    return counts


def test_a_pending_run_costs_one_call_a_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """1997: each poll reads the run alone; its jobs on completion and now
    and then for progress."""
    monkeypatch.setattr(checks.time, "monotonic", lambda: 0.0)
    github, _ = polls_until_done(26)
    slept: list[float] = []
    checks.wait(github, {"tests": 1, "static": 2, "timing": 3}, slept.append)
    counts = counted(github)
    for run_id in (1, 2, 3):
        assert counts[f"run {run_id}"] == 27, counts
        assert counts[f"jobs {run_id}"] <= 6, counts
    assert slept == [checks.POLL_S] * 26


def test_a_twenty_minute_wait_stays_under_a_hundred_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1997: at the shipped `POLL_S`, three plans for 20 minutes cost under
    100 calls (at 20 s and two calls a plan a poll, about 360)."""
    monkeypatch.setattr(checks.time, "monotonic", lambda: 0.0)
    sleeps = int(20 * 60 // checks.POLL_S)  # the sleeps a 20-minute wait holds
    github, _ = polls_until_done(sleeps)
    checks.wait(github, {"tests": 1, "static": 2, "timing": 3}, lambda seconds: None)
    assert len(github.calls) < 100, len(github.calls)


def test_job_lines_still_arrive_when_a_run_completes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """1997: a run completing between progress reads still says each job,
    once."""
    monkeypatch.setattr(checks.time, "monotonic", lambda: 0.0)
    statuses = ["in_progress", "in_progress", "completed"]
    github = stand_in({
        ("GET", f"/repos/{checks.PUBLIC}/actions/runs/1/jobs"): {"jobs": [
            {"name": "linux 0", "status": "completed", "conclusion": "success"},
            {"name": "linux 1", "status": "completed", "conclusion": "failure"},
        ]},
        ("GET", f"/repos/{checks.PUBLIC}/actions/runs/1"): lambda path: {"status": statuses.pop(0)},
    })  # fmt: skip
    checks.wait(github, {"tests": 1}, lambda seconds: None)
    out = capsys.readouterr().out
    assert out.count("tests / linux 0: success") == 1, out
    assert out.count("tests / linux 1: failure") == 1, out


def limited(code: int, **headers: str) -> urllib.error.HTTPError:
    """GitHub's answer to a call over its rate limit (or not, without the headers)."""
    message = Message()
    for name, value in headers.items():
        message[name.replace("_", "-")] = value
    return urllib.error.HTTPError(
        "https://api.github.test/x", code, "limited", message, None
    )


def answering(*answers: Any) -> tuple[Any, list[Any]]:
    """An opener that raises or answers each of `answers` in turn."""
    sent: list[Any] = []

    def opener(request: Any, timeout: float) -> Any:
        sent.append(request)
        answer = answers[len(sent) - 1]
        if isinstance(answer, BaseException):
            raise answer
        return io.BytesIO(json.dumps(answer).encode())

    return opener, sent


def paused(monkeypatch: pytest.MonkeyPatch, now: float = 1_000.0) -> list[float]:
    """The pauses `GitHub.read` takes, recorded instead of slept; the clock at `now`."""
    slept: list[float] = []
    monkeypatch.setattr(checks.time, "sleep", slept.append)
    monkeypatch.setattr(checks.time, "time", lambda: now)
    return slept


def test_a_rate_limited_read_waits_for_the_reset_and_then_answers(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    slept = paused(monkeypatch)
    opener, sent = answering(
        limited(403, X_RateLimit_Remaining="0", X_RateLimit_Reset="1090"),
        {"status": "completed"},
    )
    github = checks.GitHub("t", opener=opener)
    assert github.read("/repos/x/actions/runs/1") == {"status": "completed"}
    assert slept == [91] and len(sent) == 2
    assert "GitHub's rate limit: again in 91 s" in capsys.readouterr().out


def test_a_429_waits_for_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    slept = paused(monkeypatch)
    opener, _ = answering(limited(429, Retry_After="30"), {"ok": 1})
    assert checks.GitHub("t", opener=opener).read("/x") == {"ok": 1}
    assert slept == [30]


def test_wait_ends_green_after_a_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    slept = paused(monkeypatch)
    monkeypatch.setattr(checks.time, "monotonic", lambda: 0.0)
    runs: list[Any] = [
        limited(403, X_RateLimit_Remaining="0", X_RateLimit_Reset="1059"),
        {"status": "completed"},
    ]

    def opener(request: Any, timeout: float) -> Any:
        answer: Any = (
            {"jobs": []} if request.full_url.endswith("per_page=50") else runs.pop(0)
        )
        if isinstance(answer, BaseException):
            raise answer
        return io.BytesIO(json.dumps(answer).encode())

    checks.wait(checks.GitHub("t", opener=opener), {"tests": 1}, lambda seconds: None)
    assert slept == [60] and runs == []


def test_a_403_without_rate_limit_headers_still_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slept = paused(monkeypatch)
    opener, _ = answering(limited(403), {"ok": 1})
    with pytest.raises(urllib.error.HTTPError) as raised:
        checks.GitHub("t", opener=opener).read("/x")
    assert raised.value.code == 403 and slept == []


def test_a_wait_ended_by_its_limit_names_the_rate_limit_it_met(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1997: when `WAIT_S` ends a wait that met a rate limit, it says so."""
    paused(monkeypatch)
    now = iter((0.0, checks.WAIT_S + 1.0))
    monkeypatch.setattr(checks.time, "monotonic", lambda: next(now))
    runs: list[Any] = [limited(429, Retry_After="5"), {"status": "in_progress"}]

    def opener(request: Any, timeout: float) -> Any:
        answer: Any = runs.pop(0) if runs else {"status": "in_progress"}
        if isinstance(answer, BaseException):
            raise answer
        return io.BytesIO(json.dumps(answer).encode())

    with pytest.raises(checks.CheckError, match="rate limit"):
        checks.wait(checks.GitHub("t", opener=opener), {"tests": 1}, lambda s: None)


def test_clean_up_cancels_a_run_still_going_and_deletes_the_branches() -> None:
    github = stand_in({
        ("GET", f"/repos/{checks.PUBLIC}/actions/runs/4/artifacts"): {"artifacts": []},
        ("GET", f"/repos/{checks.PUBLIC}/actions/runs/4"): {"status": "in_progress"},
    })  # fmt: skip
    checks.clean_up(
        github, {"runs": {"tests": 4}, "branches": ["remote-test/ci-a-tests"]}
    )
    assert (
        "POST",
        f"/repos/{checks.PUBLIC}/actions/runs/4/cancel",
        None,
    ) in github.calls
    assert (
        "DELETE",
        f"/repos/{checks.PUBLIC}/git/refs/heads/remote-test/ci-a-tests",
        None,
    ) in github.calls


def test_what_leaves_is_what_remote_test_sends() -> None:
    """The same rules as polyglotic-hq's scripts/remote_test.py (its
    LEFT_OUT and NOT_REMOTE, 2026-11-27), which this repo can't read: a
    change to one is a change to both."""
    assert checks.LEFT_OUT == (
        "CLAUDE.md",
        "AGENTS.md",
        ".claude/",
        ".cursor/",
        ".github/dependabot.yml",
    )
    assert checks.NOT_REMOTE == ("tests/test_schema_versions.py",)


def test_a_missed_timing_budget_is_listed_not_failed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """As remote_test.py: GitHub's VMs are noisier than this PC (565), and
    the train's own runners judge the budgets."""
    path = tmp_path / "junit-0-0.xml"
    path.write_bytes(
        junit(
            '<testcase file="tests/test_t.py" classname="tests.test_t" name="b" time="1">'
            '<failure message="the frame took 30 ms, over its 8.0 ms (any one run)">'
            "x</failure></testcase>"
        )
    )
    results = checks.read_reports([path])
    assert checks.report(results, []) == 0
    assert "Over a timing budget" in capsys.readouterr().out
    assert checks.summary(results, []) == "0 passed, 1 over budget"


def test_a_missed_budget_whose_message_pytest_shortened_is_listed_not_failed(
    tmp_path: Path,
) -> None:
    """polyglotic-hq 1004: pytest shortens a failure's `message` attribute
    (about 500 characters), and a known debt's words come first (`tests/
    budget_debts.py`), so the look drag's "over its 8 ms (any one run" was
    cut off and failed five pull requests on the 0.1.13 train. The budget's
    words are read from the report's E lines too; another failure that
    only mentions a budget elsewhere in its report still fails."""
    debt = "worse than its known debt's ceiling of 10 ms (" + "measured " * 60 + "): "
    said = (
        f"AssertionError: {debt}frame over its 8 ms (any one run 50 ms) in both tries"
    )
    shortened = said[:480] + "...\n[+1 more line; full report in element text]"
    path = tmp_path / "junit-0-0.xml"
    path.write_bytes(
        junit(
            '<testcase file="tests/ui/test_d.py" classname="tests.ui.test_d"'
            f' name="drag" time="1"><failure message="{shortened}">'
            f"&gt;       assert passed, (\nE       {said}\n\ntests/budget_judge.py:300:"
            " AssertionError</failure></testcase>"
            '<testcase file="tests/test_o.py" classname="tests.test_o" name="other"'
            ' time="1"><failure message="AssertionError: assert 1 == 2">'
            "E       AssertionError: assert 1 == 2\n----- system-err -----\n"
            "frame over its 8 ms (any one run 50 ms)</failure></testcase>"
        )
    )
    results = checks.read_reports([path])
    assert [nid for nid, _, _ in results.over_budget] == ["tests/ui/test_d.py::drag"]
    assert [nid for nid, _, _ in results.failed] == ["tests/test_o.py::other"]


OVER_BUDGET = (
    '<testcase file="tests/test_a.py" classname="tests.test_a" name="frame" time="1">'
    '<failure message="the frame took 30 ms, over its 8.0 ms (any one run)">'
    "x</failure></testcase>"
)


def copy_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    event_name: str,
    payload: dict[str, Any],
) -> tuple[int, dict[str, dict[str, Any]], list[str], str]:
    """CI's step as ci.yml runs it (`python -m tools.public_copy_checks`'s
    main) on a pull request's or a push's event, with a stand-in for the
    public copy's GitHub: each dispatched run answers with one passing
    report per shard and part of the plan it was sent, as remote-test.yml
    does, and the timing run's has a missed budget. gitleaks, `git push`
    and the artifacts' storage are the other edges; git runs for real.
    The exit, each dispatched run's inputs by lane, the branches pushed,
    and the job's summary."""
    root = repo(
        tmp_path / "r",
        {"src/a.py": "a = 1\n", "tests/test_a.py": "def test_a() -> None:\n    pass\n"},
    )
    monkeypatch.setattr(checks, "PUBLIC", "example/public-copy")
    monkeypatch.setattr(checks, "ROOT", root)
    monkeypatch.setattr(checks, "STATE", tmp_path / "state")
    event = tmp_path / "event.json"
    event.write_text(json.dumps(payload), encoding="utf-8")
    for name, value in {
        "PUBLIC_COPY_TOKEN": "t",
        "PUBLIC_COPY_SCAN": "ex owner",
        "GITLEAKS": "gitleaks-stand-in",
        "PUBLIC_COPY_AUTHOR": "someone|1",
        "PUBLIC_COPY_LABEL": "pr1",
        "GITHUB_RUN_ID": "1",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "GITHUB_EVENT_NAME": event_name,
        "GITHUB_EVENT_PATH": str(event),
    }.items():
        monkeypatch.setenv(name, value)
    real = subprocess.run
    pushed: list[str] = []

    def run(command: list[str], **kwargs: Any) -> Any:
        if command[0] == "gitleaks-stand-in":
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[:2] == ["git", "push"]:
            pushed.extend(ref.split("refs/heads/")[-1] for ref in command[4:])
            return subprocess.CompletedProcess(command, 0, "", "")
        return real(command, **kwargs)

    monkeypatch.setattr(checks.subprocess, "run", run)
    runs: dict[int, dict[str, Any]] = {}  # run id: its dispatch's inputs

    def dispatched(path: str) -> dict[str, Any]:
        run_id = 100 + len(runs)
        runs[run_id] = github.calls[-1][2]["inputs"]
        return {"workflow_run_id": run_id}

    def a_run(path: str) -> Any:
        run_id = int(path.split("/actions/runs/")[1].split("/")[0].split("?")[0])
        if "/jobs" in path:
            return {"jobs": [{"name": "x", "status": "completed", "conclusion": "ok"}]}
        if "/artifacts" in path:
            return {"artifacts": [{"id": run_id}]}
        return {"status": "completed"}

    def reports(url: str, timeout: float = 0) -> Any:
        inputs = runs[int(url.rsplit("/", 1)[1])]
        plan = json.loads(zlib.decompress(base64.b64decode(inputs["plan"])))
        lane = inputs["ref"].rsplit("-", 1)[1]
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for shard, share in enumerate(plan["shards"]):
                nested = "each" not in plan and share and isinstance(share[0], list)
                for name in (
                    [f"{shard}-{p}" for p in range(len(share))]
                    if nested
                    else [str(shard)]
                ):
                    case = (
                        f'<testcase file="tests/test_a.py" classname="tests.test_a"'
                        f' name="{lane}{name}" time="0.1"/>'
                    )
                    extra = OVER_BUDGET if lane == "timing" and name == "0-0" else ""
                    archive.writestr(f"junit-{name}.xml", junit(case + extra))
        return io.BytesIO(buffer.getvalue())

    public = f"/repos/{checks.PUBLIC}"
    github = stand_in({
        ("POST", f"{public}/actions/workflows/"): dispatched,
        ("GET", f"{public}/actions/runs/"): a_run,
        ("GET", f"{public}/actions/artifacts/"): lambda path: {
            "location": f"https://storage.example/{path.split('/')[-2]}"
        },
    })  # fmt: skip
    monkeypatch.setattr(checks, "GitHub", lambda token: github)
    monkeypatch.setattr(checks.urllib.request, "urlopen", reports)
    code = checks.main([])
    by_lane = {inputs["ref"].rsplit("-", 1)[1]: inputs for inputs in runs.values()}
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    return code, by_lane, pushed, summary


def test_a_pull_request_run_dispatches_no_timing_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ordinary pull request's Linux check has no timing lane: on
    GitHub's machines it was red 88 % of the time and proved nothing
    (polyglotic-hq 1722 F2.3), and the train's Windows runners judge the
    budgets (RULES #4). The timing tests don't move into the tests' lane."""
    payload = {"pull_request": {"number": 1, "labels": [{"name": "stacked"}]}}
    code, lanes, pushed, summary = copy_run(
        tmp_path, monkeypatch, "pull_request", payload
    )
    assert code == 0
    assert sorted(lanes) == ["static", "tests"]
    assert sorted(branch.rsplit("-", 1)[1] for branch in pushed) == ["static", "tests"]
    tests = json.loads(zlib.decompress(base64.b64decode(lanes["tests"]["plan"])))
    assert tests["common"][-2:] == ["-m", "not timing"]
    assert "The timing budgets: not run on this pull request" in summary
    assert "the timing lane runs on trains and main" in summary


def test_a_release_pull_request_runs_timing_tests_functional_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, lanes, _, summary = copy_run(
        tmp_path,
        monkeypatch,
        "pull_request",
        {
            "pull_request": {
                "labels": [{"name": "needs-desk"}],
                "base": {"ref": "release/0.2.0"},
            }
        },
    )

    assert code == 0
    assert sorted(lanes) == ["static", "tests"]
    tests = json.loads(zlib.decompress(base64.b64decode(lanes["tests"]["plan"])))
    common = tests["common"]
    assert "not timing" not in common
    assert ("-p", "tools.pytest_budgets_not_judged") in itertools.pairwise(common)
    assert "The timing budgets: functional only, budgets not judged" in summary
    assert "not run" not in summary


def test_the_plugin_sets_the_switch_in_every_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("POLYGLOTIC_BUDGETS_NOT_JUDGED", raising=False)
    test_file = tmp_path / "test_worker.py"
    test_file.write_text(
        "import os\n"
        "import pytest\n"
        "\n"
        "@pytest.mark.timing\n"
        "def test_timing():\n"
        "    assert os.environ.get('POLYGLOTIC_BUDGETS_NOT_JUDGED') == '1'\n"
        "\n"
        "def test_ordinary():\n"
        "    assert 'POLYGLOTIC_BUDGETS_NOT_JUDGED' not in os.environ\n",
        encoding="utf-8",
    )
    worker = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-o",
            "markers=timing",
            "-p",
            "tools.pytest_budgets_not_judged",
            test_file.name,
        ],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(checks.ROOT)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert worker.returncode == 0, worker.stdout + worker.stderr
    assert "2 passed" in worker.stdout


@pytest.mark.parametrize(
    ("event_name", "payload"),
    [
        ("push", {"ref": "refs/heads/main"}),
        ("pull_request", {"pull_request": {"labels": [{"name": "train"}]}}),
    ],
    ids=["main", "train"],
)
def test_a_train_or_main_run_still_times(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    event_name: str,
    payload: dict[str, Any],
) -> None:
    """main and the train's pull request keep the timing lane, and its
    missed budget is still listed, not failed."""
    code, lanes, pushed, summary = copy_run(tmp_path, monkeypatch, event_name, payload)
    assert sorted(lanes) == ["static", "tests", "timing"]
    assert sorted(b.rsplit("-", 1)[1] for b in pushed) == ["static", "tests", "timing"]
    timing = json.loads(zlib.decompress(base64.b64decode(lanes["timing"]["plan"])))
    assert timing["common"][-2:] == ["-m", "timing"]
    assert code == 0 and "1 over budget" in summary and "FAILED" not in summary
    assert "- The timing budgets (one worker): https://" in summary


def test_a_release_train_keeps_its_timing_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, lanes, _, summary = copy_run(
        tmp_path,
        monkeypatch,
        "pull_request",
        {
            "pull_request": {
                "labels": [{"name": "train"}],
                "base": {"ref": "release/0.2.0"},
            }
        },
    )
    assert code == 0
    assert sorted(lanes) == ["static", "tests", "timing"]
    tests = json.loads(zlib.decompress(base64.b64decode(lanes["tests"]["plan"])))
    assert tests["common"][-2:] == ["-m", "not timing"]
    assert "tools.pytest_budgets_not_judged" not in tests["common"]
    assert "- The timing budgets (one worker): https://" in summary


def test_the_base_is_fetched_whole_and_a_changed_one_is_not_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A base is a commit with no parent: `--depth` would only mark the
    checkout shallow (981's first run marked this PC's clone so). A base
    whose fetched commit isn't the one listed isn't built on."""
    commands: list[list[str]] = []
    fetched = {"sha": "b" * 40}

    def run(command: list[str], **kwargs: Any) -> Any:
        commands.append(command)
        said = fetched["sha"] if command[1] == "rev-parse" else ""
        return subprocess.CompletedProcess(command, 0, said, "")

    monkeypatch.setattr(checks.subprocess, "run", run)
    refs = [
        {"ref": "refs/heads/remote-test/base-20261127-x", "object": {"sha": "b" * 40}}
    ]
    github = stand_in({("GET", f"/repos/{checks.PUBLIC}/git/matching-refs/"): refs})
    assert checks.fetch_base(github, Path(".")) == "b" * 40
    fetch = commands[0]
    assert (
        fetch[:2] == ["git", "fetch"]
        and fetch[-1] == "refs/heads/remote-test/base-20261127-x"
    )
    assert not any(arg.startswith("--depth") for arg in fetch)
    fetched["sha"] = "c" * 40
    assert checks.fetch_base(github, Path(".")) is None


def run_linux_checks(
    tmp_path: Path, mark: str, *, with_time: bool = False
) -> subprocess.CompletedProcess[str]:
    project = Path(__file__).resolve().parents[2]
    return subprocess.run(
        [sys.executable, "-m", "tools.linux_ci", mark],
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": os.environ["PATH"] if with_time else str(tmp_path),
            "PYTHONPATH": str(project),
        },
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(("condition", "exit_code"), [("True", 0), ("False", 1)])
def test_batched_linux_checks_run_without_gnu_time(
    tmp_path: Path, condition: str, exit_code: int
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_example.py").write_text(
        f"def test_example():\n    assert {condition}\n", encoding="utf-8"
    )
    result = run_linux_checks(tmp_path, "functional")
    assert result.returncode == exit_code, result.stdout + result.stderr
    assert "GNU time unavailable" in result.stdout
    assert "NO REPORT" not in result.stdout
    expected = "1 failed, 0 passed" if exit_code else "1 passed"
    assert result.stdout.rstrip().endswith(expected)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux signals and core limits")
@pytest.mark.parametrize("with_time", [False, True])
def test_linux_crash_names_the_test(tmp_path: Path, with_time: bool) -> None:
    if with_time and not shutil.which("time"):
        pytest.skip("GNU time unavailable")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_native_failure.py").write_text(
        "import os, resource, sys\n"
        "def test_abort_during_lookup(capsys):\n"
        "    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
        "    with capsys.disabled():\n"
        "        sys.stderr.buffer.write(b'prelude' * 40000 + b'\\xff lookup started\\n')\n"
        "        sys.stderr.flush()\n"
        "    os.abort()\n",
        encoding="utf-8",
    )
    (tests / "test_next.py").write_text("def test_next(): pass\n", encoding="utf-8")
    result = run_linux_checks(tmp_path, "functional", with_time=with_time)
    assert result.returncode == 1
    code = 134 if with_time else -6
    before, missing, tail = result.stdout.partition(
        f"NO REPORT functional batch 1 (exit {code})"
    )
    assert missing
    assert before.index("functional batch 1/2") < before.index("functional batch 2/2")
    assert tail.endswith("1 passed, 1 reports missing\n")
    assert "Fatal Python error: Aborted" in tail
    assert re.search(
        r'test_native_failure\.py", line \d+ in test_abort_during_lookup', tail
    )
    assert "\ufffd lookup started" in tail
    assert len(tail) + len(result.stderr) < 70_000
    if with_time:
        assert "peak_process_KiB=" in tail
        assert "peak_process_KiB=" in result.stderr
    else:
        assert "GNU time unavailable" in before


def test_linux_missing_xml_even_on_zero_exit(tmp_path: Path) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_no_xml.py").write_text(
        "import os, pytest\n@pytest.mark.timing\ndef test_no_xml(): os._exit(0)\n",
        encoding="utf-8",
    )
    result = run_linux_checks(tmp_path, "timing")
    assert result.returncode == 1
    assert "NO REPORT timing batch 1 (exit 0)" in result.stdout
    assert result.stdout.endswith("0 passed, 1 reports missing\n")


@pytest.fixture(scope="module", params=[False, True])
def redirected_batches(
    tmp_path_factory: pytest.TempPathFactory, request: pytest.FixtureRequest
) -> tuple[str, str]:
    if sys.platform != "linux":
        pytest.skip("Linux signals and core limits")
    if request.param and not shutil.which("time"):
        pytest.skip("GNU time unavailable")
    root = tmp_path_factory.mktemp("redirected")
    tests = root / "tests"
    tests.mkdir()
    log = root / "build/faulthandler.log"
    log.parent.mkdir()
    log.write_bytes(b"stale-3011\n")
    (tests / "conftest.py").write_text(
        "pytest_plugins = ('tests.faulthandler_kept',)\n", encoding="utf-8"
    )
    (tests / "test_first.py").write_text(
        "import os, resource, sys\n"
        "def test_before_redirect():\n"
        "    with open('build/faulthandler.log', 'ab') as log:\n"
        "        log.write(b'prelude' * 40000 + b'\\xff ready\\n')\n"
        "def test_abort_after_redirect(capsys):\n"
        "    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
        "    with capsys.disabled():\n"
        "        print('redirected-3011', file=sys.stderr, flush=True)\n"
        "    os.abort()\n",
        encoding="utf-8",
    )
    # The planner balances by file size. Give each file its own batch.
    size = (tests / "test_first.py").stat().st_size
    (tests / "test_second.py").write_bytes(
        b"import os\ndef test_no_report(): os._exit(0)\n".ljust(size)
    )
    (tests / "test_third.py").write_bytes(b"def test_next(): pass\n".ljust(size))
    result = run_linux_checks(root, "functional", with_time=request.param)
    assert result.returncode == 1
    trace = log.read_bytes()
    assert trace.startswith(b"stale-3011\nprelude")
    assert b"Fatal Python error: Aborted" in trace
    assert b"test_abort_after_redirect" in trace
    code = 134 if request.param else -6
    _, first, second = result.stdout.split("NO REPORT ")
    assert first.startswith(f"functional batch 1 (exit {code})")
    assert second.startswith("functional batch 2 (exit 0)")
    assert second.endswith("1 passed, 2 reports missing\n")
    return first, second


def test_linux_crash_after_plugin_redirect_names_the_test(
    redirected_batches: tuple[str, str],
) -> None:
    first, _ = redirected_batches
    assert "redirected-3011" in first
    assert "Fatal Python error: Aborted" in first
    assert re.search(r'test_first\.py", line \d+ in test_abort_after_redirect', first)
    assert "\ufffd ready" in first
    assert "stale-3011" not in first
    assert len(first) < 70_000


def test_missing_report_without_new_fault_omits_old_trace(
    redirected_batches: tuple[str, str],
) -> None:
    _, second = redirected_batches
    assert "test_abort_after_redirect" not in second
    assert "Fatal Python error" not in second
    assert "stale-3011" not in second
    assert "redirected-3011" not in second
