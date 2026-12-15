"""Exercise the standalone report without a runner or network."""

import io
import json
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from tools import ci_report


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
