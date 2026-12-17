"""Pack reuse needs both matching inputs and a green source run."""

import io
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from tools import pack_check


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    workflow = tmp_path / pack_check.WORKFLOW
    workflow.parent.mkdir(parents=True)
    workflow.write_text(
        "on:\n  pull_request:\n    paths:\n"
        f"      - {pack_check.WORKFLOW}\n"
        "      - uv.lock\n      - tools/dictionaries/sources.py\n"
        "      - tools/dictionaries/probe/*.txt\n",
        encoding="utf-8",
    )
    return tmp_path


@pytest.mark.parametrize(
    "filename",
    [
        pack_check.WORKFLOW,
        "uv.lock",
        "tools/dictionaries/sources.py",
        "tools/pack_check.py",
        "pyproject.toml",
        ".python-version",
        "tests/tools/conftest.py",
    ],
)
def test_changes_invalidate_coverage(checkout: Path, filename: str) -> None:
    path = checkout / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    before = pack_check.fingerprint(checkout)
    with path.open("a", encoding="utf-8") as stream:
        stream.write("# changed\n")
    assert pack_check.fingerprint(checkout) != before


def test_globs_include_names_and_ignore_unrelated_edits(checkout: Path) -> None:
    before = pack_check.fingerprint(checkout)
    probe = checkout / "tools/dictionaries/probe"
    probe.mkdir(parents=True)
    (probe / "README.md").touch()
    (probe / "unused").mkdir()
    (probe / "unused/es.txt").touch()
    assert pack_check.fingerprint(checkout) == before
    path = probe / "es.txt"
    path.touch()
    added = pack_check.fingerprint(checkout)
    renamed = path.rename(probe / "en.txt")
    assert before != added != pack_check.fingerprint(checkout)
    renamed.unlink()
    assert pack_check.fingerprint(checkout) == before


@pytest.fixture
def runner(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.chdir(checkout)
    for key, value in {
        "PR_NUMBER": "12",
        "GITHUB_HEAD_REF": "example",
        "GITHUB_SHA": "merge-sha",
        "GITHUB_REPOSITORY": "org/project",
        "GITHUB_TOKEN": "test-only",
        "GITHUB_OUTPUT": "output",
        "GITHUB_STEP_SUMMARY": "summary",
        "RUNNER_TEMP": str(checkout),
    }.items():
        monkeypatch.setenv(key, value)
    return f"pack-check-pr-12-{pack_check.fingerprint(checkout)}"


def response(**payload: object) -> io.BytesIO:
    return io.BytesIO(json.dumps(payload).encode())


def artifact(name: str, *, expired: bool = False) -> io.BytesIO:
    return response(
        artifacts=[{"name": name, "expired": expired, "workflow_run": {"id": 321}}]
    )


SUCCESS = {
    "id": 321,
    "run_attempt": 1,
    "status": "completed",
    "conclusion": "success",
    "path": pack_check.WORKFLOW,
    "event": "pull_request",
    "head_repository": {"full_name": "org/project"},
    "head_branch": "example",
    "pull_requests": [{"number": 12}],
}


@pytest.mark.parametrize("associations", [[{"number": 12}], []])
def test_reuse_links_to_the_original_build(
    runner: str, associations: list[dict[str, int]]
) -> None:
    run = response(**{**SUCCESS, "pull_requests": associations})
    with patch.object(
        pack_check, "urlopen", side_effect=[artifact(runner), run]
    ) as api:
        pack_check.main()
    assert [c.args[0].full_url for c in api.call_args_list] == [
        f"https://api.github.com/repos/org/project/actions/artifacts?name={runner}&per_page=1",
        "https://api.github.com/repos/org/project/actions/runs/321",
    ]
    assert Path("output").read_text() == "source=321\n"
    assert "actions/runs/321/attempts/1" in Path("summary").read_text()
    assert not Path("pack-check.txt").exists()


@pytest.mark.parametrize(
    "change",
    [
        {"id": 123},
        {"run_attempt": 2},
        {"status": "in_progress"},
        {"conclusion": "failure"},
        {"conclusion": "cancelled"},
        {"conclusion": "skipped"},
        {"path": ".github/workflows/ci.yml"},
        {"event": "workflow_dispatch"},
        {"head_repository": None},
        {"head_branch": "other"},
        {"pull_requests": {}},
        {"pull_requests": [{"number": 11}]},
        {"pull_requests": [{"number": 11}, {"number": 12}]},
    ],
)
def test_artifact_alone_cannot_pass_a_build(
    runner: str, change: dict[str, object]
) -> None:
    previous = response(**{**SUCCESS, **change})
    with patch.object(pack_check, "urlopen", side_effect=[artifact(runner), previous]):
        pack_check.main()
    assert Path("output").read_text() == f"name={runner}\n"


@pytest.mark.parametrize(
    "missing",
    [
        TimeoutError("offline"),
        io.BytesIO(b"bad json"),
        response(artifacts=[]),
        response(artifacts=[{}]),
        artifact("other"),
    ],
)
def test_missing_evidence_builds_fresh(runner: str, missing: object) -> None:
    with patch.object(pack_check, "urlopen", side_effect=[missing]):
        pack_check.main()
    assert Path("output").read_text() == f"name={runner}\n"
    assert Path("pack-check.txt").read_text().splitlines() == [runner, "merge-sha"]


def test_expired_evidence_builds_fresh(runner: str) -> None:
    with patch.object(
        pack_check, "urlopen", side_effect=[artifact(runner, expired=True)]
    ):
        pack_check.main()
    assert Path("output").read_text() == f"name={runner}\n"
