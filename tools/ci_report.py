"""Build the Linux checks snapshot before upload, even if installation failed."""

import json
import os
import re
from datetime import UTC, datetime
from html import escape
from http.client import HTTPException
from pathlib import Path
from statistics import median
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

Record = dict[str, Any]


def _fetch(repo: str, endpoint: str) -> Record:
    token = os.getenv("GITHUB_TOKEN")
    if not token:
        return {}
    request = Request(
        f"https://api.github.com/repos/{repo}/actions/{endpoint}",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urlopen(request, timeout=5) as response:
            payload = json.load(response)
        if isinstance(payload, dict):
            return payload
    except (OSError, HTTPException, ValueError, RecursionError):
        # Keep other sections usable without echoing response bodies or headers.
        pass
    print("CI report: Actions data unavailable")
    return {}


def _records(repo: str, endpoint: str, key: str) -> list[Record]:
    rows = _fetch(repo, endpoint).get(key)
    return (
        [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    )


def _history(repo: str, run: int, current: int) -> list[Record]:
    runs: dict[int, Record] = {}
    seen: set[int] = set()
    filters = {"status": "completed", "per_page": "100"}
    page = 1
    while True:
        endpoint = f"workflows/ci.yml/runs?{urlencode(filters)}&page={page}"
        rows = _records(repo, endpoint, "workflow_runs")
        numbers = {r["run_number"] for r in rows if type(r.get("run_number")) is int}
        if numbers <= seen:
            break
        seen.update(numbers)
        for row in rows:
            number = row.get("run_number")
            if (
                type(number) is int
                and 0 < number < current
                and type(row.get("id")) is int
                and row["id"] > 0
                and row.get("status") == "completed"
            ):
                runs[number] = row
        if len(rows) < 100 or len(runs) >= 50:
            break
        # Only fetch metadata when newer runs crowd out the first page.
        # A rerun's job start time can be months after its original creation.
        if page == 1 and max(numbers) >= current and "created" not in filters:
            created = _utc(_fetch(repo, f"runs/{run}").get("created_at"))
            if created:
                filters["created"] = created.strftime("<=%Y-%m-%dT%H:%M:%SZ")
                seen.clear()
                continue
        page += 1
    return [runs[n] for n in sorted(runs, reverse=True)[:50]]


def _utc(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo:
                return parsed.astimezone(UTC)
        except (ValueError, OverflowError):
            pass
    return None


def _seconds(start: object, end: object) -> float | None:
    first, last = _utc(start), _utc(end)
    if first and last and last >= first:
        return (last - first).total_seconds()
    return None


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}m {rest:02}s"


def _metrics() -> tuple[list[Record], list[Record]]:
    lanes: list[Record] = []
    batches: list[Record] = []
    path = os.getenv("CI_METRICS_PATH")
    if path:
        try:
            with Path(path).open("rb") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if not isinstance(row, dict) or row.get("lane") not in (
                        "functional",
                        "timing",
                    ):
                        continue
                    if "batch" in row:
                        if _count(row["batch"]) and _time(row.get("seconds")):
                            batches.append(row)
                    elif (
                        _count(row.get("peak_workers"))
                        and _time(row.get("wait_s"))
                        and _time(row.get("running_s"))
                        and (
                            row.get("peak_process_kib") is None
                            or _count(row["peak_process_kib"])
                        )
                    ):
                        lanes.append(row)
        except OSError:
            print("CI report: worker metrics unavailable")
    return lanes, sorted(batches, key=lambda row: row["seconds"], reverse=True)[:5]


def _count(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**63


def _time(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value < 2**63
    )


Bar = tuple[str, str, float | None]


def _chart(rows: list[Bar]) -> str:
    """Labels are HTML so history rows can link to their runs."""
    if not rows:
        return "<p>No data available</p>"
    scale = max(seconds or 0 for _, _, seconds in rows) or 1
    bars = []
    for label, outcome, seconds in rows:
        color = (
            "ok"
            if outcome == "success"
            else "bad"
            if outcome in ("failure", "timed_out")
            else ""
        )
        width = 100 * (seconds or 0) / scale
        bars.append(
            f'<div class="row {color}"><span>{label}</span><small>{escape(outcome)}</small>'
            f'<div class="track"><i style="width:{width:.2f}%"></i></div>'
            f"<b>{_duration(seconds)}</b></div>"
        )
    return "".join(bars)


def _event(event: object, branch: object) -> str:
    if event == "pull_request":
        return "PR"
    if event == "push" and branch == "main":
        return "main"
    return escape(str(event or "unknown"))


def _history_html(repo: str, runs: list[Record]) -> str:
    finished: list[Bar] = []
    excluded: list[Bar] = []
    for run in runs:
        url = f"https://github.com/{repo}/actions/runs/{run['id']}"
        label = f'<a href="{url}">#{run["run_number"]}</a> · {_event(run.get("event"), run.get("head_branch"))}'
        created = _utc(run.get("created_at"))
        day = created.strftime("%a %Y-%m-%d UTC") if created else "—"
        label += f" · {day}"
        outcome = str(run.get("conclusion") or "unknown")
        seconds = _seconds(run.get("created_at"), run.get("updated_at"))
        group = excluded if outcome in ("cancelled", "skipped") else finished
        group.append((label, outcome, seconds))
    successes = [
        s for _, outcome, s in finished if outcome == "success" and s is not None
    ]
    typical = _duration(median(successes) if successes else None)
    html = f"<p><b>{len(successes)} timed successes · Median elapsed {typical}</b></p>"
    html += _chart(finished)
    if excluded:
        html += "<h3>Cancelled or skipped</h3>" + _chart(excluded)
    return html


_STYLE = """
*{box-sizing:border-box}
body{margin:0 auto;padding:4vw;max-width:1100px;background:#f1f5fa;color:#162c46;
font:15px/1.5 system-ui,sans-serif;font-variant-numeric:tabular-nums}
header,section{border-radius:16px;padding:22px 26px;margin-bottom:16px;overflow-wrap:anywhere}
header{background:#132d4b;color:white;border-top:5px solid #21c4ae}
section{background:white;border:1px solid #dce5ef}
h1,h2,p{margin:0 0 10px}h1{font-size:26px}h2{font-size:18px}
p,small{color:#526681}header p{color:#bddeff}a{color:#1759ac}
.stats{display:flex;gap:12px 36px;flex-wrap:wrap}
strong{display:block;font-size:22px}
.row{display:grid;grid-template-columns:32% 16% 1fr 6em;gap:10px;align-items:center;
padding:6px 0;border-bottom:1px solid #edf2f7;font-size:14px}
.row b{text-align:right}.track,i{background:#e9eff8;border-radius:6px;height:9px}
i{display:block;background:#4975cf}.ok i{background:#0c947d}.bad i{background:#cf415f}
.bad small{color:#aa2040;font-weight:bold}
@media(max-width:620px){.row{grid-template-columns:1fr auto auto}.track{grid-area:2/1/3/4}}
"""


def main() -> None:
    env = os.environ
    repo = env["GITHUB_REPOSITORY"]
    if not re.fullmatch(r"[\w-]+/[\w.-]+", repo):
        raise ValueError("Invalid repository")
    run, attempt, number = (
        int(env[f"GITHUB_RUN_{key}"]) for key in ("ID", "ATTEMPT", "NUMBER")
    )
    status = env.get("CI_JOB_STATUS", "unknown")
    if status not in ("success", "failure", "cancelled"):
        status = "unknown"
    snapshot = datetime.now(UTC).isoformat()
    jobs = _records(repo, f"runs/{run}/attempts/{attempt}/jobs?per_page=100", "jobs")
    job = next((j for j in jobs if j.get("name") == "Checks (Linux)"), {})
    start = job.get("started_at")
    queue = _duration(_seconds(job.get("created_at"), start))
    elapsed = _duration(_seconds(start, snapshot))
    steps = job.get("steps")
    durations = [
        (
            escape(str(s.get("name", "Unnamed"))),
            str(s.get("conclusion") or "unknown"),
            _seconds(s.get("started_at"), s.get("completed_at")),
        )
        for s in (steps if isinstance(steps, list) else [])
        if isinstance(s, dict) and s.get("status") == "completed"
    ]
    lanes, batches = _metrics()
    workers = []
    summary = [
        f"## Checks (Linux) · {status} before upload",
        f"Queue {queue} · Job so far {elapsed} · Download **ci-report.html** from the run artifacts.",
    ]
    for lane in lanes:
        peak = lane.get("peak_process_kib")
        memory = "—" if peak is None else f"{peak / 1024:,.1f} MiB"
        detail = (
            f"{lane['lane']} · {_duration(lane['wait_s'])} waiting · "
            f"{_duration(lane['running_s'])} running · {lane['peak_workers']} peak workers · "
            f"{memory} peak process"
        )
        workers.append(f"<p>{detail}</p>")
        summary.append(f"- {detail}")
    slow = [(f"{b['lane']} #{b['batch']}", "batch", b["seconds"]) for b in batches]
    history = _history_html(repo, _history(repo, run, number))
    event = _event(env.get("GITHUB_EVENT_NAME"), env.get("GITHUB_REF_NAME"))
    html = f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Linux checks · {repo} #{number}</title><style>{_STYLE}</style>
<header><p>{repo} / CI #{number} · {event} · Attempt {attempt}</p>
<h1>Checks (Linux) · {status}</h1><div class="stats">
<div>Job queue<strong>{queue}</strong></div><div>Job so far<strong>{elapsed}</strong></div>
<div>Snapshot before upload<strong>{snapshot[:19].replace("T", " ")} UTC</strong></div></div></header>
<section><h2>Completed steps</h2>{_chart(durations)}</section>
<section><h2>Worker slots</h2>{"".join(workers) or "<p>No lane metrics available</p>"}
{"<h3>Slowest batches</h3>" + _chart(slow) if slow else ""}</section>
<section><h2>Earlier CI runs · workflow elapsed</h2>
<p>Created to last update, including queue and other jobs. Newest run number first.
Bars scale within each group. A dash means timing is unavailable.</p>{history}</section></html>"""
    # The runner exposes independent destinations. Either can still be useful.
    try:
        (Path(env["RUNNER_TEMP"]) / "ci-report.html").write_text(html, encoding="utf-8")
    except (KeyError, OSError):
        print("CI report: could not write HTML")
    try:
        with Path(env["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
            stream.write("\n\n".join(summary) + "\n")
    except (KeyError, OSError):
        print("CI report: could not write step summary")


if __name__ == "__main__":
    main()
