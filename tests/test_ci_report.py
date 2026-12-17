"""Exercise the standalone report without a runner or network."""

import io
import json
from functools import partial
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request
from zipfile import ZipFile

import pytest

from tools import ci_output, ci_report


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key, value in {
        "GITHUB_REPOSITORY": "org/project",
        "GITHUB_RUN_ID": "987",
        "GITHUB_RUN_NUMBER": "101",
        "GITHUB_RUN_ATTEMPT": "2",
        "GITHUB_EVENT_NAME": "pull_request",
        "CI_JOB_STATUS": "failure",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "CI_METRICS_PATH": str(tmp_path / "metrics"),
        "GITHUB_TOKEN": "fixture-only",
    }.items():
        monkeypatch.setenv(key, value)
    return tmp_path


def _response(**payload: object) -> io.BytesIO:
    return io.BytesIO(json.dumps(payload).encode())


_BASE = "a" * 40
_MERGE = "b" * 40


def _functional_lane(path: Path, rows: int) -> None:
    ci_output.append_metric(
        path,
        {
            "lane": "functional",
            "wait_s": 0,
            "running_s": 10,
            "peak_workers": 1,
            "expected_output_rows": rows,
        },
    )


@pytest.mark.parametrize(
    "case",
    ["success", "failure", "partial", "corrupt", "manual", "no_lane", "bad_sample"],
)
def test_only_complete_main_pushes_publish_a_baseline(
    runner: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN")
    monkeypatch.setenv("GITHUB_SHA", _BASE)
    monkeypatch.setenv("GITHUB_REF_NAME", "main")
    monkeypatch.setenv(
        "GITHUB_EVENT_NAME", "workflow_dispatch" if case == "manual" else "push"
    )
    monkeypatch.setenv("CI_JOB_STATUS", "failure" if case == "failure" else "success")
    # Exercise the files that the runner will upload, including a stale sidecar.
    sidecar = runner / "ci-report.json"
    sidecar.write_bytes(b"stale")
    ci_output.record_output(
        runner / "metrics",
        [("tests/test_io.py::test_write", 2049)],
        complete=case != "bad_sample",
    )
    if case != "no_lane":
        _functional_lane(runner / "metrics", 1)
    if case != "partial":
        (runner / "metrics.syncs").write_bytes(b"0")
    if case == "corrupt":
        with (runner / "metrics").open("ab") as stream:
            stream.write(b'{"lane":"functional",')
    ci_report.main()
    assert "test_write" in (runner / "ci-report.html").read_text("utf-8")
    if case == "success":
        assert json.loads(sidecar.read_bytes()) == {
            "version": 1,
            "sha": _BASE,
            "run_id": 987,
            "run_attempt": 2,
            "output_blocks": 2049,
            "syncs": 0,
        }
    else:
        assert not sidecar.exists()


def _baseline(request: Request, *, timeout: int, fault: str = "") -> io.BytesIO:
    url = urlsplit(request.full_url)
    assert url.path.startswith("/repos/org/project/actions/") and timeout > 0
    query = parse_qs(url.query)
    if url.path.endswith("/workflows/ci.yml/runs") and "head_sha" in query:
        assert query["head_sha"] == [_BASE]
        assert query["branch"] == ["main"] and query["event"] == ["push"]
        run = {
            "id": 33,
            "run_attempt": 3,
            "event": "push",
            "head_branch": "main",
            "head_sha": _BASE,
        }
        return _response(
            workflow_runs=[
                dict(run, id=50, head_sha="d" * 40),
                dict(run, id=49, event="workflow_dispatch"),
                run,
            ]
        )
    if url.path.endswith("/runs/33/attempts/3/jobs"):
        return _response(
            jobs=[
                {"id": 41, "name": "Static checks (Linux)", "conclusion": "success"},
                {
                    "id": 42,
                    "name": "Checks (Linux)",
                    "status": "completed",
                    "conclusion": "failure" if fault == "job" else "success",
                },
            ]
        )
    if url.path.endswith("/runs/33/artifacts"):
        return _response(
            artifacts=[
                {"id": 51, "name": "ci-report-33-2", "expired": False},
                {"id": 52, "name": "ci-report-33-3", "expired": fault == "expired"},
            ]
        )
    if url.path.endswith("/artifacts/52/zip"):
        assert request.get_header("Authorization") == "Bearer fixture-only"
        assert "Authorization" not in request.headers  # Redirects must drop the token.
        if fault == "timeout":
            raise TimeoutError("private-url")
        if fault == "bad_zip":
            return io.BytesIO(b"bad zip")
        archive = io.BytesIO()
        with ZipFile(archive, "w") as report:
            report.writestr("ci-report.html", "Earlier report")
            if fault != "missing":
                metrics = {
                    "version": 2 if fault == "version" else 1,
                    "sha": _MERGE if fault == "sha" else _BASE,
                    "run_id": 33,
                    "run_attempt": 2 if fault == "attempt" else 3,
                    "output_blocks": 10 * 2048,
                    "syncs": True if fault == "invalid" else 500,
                }
                report.writestr("ci-report.json", json.dumps(metrics))
        archive.seek(0)
        return archive
    return _response()


@pytest.fixture
def checked_out_pr(runner: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_JOB_STATUS", "success")
    monkeypatch.setenv("GITHUB_SHA", _MERGE)
    # Parent objects need not exist locally in a shallow Actions checkout.
    commit = f"tree {'f' * 40}\nparent {_BASE}\nparent {'c' * 40}\n\nMerge"
    monkeypatch.setattr(
        "subprocess.check_output", Mock(side_effect=[_MERGE.encode(), commit.encode()])
    )


@pytest.mark.usefixtures("checked_out_pr")
@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_lost_worker_row_cannot_be_a_baseline_or_a_regression(
    runner: Path, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    if event == "push":
        monkeypatch.setenv("GITHUB_REF_NAME", "main")
    # A failed append can leave a perfectly parseable file with a partial total.
    path = runner / "metrics"
    with patch.object(ci_output, "append_metric", side_effect=OSError):
        ci_output.record_output(path, [("tests/test_io.py::test_lost", 4096)])
    ci_output.record_output(path, [("tests/test_io.py::test_kept", 20 * 2048)])
    _functional_lane(path, 2)
    (runner / "metrics.syncs").write_bytes(b"500")
    with patch.object(ci_report, "urlopen", side_effect=_baseline):
        ci_report.main()
    assert not (runner / "ci-report.json").exists()
    for file in ("ci-report.html", "summary"):
        text = (runner / file).read_text("utf-8")
        assert "test_kept" in text and "High output advisory" in text
        assert "Write regression advisory" not in text
        if event == "pull_request":
            assert "Write comparison unavailable" in text


@pytest.mark.usefixtures("checked_out_pr")
@pytest.mark.parametrize(
    ("blocks", "syncs", "output", "calls", "alert"),
    [
        (18 * 2048, 499, "+8.00", "-1", True),
        (9 * 2048, 750, "-1.00", "+250", True),
        (18 * 2048 - 1, 749, "+8.00", "+249", False),
        (2048, 100, "-9.00", "-400", False),
    ],
)
def test_pr_shows_signed_changes_and_checks_unrounded_increases(
    runner: Path, blocks: int, syncs: int, output: str, calls: str, alert: bool
) -> None:
    # Both destinations must show the same comparison beside the existing rankings.
    ci_output.record_output(
        runner / "metrics", [("tests/test_io.py::test_write", blocks)]
    )
    # A batch with no functional tests is still accounted for.
    ci_output.record_output(runner / "metrics", [])
    _functional_lane(runner / "metrics", 2)
    (runner / "metrics.syncs").write_text(str(syncs), encoding="utf-8")
    with patch.object(ci_report, "urlopen", side_effect=_baseline):
        ci_report.main()
    for file in ("ci-report.html", "summary"):
        text = (runner / file).read_text("utf-8")
        assert (
            "test_write" in text
            and "https://github.com/org/project/actions/runs/33/job/42" in text
        )
        assert f"{output} MiB" in text and f"{calls} syncs" in text
        assert ("Write regression advisory" in text) is alert
    assert not (runner / "ci-report.json").exists()


@pytest.mark.usefixtures("checked_out_pr")
@pytest.mark.parametrize(
    "fault",
    [
        "job",
        "expired",
        "timeout",
        "bad_zip",
        "version",
        "sha",
        "attempt",
        "invalid",
    ],
)
def test_unusable_baselines_are_ignored(
    capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    output = ci_report._Output(blocks=32 * 2048, syncs=1000)
    with patch.object(
        ci_report, "urlopen", side_effect=partial(_baseline, fault=fault)
    ):
        text = ci_report._writes("org/project", 987, 2, "success", output)
    assert "Write comparison unavailable" in text
    assert "private-url" not in text + capsys.readouterr().out


@pytest.mark.usefixtures("checked_out_pr")
def test_legacy_html_only_artifact_keeps_local_results(runner: Path) -> None:
    ci_output.record_output(
        runner / "metrics", [("tests/test_io.py::test_write", 32 * 2048)]
    )
    _functional_lane(runner / "metrics", 1)
    (runner / "metrics.syncs").write_bytes(b"1000")
    with patch.object(
        ci_report, "urlopen", side_effect=partial(_baseline, fault="missing")
    ):
        ci_report.main()
    for file in ("ci-report.html", "summary"):
        text = (runner / file).read_text("utf-8")
        assert "Write comparison unavailable" in text and "test_write" in text
        assert (
            "High output advisory" in text and "Write regression advisory" not in text
        )


@pytest.mark.usefixtures("checked_out_pr")
def test_incomplete_or_wrong_checkout_never_fetches_a_baseline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = ci_report._Output(blocks=32 * 2048)
    with patch.object(ci_report, "urlopen") as api:
        assert "unavailable" in ci_report._writes(
            "org/project", 987, 2, "success", output
        )
        output.syncs = 1000
        assert not ci_report._writes("org/project", 987, 2, "failure", output)
        monkeypatch.setenv("GITHUB_SHA", "d" * 40)
        assert "unavailable" in ci_report._writes(
            "org/project", 987, 2, "success", output
        )
    api.assert_not_called()


def test_snapshot_with_partial_metrics_and_untrusted_step_names(runner: Path) -> None:
    start = "2026-01-01T00:00:12Z"
    job = {
        "name": "Checks (Linux)",
        "created_at": "2026-01-01T00:00:00Z",
        "started_at": start,
        "steps": [
            {
                "name": "<script>oops</script>",
                "status": "completed",
                "conclusion": "failure",
                "started_at": start,
                "completed_at": "2026-01-01T00:02:15Z",
            },
            {"name": "Future", "status": "queued"},
        ],
    }
    lane = {
        "lane": "functional",
        "wait_s": 9.5,
        "running_s": 40,
        "peak_workers": 3,
        "peak_process_kib": 2048,
    }
    batches = [{"lane": "functional", "batch": n, "seconds": n} for n in range(1, 7)]
    (runner / "metrics").write_bytes(
        b"\xff\nnull\n"
        + "\n".join(
            map(
                json.dumps,
                [
                    lane,
                    *batches,
                    dict(lane, wait_s=float("nan")),
                    dict(lane, lane="<bad>"),
                ],
            )
        ).encode()
        + b"\n{"
    )
    with patch.object(
        ci_report,
        "urlopen",
        side_effect=[
            _response(jobs=[{"name": "Other"}, job]),
            TimeoutError("fixture-only"),
        ],
    ) as api:
        ci_report.main()
    assert (
        api.call_args_list[0]
        .args[0]
        .full_url.endswith("/runs/987/attempts/2/jobs?per_page=100")
    )
    html = (runner / "ci-report.html").read_text("utf-8")
    summary = (runner / "summary").read_text("utf-8")
    for text in (summary, html):
        assert "failure" in text and "12.0s" in text
        assert "fixture-only" not in text and "<bad>" not in text
        assert text.count("2.0 MiB") == 1 and "9.5s waiting" in text
    assert "&lt;script&gt;" in html and "<script>" not in html
    assert "2m 03s" in html and "Future" not in html
    assert html.index("functional #6") < html.index("functional #2")
    assert "functional #1" not in html


def test_history_is_bounded_and_uses_only_earlier_completed_runs(runner: Path) -> None:
    runs = [
        {
            "run_number": n,
            "id": n + 1000,
            "status": "completed",
            "conclusion": "success",
            "event": "push",
            "head_branch": "main",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:15:00Z",
            "html_url": "javascript:bad",
        }
        for n in range(1, 161)
    ]
    runs[99].update(status="in_progress")
    runs[98].update(conclusion="cancelled")
    runs[97].update(conclusion="skipped")
    runs[96].update(event="pull_request")
    with patch.object(
        ci_report,
        "urlopen",
        side_effect=[
            OSError(),
            _response(workflow_runs=runs[60:]),
            _response(created_at="2026-01-01T00:00:00Z"),
            _response(workflow_runs=runs[:60]),
        ],
    ) as api:
        ci_report.main()
    assert api.call_count == 4
    assert "/workflows/ci.yml/runs?" in api.call_args.args[0].full_url
    html = (runner / "ci-report.html").read_text("utf-8")
    assert html.count('href="https://github.com/org/project/actions/runs/') == 50
    assert "javascript:" not in html and "#100" not in html and "#102" not in html
    assert (
        html.index("#97</a> · PR")
        < html.index("#96</a> · main")
        < html.index("#50</a>")
    )
    assert "15m 00s" in html
    assert html.index("Cancelled or skipped") < html.index("#99") < html.index("#98")


def test_missing_token_and_metrics_still_publish(
    runner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN")
    with patch.object(ci_report, "urlopen") as api:
        ci_report.main()
    api.assert_not_called()
    assert "No data available" in (runner / "ci-report.html").read_text("utf-8")
    assert "failure" in (runner / "summary").read_text("utf-8")


def test_history_uses_utc_dates_and_only_times_successes(runner: Path) -> None:
    runs = [
        {
            "run_number": n,
            "id": n,
            "status": "completed",
            "conclusion": outcome,
            "created_at": "2026-01-02T00:58:00+01:00",
            "updated_at": end,
        }
        for n, (outcome, end) in enumerate(
            [
                ("success", "2026-01-02T00:00:00Z"),
                ("success", "2026-01-02T00:04:00Z"),
                ("success", None),
                ("failure", "2026-01-02T00:08:00Z"),
                ("cancelled", "2026-01-02T00:09:00Z"),
                ("skipped", "2026-01-02T00:09:00Z"),
            ],
            1,
        )
    ]
    with patch.object(
        ci_report,
        "urlopen",
        side_effect=[_response(jobs=[]), _response(workflow_runs=runs)],
    ):
        ci_report.main()
    html = (runner / "ci-report.html").read_text("utf-8")
    assert html.count("Thu 2026-01-01 UTC") == 6
    assert "2 timed successes · Median elapsed 4m 00s" in html


def test_old_rerun_pages_from_original_creation_time(runner: Path) -> None:
    def page(start: int) -> io.BytesIO:
        return _response(
            workflow_runs=[
                {"run_number": n, "id": n + 1000, "status": "completed"}
                for n in range(start, start - 100, -1)
            ]
        )

    # Even with the inclusive time filter, same-second runs can fill a page.
    with patch.object(
        ci_report,
        "urlopen",
        side_effect=[
            _response(jobs=[]),
            page(500),
            _response(created_at="2026-01-01T00:00:00Z"),
            page(299),
            page(199),
            page(99),
        ],
    ) as api:
        ci_report.main()
    urls = [call.args[0].full_url for call in api.call_args_list]
    assert urls[2].endswith("/actions/runs/987")
    for number, url in enumerate(urls[3:], 1):
        query = parse_qs(urlsplit(url).query)
        assert query["created"] == ["<=2026-01-01T00:00:00Z"]
        assert query["page"] == [str(number)]
    html = (runner / "ci-report.html").read_text("utf-8")
    assert html.count('href="https://github.com/org/project/actions/runs/') == 50
    assert "#100</a>" in html and "#51</a>" in html


def test_repeated_history_page_stops_when_metadata_unavailable(runner: Path) -> None:
    rows = [{"id": n, "run_number": n, "status": "completed"} for n in range(100, 200)]
    with patch.object(
        ci_report,
        "urlopen",
        side_effect=[
            _response(jobs=[]),
            _response(workflow_runs=rows),
            OSError(),
            _response(workflow_runs=rows),
        ],
    ) as api:
        ci_report.main()
    assert api.call_count == 4
    assert "#100</a>" in (runner / "ci-report.html").read_text("utf-8")


@pytest.mark.parametrize("blocked", ["ci-report.html", "summary"])
def test_outputs_survive_each_others_write_errors(
    runner: Path, monkeypatch: pytest.MonkeyPatch, blocked: str
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN")
    (runner / blocked).mkdir()
    ci_report.main()
    other = "summary" if blocked == "ci-report.html" else "ci-report.html"
    assert "failure" in (runner / other).read_text("utf-8")


def test_output_combines_workers_and_keeps_every_high_invocation(
    runner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN")
    path = runner / "metrics"
    boundary = 8 * 2048
    ci_output.record_output(
        path,
        [
            ("tests/test_<tag>&.py::TestSuite::test_boundary", boundary),
            *((f"tests/test_big.py::test_{i}", boundary + 2048) for i in range(5)),
            ("tests/test_small.py::test_one", 2048),
        ],
    )
    ci_output.record_output(path, [("tests/test_other.py::test_largest", 10 * 2048)])
    rows = path.read_text("utf-8").splitlines()
    assert len(rows) == 2 and len(json.loads(rows[0])["writers"]) == 6
    (runner / "metrics.syncs").write_text("1234\n", encoding="utf-8")
    ci_report.main()
    for file in ("ci-report.html", "summary"):
        text = (runner / file).read_text("utf-8")
        assert "64.00 MiB attributed output" in text
        assert "ru_oublock" in text and "512-byte" in text and "waited children" in text
        assert "GNU time" in text and "physical SSD" in text
        assert "fsync + fdatasync" in text and "1,234" in text
        assert "High output advisory" in text and "7 test invocations ≥ 8 MiB" in text
        assert (
            text.index("test_largest")
            < text.index("test_4")
            < text.index("test_boundary")
        )
        assert "test_&lt;tag&gt;&amp;.py::TestSuite" in text and "<tag>" not in text
        assert "test_one" not in text


def test_small_cases_stay_separate_and_invalid_metrics_are_ignored(
    runner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN")
    path = runner / "metrics"
    name = "tests/test_small.py::test_parameters"
    ci_output.record_output(path, [(name, 5 * 2048), (name, 4 * 2048)])
    row = {"lane": "functional", "output_blocks": 16384, "writers": [[name, 16384]]}
    with path.open("a", encoding="utf-8") as stream:
        for invalid in (
            dict(row, lane="timing"),
            dict(row, output_blocks=True),
            dict(row, output_blocks=-1),
            dict(row, output_blocks=1),
            dict(row, writers=[[name, "16384"]]),
            dict(row, writers=[[name + "[private-value]", 16384]]),
            dict(row, writers=[None]),
            dict(row, writers=[[name + "\ud800", 16384]]),
        ):
            print(json.dumps(invalid), file=stream)
    (runner / "metrics.syncs").write_bytes(b"1\n2\xff")
    ci_report.main()
    for file in ("ci-report.html", "summary"):
        text = (runner / file).read_text("utf-8")
        assert "9.00 MiB attributed output" in text and text.count(name) == 2
        assert "private-value" not in text and "High output advisory" not in text
        assert "fsync" not in text


def test_zero_syncs_survive_missing_output_metrics(
    runner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN")
    (runner / "metrics.syncs").write_text("0", encoding="utf-8")
    ci_report.main()
    for file in ("ci-report.html", "summary"):
        text = (runner / file).read_text("utf-8")
        assert "fsync + fdatasync" in text and "<b>0</b>" in text
        assert "attributed output" not in text


def test_output_reporting_tolerates_an_unwritable_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ci_output.record_output(tmp_path, [("tests/test_file.py::test_write", 16384)])
    assert capsys.readouterr().err == "Could not append test output metrics\n"


def test_short_write_warns_and_preserves_the_next_sample(
    runner: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN")
    path = runner / "metrics"
    # Simulate a file size limit without changing the pytest process's limits.
    with path.open("a+b", buffering=0) as stream:
        write = stream.write
        with (
            patch.object(Path, "open", return_value=stream),
            patch.object(stream, "write", side_effect=lambda data: write(data[:40])),
        ):
            ci_output.record_output(path, [("tests/test_file.py::test_lost", 16384)])
    assert "short write" in capsys.readouterr().err

    ci_output.record_output(path, [("tests/test_file.py::test_kept", 2048)])
    ci_report.main()
    summary = (runner / "summary").read_text("utf-8")
    assert "1.00 MiB attributed output" in summary and "test_kept" in summary
