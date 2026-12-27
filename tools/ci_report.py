"""Build the Linux checks snapshot before upload, even if installation failed."""

import json
import os
import re
import subprocess
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html import escape
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from statistics import median
from typing import Any, TypeGuard
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from tools.ci_output import (
    BLOCKS_PER_MIB,
    HIGH_OUTPUT,
    PR_DELTA_OUTPUT,
    PR_DELTA_SYNCS,
    TOP_WRITERS,
)

Record = dict[str, Any]


def _request(repo: str, endpoint: str) -> Request:
    request = Request(f"https://api.github.com/repos/{repo}/actions/{endpoint}")
    # Artifact downloads redirect to signed storage URLs outside the API.
    request.add_unredirected_header(
        "Authorization", f"Bearer {os.environ['GITHUB_TOKEN']}"
    )
    return request


def _fetch(repo: str, endpoint: str) -> Record:
    if not os.getenv("GITHUB_TOKEN"):
        return {}
    request = _request(repo, endpoint)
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


def _linux_job(repo: str, run: int, attempt: int) -> Record:
    jobs = _records(repo, f"runs/{run}/attempts/{attempt}/jobs?per_page=100", "jobs")
    return next((j for j in jobs if j.get("name") == "Checks (Linux)"), {})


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


@dataclass
class _Output:
    blocks: int | None = None
    writers: list[tuple[str, int]] = field(default_factory=list)
    syncs: int | None = None
    # Keep partial totals visible but never use them as a comparison.
    valid: bool = True
    rows: int = 0

    def add(self, row: Record) -> bool:
        total, writers = row.get("output_blocks"), row.get("writers")
        if (
            row["lane"] != "functional"
            or not _count(total)
            or not isinstance(writers, list)
        ):
            return False
        samples = []
        for pair in writers:
            if not isinstance(pair, list) or len(pair) != 2:
                return False
            name, blocks = pair
            if (
                not isinstance(name, str)
                or not name.isprintable()
                or not re.fullmatch(r"tests/[^\[\]]+\.py(?:::\w+)+", name)
                or not _count(blocks)
                or not blocks
            ):
                return False
            samples.append((name, blocks))
        if sum(blocks for _, blocks in samples) > total:
            return False
        self.rows += 1
        self.blocks = (self.blocks or 0) + total
        self.writers.extend(samples)
        return True

    def html(self) -> str:
        if self.blocks is None and self.syncs is None:
            return ""
        parts = ["<h3>Functional test output</h3>"]
        if self.blocks is not None:
            parts.append(
                f"<p><b>{self.blocks / BLOCKS_PER_MIB:,.2f} MiB attributed output</b> "
                "from ru_oublock (512-byte blocks, self and waited children). "
                "Shared fixtures count where they run. This is separate from GNU time "
                "and does not measure physical SSD writes.</p>"
            )
        if self.syncs is not None:
            parts.append(
                f"<p>Successful fsync + fdatasync calls across the functional suite · <b>{self.syncs:,}</b></p>"
            )
        if self.writers:
            ranked = sorted(self.writers, key=lambda sample: (-sample[1], sample[0]))
            alerts = sum(blocks >= HIGH_OUTPUT for _, blocks in ranked)
            if alerts:
                parts.append(
                    '<p class="alert"><b>⚠ High output advisory · '
                    f"{alerts} test invocation{'s' if alerts != 1 else ''} "
                    f"≥ {HIGH_OUTPUT // BLOCKS_PER_MIB} MiB</b></p>"
                )
            parts.append("<h4>Top functional writers</h4><ol>")
            for name, blocks in ranked[: max(TOP_WRITERS, alerts)]:
                flag = "<b>⚠</b> " if blocks >= HIGH_OUTPUT else ""
                parts.append(
                    f"<li>{flag}{blocks / BLOCKS_PER_MIB:,.2f} MiB · <code>{escape(name)}</code></li>"
                )
            parts.append("</ol>")
        return "".join(parts)


def _metrics() -> tuple[list[Record], list[Record], _Output]:
    output = _Output()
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
                        output.valid = False
                        continue
                    if not isinstance(row, dict) or row.get("lane") not in (
                        "functional",
                        "timing",
                    ):
                        output.valid = False
                        continue
                    if "output_blocks" in row or "writers" in row:
                        if not output.add(row) or row.get("complete") is not True:
                            output.valid = False
                    elif "batch" in row:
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
            output.valid = False
            print("CI report: worker metrics unavailable")
        try:
            count = Path(path + ".syncs").read_bytes().strip()
            if re.fullmatch(rb"[0-9]{1,19}", count) and _count(int(count)):
                output.syncs = int(count)
        except OSError:
            pass
    # A failed append leaves no trace in the file. Require exactly one
    # functional lane and all expected reports before comparing totals.
    expected = [
        row.get("expected_output_rows") for row in lanes if row["lane"] == "functional"
    ]
    if (
        len(expected) != 1
        or not _count(expected[0])
        or not output.rows
        or output.rows != expected[0]
    ):
        output.valid = False
    return (
        lanes,
        sorted(batches, key=lambda row: row["seconds"], reverse=True)[:5],
        output,
    )


def _count(value: object) -> TypeGuard[int]:
    return type(value) is int and 0 <= value < 2**63


def _time(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value < 2**63
    )


@dataclass(frozen=True)
class _Source:
    sha: str
    run_id: int
    run_attempt: int

    def metadata(self) -> Record:
        return {
            "version": 1,
            "sha": self.sha,
            "run_id": self.run_id,
            "run_attempt": self.run_attempt,
        }


def _main_push(repo: str, sha: str) -> _Source | None:
    query = urlencode({"branch": "main", "event": "push", "head_sha": sha})
    for row in _records(repo, f"workflows/ci.yml/runs?{query}", "workflow_runs"):
        run, attempt = row.get("id"), row.get("run_attempt")
        if (
            row.get("event") == "push"
            and row.get("head_branch") == "main"
            and row.get("head_sha") == sha
            and _count(run)
            and run
            and _count(attempt)
            and attempt
        ):
            return _Source(sha, run, attempt)
    return None


def _download(repo: str, source: _Source) -> tuple[int, int] | None:
    name = f"ci-report-{source.run_id}-{source.run_attempt}"
    endpoint = f"runs/{source.run_id}/artifacts?name={name}"
    for item in _records(repo, endpoint, "artifacts"):
        artifact = item.get("id")
        if (
            item.get("name") != name
            or item.get("expired") is not False
            or not _count(artifact)
            or not artifact
        ):
            continue
        # Read just the small numeric sidecar in memory. Never extract an archive
        # into the checkout or execute the contents of an earlier run.
        request = _request(repo, f"artifacts/{artifact}/zip")
        with urlopen(request, timeout=5) as response:
            archive = response.read(2**20 + 1)
        if len(archive) > 2**20:
            return None
        with ZipFile(BytesIO(archive)) as report:
            info = report.getinfo("ci-report.json")
            if info.file_size > 4096 or info.compress_type not in (
                ZIP_STORED,
                ZIP_DEFLATED,
            ):
                return None
            data = json.loads(report.read(info))
        if not isinstance(data, dict) or any(
            type(data.get(k)) is not type(v) or data[k] != v
            for k, v in source.metadata().items()
        ):
            return None
        blocks, syncs = data.get("output_blocks"), data.get("syncs")
        if _count(blocks) and _count(syncs):
            return blocks, syncs
    return None


def _comparison(repo: str, sha: str, blocks: int, syncs: int) -> str:
    # Read the actual merge headers even in a shallow checkout. The PR's
    # current base on GitHub can advance while the tests are running.
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], timeout=5)
    if head.strip() != sha.encode():
        return ""
    commit = subprocess.check_output(["git", "cat-file", "-p", "HEAD"], timeout=5)
    headers = commit.partition(b"\n\n")[0]
    parents = re.findall(rb"^parent ([a-f0-9]{40})$", headers, re.MULTILINE)
    if len(parents) != 2:
        return ""
    source = _main_push(repo, parents[0].decode())
    if not source:
        return ""
    # Other jobs can still be running. Check the Linux job in the exact
    # attempt that published the artifact, independently of workflow status.
    job = _linux_job(repo, source.run_id, source.run_attempt)
    job_id = job.get("id")
    if (
        job.get("status") != "completed"
        or job.get("conclusion") != "success"
        or not _count(job_id)
        or not job_id
    ):
        return ""
    baseline = _download(repo, source)
    if baseline is None:
        return ""
    delta = blocks - baseline[0]
    calls = syncs - baseline[1]
    link = f"https://github.com/{repo}/actions/runs/{source.run_id}/job/{job_id}"
    details = (
        f'Against <a href="{link}">main {source.sha[:9]}</a> · '
        f"{delta / BLOCKS_PER_MIB:+,.2f} MiB · {calls:+,} syncs"
    )
    # Compare the raw suite increase independently of individual writer alerts.
    if delta >= PR_DELTA_OUTPUT or calls >= PR_DELTA_SYNCS:
        return f'<p class="alert"><b>⚠ Write regression advisory</b> · {details}</p>'
    return f"<p>{details}</p>"


def _writes(repo: str, run: int, attempt: int, status: str, output: _Output) -> str:
    event = os.getenv("GITHUB_EVENT_NAME")
    sha = os.getenv("GITHUB_SHA", "")
    try:
        # A reused runner directory must never publish a previous job's totals.
        (Path(os.environ["RUNNER_TEMP"]) / "ci-report.json").unlink(missing_ok=True)
    except (OSError, KeyError):
        print("CI report: could not clear write metrics")
    if status != "success":
        return ""
    unavailable = "<p>Write comparison unavailable for the tested main commit.</p>"
    if not (
        re.fullmatch("[a-f0-9]{40}", sha)
        and output.valid
        and _count(output.blocks)
        and _count(output.syncs)
    ):
        return unavailable if event == "pull_request" else ""
    if event == "push" and os.getenv("GITHUB_REF_NAME") == "main":
        data = _Source(sha, run, attempt).metadata()
        data.update(output_blocks=output.blocks, syncs=output.syncs)
        try:
            path = Path(os.environ["RUNNER_TEMP"]) / "ci-report.json"
            with path.open("x", encoding="utf-8") as stream:
                json.dump(data, stream)
        except (OSError, KeyError):
            print("CI report: could not publish write metrics")
    if event != "pull_request":
        return ""
    if os.getenv("GITHUB_TOKEN"):
        try:
            return _comparison(repo, sha, output.blocks, output.syncs) or unavailable
        except (
            OSError,
            subprocess.SubprocessError,
            HTTPException,
            ValueError,
            KeyError,
            BadZipFile,
            EOFError,
            RuntimeError,
            zlib.error,
        ):
            # Exceptions can contain signed download URLs. Keep the local
            # report usable even when the artifact is missing or corrupt.
            print("CI report: could not read the baseline")
    return unavailable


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
.alert{color:#803b00;background:#fff1ce;padding:12px;border-left:5px solid #cf7100}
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
    job = _linux_job(repo, run, attempt)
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
    lanes, batches, output = _metrics()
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
    # GitHub summaries support HTML blocks. Keep names inside escaped code
    # elements so Markdown punctuation cannot create links or alter the list.
    output_html = output.html() + _writes(repo, run, attempt, status, output)
    if output_html:
        summary.append(output_html)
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
{"<section>" + output_html + "</section>" if output_html else ""}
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
