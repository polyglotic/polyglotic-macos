"""The workflows' checkouts keep no credentials.

By default `actions/checkout` writes the job's token into the checkout's
git config, where every later step can read it - and so can anything a
dependency runs during `uv sync`, the tests or the build. No job here
fetches or pushes with the checkout's credentials (the secret scan lists a
pull request's commits through the API with its own `GITHUB_TOKEN`; the
release's publish job uses `GH_TOKEN` for `gh release create`), so every
checkout says `persist-credentials: false`.
Read as the YAML GitHub reads.
"""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from tools import ci_lock

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def checkouts() -> list[tuple[str, dict[str, Any]]]:
    """Every `actions/checkout` step, as (workflow / job, step)."""
    found = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job_id, job in workflow["jobs"].items():
            for step in job.get("steps") or []:
                if str(step.get("uses", "")).startswith("actions/checkout@"):
                    found.append((f"{path.name} / {job_id}", step))
    return found


def test_every_checkout_keeps_no_credentials() -> None:
    found = checkouts()
    assert len(found) >= 6, "ci, secrets, audit, package and release's two"
    keeping = [
        where
        for where, step in found
        if (step.get("with") or {}).get("persist-credentials") is not False
    ]
    assert keeping == [], "add `persist-credentials: false` to their checkout"


@pytest.mark.parametrize("job", ["static", "linux"])
def test_linux_jobs_are_independent_blocking_checks_on_the_private_pool(
    job: str,
) -> None:
    ci = workflow("ci.yml")
    check = ci["jobs"][job]
    assert "needs" not in check
    assert not check.get("continue-on-error")
    assert check["runs-on"] == ["sola-linux-lg"]
    assert ci["permissions"] == {"contents": "read"}
    assert not runs("ci.yml", job, "pull_request", same_repository=False)
    assert "PUBLIC_COPY_" not in str(check)
    install = next(s for s in check["steps"] if s.get("id") == "install")
    assert "uv sync --locked" in install["run"]
    checkout = next(s for s in check["steps"] if uses(s, "actions/checkout@"))
    # The ledger needs the PR base. Release compatibility tests need older commits.
    assert checkout["with"]["fetch-depth"] == (2 if job == "static" else 0)


def test_the_linux_test_job_keeps_the_report_name_and_runs_both_suites() -> None:
    linux = workflow("ci.yml")["jobs"]["linux"]
    assert linux["name"] == "Checks (Linux)"
    steps = {step.get("name"): step.get("run", "") for step in linux["steps"]}
    assert "tools/linux_qt_libs.sh" in steps["Qt's system libraries"]
    assert "tools.i18n build" in steps["The interface's translations (.qm)"]
    assert steps["Sync tracer integration tests"] == (
        "uv run --no-sync python -m pytest -q tests/test_ci_syncs.py -k test_real_strace_"
    )
    assert steps["Functional tests"] == (
        "uv run --no-sync python -m tools.ci_syncs -- python -m tools.linux_ci functional"
    )
    assert steps["Timing tests"] == (
        "uv run --no-sync python -m tools.linux_ci timing --quiet"
    )


@pytest.mark.parametrize("job", ["linux", "static"])
def test_linux_cache_lifetime(job: str) -> None:
    steps = workflow("ci.yml")["jobs"][job]["steps"]
    options = " --types" if job == "static" else ""
    checkout, setup, *_, cleanup = steps
    assert checkout["uses"].startswith("actions/checkout@")
    assert setup["if"] == "${{ runner.environment == 'self-hosted' }}"
    assert setup["continue-on-error"] is True
    assert setup["run"] == "python3 -B -m tools.ci_cache setup" + options
    root = f"steps.{setup['id']}.outputs.root"
    assert cleanup["if"] == "${{ always() && " + root + " != '' }}"
    assert cleanup["env"] == {"CACHE_ROOT": "${{ " + root + " }}"}
    assert cleanup["run"] == 'python3 -B -m tools.ci_cache cleanup "$CACHE_ROOT"'


def test_linux_mypy_cache_warms_checks_without_gating_them() -> None:
    steps = workflow("ci.yml")["jobs"]["static"]["steps"]
    pin = "55cc8345863c7cc4c66a329aec7e433d2d1c52a9"
    restore, save = [
        s for s in steps if s.get("with", {}).get("path") == ".mypy_cache/*"
    ]
    assert restore["uses"] == f"actions/cache/restore@{pin}"
    assert save["uses"] == f"actions/cache/save@{pin}"
    install = next(s for s in steps if s.get("id") == "install")
    (checks,) = [s for s in steps if "mypy" in s.get("run", "")]
    assert (
        steps.index(install)
        < steps.index(restore)
        < steps.index(checks)
        < steps.index(save)
    )
    assert (
        restore["if"]
        == checks["if"]
        == "${{ !cancelled() && steps.install.outcome == 'success' }}"
    )
    assert not checks.get("continue-on-error")
    assert restore["continue-on-error"] is save["continue-on-error"] is True

    inputs = restore["with"]
    prefix = (
        "mypy-v1-${{ runner.os }}-${{ runner.arch }}-"
        "${{ hashFiles('.python-version', 'pyproject.toml', 'uv.lock') }}-"
    )
    assert inputs["restore-keys"].splitlines() == [prefix]
    assert inputs["key"] == prefix + "${{ github.sha }}"
    outputs = f"steps.{restore['id']}.outputs"
    assert save["with"]["key"] == "${{ " + outputs + ".cache-primary-key }}"
    assert save["if"] == (
        "${{ !cancelled() && github.event_name == 'push' && github.ref == 'refs/heads/main'"
        f" && steps.{checks['id']}.outcome == 'success' && {outputs}.cache-hit != 'true'"
        " }}"
    )


def test_linux_qt_smoke_uses_the_installed_environment_before_tests() -> None:
    steps = workflow("ci.yml")["jobs"]["linux"]["steps"]
    by_id = {step["id"]: step for step in steps if "id" in step}
    smoke = by_id["qt_smoke"]
    assert '>> "$GITHUB_ENV"' in by_id["qtlibs"]["run"]
    assert "uv sync --locked" in by_id["install"]["run"]
    for prerequisite in ("qtlibs", "install"):
        assert steps.index(by_id[prerequisite]) < steps.index(smoke)
        assert f"steps.{prerequisite}.outcome == 'success'" in smoke["if"]
    assert smoke["run"] == "uv run --no-sync python -m tools.linux_qt_smoke"
    for name in ("Functional tests", "Sync tracer integration tests", "Timing tests"):
        lane = next(step for step in steps if step.get("name") == name)
        assert steps.index(smoke) < steps.index(lane)
        assert "steps.qt_smoke.outcome == 'success'" in lane["if"]


RETIRED_LINUX_LABELS = {"linux", "light", "desktop-full-linux"}
"""Generic Linux can match unrelated hosts. The light and desktop-full-linux
labels route work to GPUbox instead of the shared Sola pool."""


def labels(runs_on: object) -> set[str]:
    """A job's runner labels, lower-cased, an expression's words included."""
    if isinstance(runs_on, list):
        return {str(label).lower() for label in runs_on}
    return {word.lower() for word in re.findall(r"[\w.-]+", str(runs_on))}


def test_no_job_targets_generic_linux_or_the_retired_linux_runners() -> None:
    affected = [
        f"{path.name} / {job_id}: {job['runs-on']}"
        for path in sorted(WORKFLOWS.glob("*.y*ml"))
        for job_id, job in workflow(path.name)["jobs"].items()
        if "runs-on" in job and labels(job["runs-on"]) & RETIRED_LINUX_LABELS
    ]
    assert affected == []
    assert labels(["self-hosted", "Linux"]) & RETIRED_LINUX_LABELS  # the test can fail
    assert workflow("release.yml")["jobs"]["tag"]["runs-on"] == ["sola-linux-lg"]


def test_checks_on_windows_run_on_any_runner_labelled_checks() -> None:
    """Check the workflow triggers and runner selection for desktop CI."""
    windows = yaml.safe_load((WORKFLOWS / "windows.yml").read_text(encoding="utf-8"))
    release = yaml.safe_load((WORKFLOWS / "release.yml").read_text(encoding="utf-8"))
    assert windows["jobs"]["checks"]["runs-on"] == ["checks"]
    assert windows["jobs"]["checks"]["timeout-minutes"] >= 60
    assert windows["jobs"]["ui-lab"]["runs-on"] == ["gpubox"]
    # Release secrets stay on the designated self-hosted runner.
    assert release["jobs"]["release"]["runs-on"] == ["self-hosted", "windows"]
    assert release["jobs"]["tag"]["runs-on"] == ["sola-linux-lg"]


def test_windows_ci_jobs_target_gpubox() -> None:
    """Self-hosted Windows CI jobs run on GPUbox, except the
    release. The dependency audit and the dictionary packs left
    Windows for Sola's Linux pool, so they run there, never on the live PC."""
    assert workflow("windows.yml")["jobs"]["ui-lab"]["runs-on"] == ["gpubox"]
    assert workflow("audit.yml")["jobs"]["pip-audit"]["runs-on"] == ["sola-linux-lg"]
    assert workflow("dictionary-packs.yml")["jobs"]["packs"]["runs-on"] == [
        "sola-linux-lg"
    ]
    # The release job holds the feed-signing key and the upload token; it stays
    # on the designated self-hosted runner.
    assert workflow("release.yml")["jobs"]["release"]["runs-on"] == [
        "self-hosted",
        "windows",
    ]
    package_runs_on = str(workflow("package.yml")["jobs"]["package"]["runs-on"])
    assert '["gpubox"]' in package_runs_on
    assert "self-hosted" not in package_runs_on


def test_cold_pack_budget_fits() -> None:
    # Model 93 pinned downloads at the slow Spanish link rate.
    download_seconds = 1_484_206_394 / 231_000
    # Minutes for builds, retries, setup, checks and cache transfers.
    other_minutes = 26 + 20 + 5 + 5 + 15
    job = workflow("dictionary-packs.yml")["jobs"]["packs"]
    assert job["timeout-minutes"] * 60 >= download_seconds + other_minutes * 60


def test_packs_save_verified_sources_after_failed_build() -> None:
    """A failed build must still publish its progress and fail the job."""
    job = workflow("dictionary-packs.yml")["jobs"]["packs"]
    steps = job["steps"]
    pin = "55cc8345863c7cc4c66a329aec7e433d2d1c52a9"
    actions = [step.get("uses") for step in steps]
    build = next(
        i
        for i, step in enumerate(steps)
        if step.get("run") == "uv run --no-sync python -m tools.dictionaries.packs"
    )
    restore = actions.index(f"actions/cache/restore@{pin}")
    save = actions.index(f"actions/cache/save@{pin}")
    assert restore < build < save
    assert "always()" in steps[save]["if"]
    assert not job.get("continue-on-error")
    assert not steps[build].get("continue-on-error")


def test_packs_can_extend_a_partial_cache() -> None:
    """Model immutable entries, newest prefix match first, across a retry and a new
    run."""
    steps = workflow("dictionary-packs.yml")["jobs"]["packs"]["steps"]
    restore = next(s["with"] for s in steps if uses(s, "actions/cache/restore@"))
    save = next(s["with"] for s in steps if uses(s, "actions/cache/save@"))
    for inputs in (restore, save):
        assert inputs["path"].splitlines() == [
            "build/dictionary-sources/*",
            "!build/dictionary-sources/*.part",
            "!build/dictionary-sources/*.bad",
        ]

    pins = "${{ hashFiles('tools/dictionaries/sources.py', 'tools/dictionaries/treebanks.py') }}"
    prefix = f"dictionary-pack-sources-{pins}-"
    assert restore["restore-keys"].splitlines() == [prefix]
    assert restore["key"] == save["key"]
    entries: dict[str, set[str]] = {}

    def attempt(run: int, number: int, finished: str) -> set[str]:
        key = save["key"].replace("${{ github.run_id }}", str(run))
        key = key.replace("${{ github.run_attempt }}", str(number))
        assert key.startswith(prefix)
        assert key not in entries, "a cache entry cannot be overwritten"
        restored = next(
            (entries[k] for k in reversed(entries) if k.startswith(prefix)), set()
        )
        entries[key] = restored | {finished}
        return restored

    assert attempt(10, 1, "first") == set()  # then the next download fails
    assert attempt(10, 2, "second") == {"first"}
    assert attempt(11, 1, "third") == {"first", "second"}


def test_the_linux_tests_draw_chinese_with_a_real_font() -> None:
    """With DejaVu alone the runner drew Chinese as empty
    boxes, and timed every Chinese layout through Qt's search for a font
    that has it - the pinyin budgets measured what no learner sees. The
    libraries the Linux job unpacks include a font with Chinese in it."""
    script = (WORKFLOWS.parents[1] / "tools" / "linux_qt_libs.sh").read_text(
        encoding="utf-8"
    )
    wanted = re.search(r"^wanted=\(([^)]*)\)", script, re.MULTILINE)
    assert wanted, "linux_qt_libs.sh's list of packages"
    cjk = {"fonts-wqy-microhei", "fonts-wqy-zenhei", "fonts-noto-cjk"}
    assert cjk & set(wanted[1].split()), "a CJK font among the packages"


def test_the_install_test_runs_only_in_a_runners_own_account() -> None:
    """Decision 0045: on the
    PC, Windows package installs the build only when run by hand with
    `install_here`, after checking the job runs as a runner's own Windows
    account - and uninstalls it only after that check passed, so a job in
    the user's account can neither install nor uninstall their copy."""
    package = yaml.safe_load((WORKFLOWS / "package.yml").read_text(encoding="utf-8"))
    steps = package["jobs"]["package"]["steps"]
    names = [str(step.get("name", "")) for step in steps]
    guard = names.index(
        "This job runs in a runner's own Windows account, not the user's"
    )
    install = names.index("Install it here, as a tester would (Setup.exe, silently)")
    uninstall = names.index("Uninstalled again, on the PC")
    assert guard < install < uninstall
    assert steps[guard]["if"] == (
        "${{ runner.environment != 'github-hosted' && inputs.install_here }}"
    )
    assert "polyglotic-runner|polyglotic-runner[0-9])" in steps[guard]["run"]
    assert "IN_RUNNER_ACCOUNT=yes" in steps[guard]["run"]
    on_github_or_here = (
        "${{ runner.environment == 'github-hosted' || inputs.install_here }}"
    )
    installing = [
        s for s in steps if "Polyglotic/current/Polyglotic.exe" in str(s.get("run", ""))
    ]
    assert len(installing) == 2
    assert all(s["if"] == on_github_or_here for s in installing)
    assert steps[uninstall]["if"] == "${{ always() && env.IN_RUNNER_ACCOUNT == 'yes' }}"
    assert sum("IN_RUNNER_ACCOUNT=yes" in str(s.get("run", "")) for s in steps) == 1


def workflow(name: str) -> dict[Any, Any]:
    """A workflow as GitHub reads it (YAML reads the key `on` as True)."""
    found: dict[Any, Any] = yaml.safe_load(
        (WORKFLOWS / name).read_text(encoding="utf-8")
    )
    return found


def uses(step: dict[str, Any], action: str) -> bool:
    return str(step.get("uses", "")).startswith(action)


def test_a_release_hands_nothing_over_through_the_artifact_storage() -> None:
    release = workflow("release.yml")
    steps = [step for job in release["jobs"].values() for step in job.get("steps", [])]
    assert not [
        s
        for s in steps
        if uses(s, "actions/upload-artifact@") or uses(s, "actions/download-artifact@")
    ]
    assert not [job for job in release["jobs"].values() if "uses" in job], (
        "a called workflow is a job of its own: its build would need handing over"
    )
    job = release["jobs"]["release"]
    runs = [str(s.get("run", "")) for s in job["steps"]]
    assert any(
        s.get("uses") == "./.github/actions/build-and-pack" for s in job["steps"]
    )
    assert any("tools.package.promote unpack" in run for run in runs)
    assert any("tools/package/publish.sh" in run for run in runs)
    assert any("gh release create" in run for run in runs)
    # what the publish takes is checked on the job's own disk, dry runs too
    check = next(s for s in job["steps"] if s.get("name", "").startswith("What the"))
    assert "if" not in check


def test_only_release_builds_windows_automatically_on_version_tags() -> None:
    package = workflow("package.yml")
    release = workflow("release.yml")
    assert set(package[True]) == {"workflow_dispatch"}
    inputs = package[True]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"github_hosted", "install_here"}
    for option in inputs.values():
        assert option["type"] == "boolean" and option["default"] is False
    assert set(release[True]) == {"push", "workflow_dispatch"}
    assert release[True]["push"] == {"tags": ["v*"]}

    # A rehearsal checks the same build as a release without publishing it.
    assert package["permissions"] == {"contents": "read"}
    for job in (package["jobs"]["package"], release["jobs"]["release"]):
        actions = [step.get("uses") for step in job["steps"]]
        assert actions.count("./.github/actions/build-and-pack") == 1
        runs = " ".join(str(s.get("run", "")) for s in job["steps"])
        assert "tools.package.build" not in runs, "build through the shared steps"


def test_the_rehearsal_keeps_one_optional_artifact_for_a_day() -> None:
    """A release builds on its own disk (decision 0050), so full artifact
    storage mustn't fail the rehearsal used by release_check."""
    [upload] = [
        step
        for step in workflow("package.yml")["jobs"]["package"]["steps"]
        if uses(step, "actions/upload-artifact@")
    ]
    assert "if" not in upload
    assert upload["continue-on-error"] is True
    assert upload["with"]["retention-days"] == 1
    assert upload["with"]["path"].splitlines() == [
        "releases",
        "build/package/SHA256SUMS",
        "build/package/summary.json",
    ]


def test_the_store_package_is_the_same_build_recorded_beside_the_installer() -> None:
    """Decision 0056: one build, packed twice - the
    MSIX is packed in the shared steps from the folder Velopack packs, and
    checked to hold its files; a promotion packs it from the promoted
    files; the Release records it with the channel's installer, outside
    releases/, which the update feed is made from."""
    action = yaml.safe_load(
        (WORKFLOWS.parent / "actions" / "build-and-pack" / "action.yml").read_text(
            encoding="utf-8"
        )
    )
    steps = [str(s.get("run", "")) for s in action["runs"]["steps"]]
    velopack = next(i for i, run in enumerate(steps) if "tools/package/pack.sh" in run)
    store = next(i for i, run in enumerate(steps) if "tools.package.msix pack" in run)
    assert store > velopack
    assert "dist/Polyglotic" in steps[store] and "msix compare" in steps[store]
    assert "releases/" not in steps[store]
    release = " ".join(
        str(s.get("run", ""))
        for s in workflow("release.yml")["jobs"]["release"]["steps"]
    )
    assert 'tools.package.msix pack "${TAG#v}" build/promote/app' in release
    assert 'files+=("$store")' in release


HOUR_MEMORY = (
    "tests/ui/test_memory_over_an_evening.py"
    "::test_an_hour_of_captions_once_full_keeps_little"
)
"""The evening's memory budget, measured in a process of its own."""


def test_an_evenings_memory_is_measured_in_a_process_of_its_own() -> None:
    runs = [
        str(step.get("run", ""))
        for step in workflow("windows.yml")["jobs"]["checks"]["steps"]
    ]
    suite = [
        r
        for r in runs
        if r.endswith(f" tools.windows_checks parallel --deselect {HOUR_MEMORY}")
    ]
    alone = [
        r for r in runs if r.endswith(f" pytest {HOUR_MEMORY} -p no:cacheprovider")
    ]
    assert len(suite) == 1 and len(alone) == 1
    assert runs.index(alone[0]) > runs.index(suite[0])
    assert not [r for r in runs if r.endswith(" pytest")]


def test_the_start_is_timed_alone_and_the_heavy_steps_share_the_pc() -> None:
    """The two Windows runners share one PC, and the
    start went over its budget while the other ran its tests or the UI
    lab's four-at-a-time language walk. The start's step holds the PC's
    lock alone (`tools/ci_lock.py`); those heavy steps hold it shared."""
    windows = workflow("windows.yml")
    runs = {
        job: [str(step.get("run", "")) for step in windows["jobs"][job]["steps"]]
        for job in ("checks", "ui-lab")
    }
    every = [run for steps in runs.values() for run in steps]
    start = [run for run in every if "test_start_with_a_big_learner" in run]
    assert start and all(
        r.startswith("uv run --no-sync python -m tools.ci_lock alone -- ")
        for r in start
    )
    shared = [
        run
        for run in every
        if "ui_lab languages " in run or "tools.windows_checks parallel " in run
    ]
    assert len(shared) == 2
    assert all(
        r.startswith("uv run --no-sync python -m tools.ci_lock shared ") and " -- " in r
        for r in shared
    )


LAB_WORK_MINUTES = 35


def test_one_ui_lab_at_a_time_on_the_pc_and_none_dropped() -> None:
    lab = workflow("windows.yml")["jobs"]["ui-lab"]
    group = lab["concurrency"]
    assert group["group"] == "ui-lab-on-the-pc"  # fixed: no ${{ }} per run
    assert group["queue"] == "max"
    assert not group.get("cancel-in-progress", False)


def test_the_ui_labs_walks_outwait_a_whole_checks_run() -> None:
    windows = workflow("windows.yml")
    lab = windows["jobs"]["ui-lab"]
    minutes = float(lab["env"][ci_lock.MINUTES_VARIABLE])
    assert minutes >= windows["jobs"]["checks"]["timeout-minutes"]
    assert lab["timeout-minutes"] >= LAB_WORK_MINUTES + minutes
    locked = [
        str(step.get("run", ""))
        for step in lab["steps"]
        if "tools.ci_lock " in str(step.get("run", ""))
    ]
    assert len(locked) >= 7  # five walks, the languages, the starts
    assert not [r for r in locked if "--most-minutes" in r]  # the job's, once


def test_the_ui_lab_gates_memory_before_each_pass_and_lowers_untimed_priority() -> None:
    """Before the gate's first pass and before each
    language and text-size pass, CI waits for `ui_lab.min_free_gb` (3.5 GB,
    range 2-12) so live and the user's PC keep headroom. The untimed
    `languages` pass runs at below-normal priority; timed `alone` passes stay
    at normal priority so normal-priority background work cannot preempt
    their 4-50 ms wall-clock budgets."""
    windows = workflow("windows.yml")
    lab = windows["jobs"]["ui-lab"]
    checks = windows["jobs"]["checks"]

    assert lab["runs-on"] == ["gpubox"]
    floor = ci_lock.checked_min_free_gb(float(lab["env"][ci_lock.MIN_FREE_GB_VARIABLE]))
    assert floor == 2.0
    assert ci_lock.MIN_FREE_GB.default == 3.5
    assert ci_lock.WORKER_MIN_FREE_GB.default == 3.5
    assert ci_lock.MIN_FREE_GB_VARIABLE not in (checks.get("env") or {})

    passes = [
        str(step.get("run", ""))
        for step in lab["steps"]
        if "tools.ui_lab" in str(step.get("run", ""))
    ]
    assert len(passes) == 6  # first pass, 200%, languages, largest, zh_CN, zh_TW
    assert all("tools.ci_lock " in run for run in passes)
    assert all("--failed-only-images" in run for run in passes)
    assert not [run for run in passes if "--min-free-gb" in run]

    languages_pass = [run for run in passes if "tools.ui_lab languages" in run]
    timed_passes = [run for run in passes if "tools.ui_lab languages" not in run]
    assert len(languages_pass) == 1
    assert "--below-normal" in languages_pass[0]
    assert "tools.ui_lab languages" in languages_pass[0]
    assert "--jobs 5" in languages_pass[0]
    assert "--worker-min-free-gb 1.5" in languages_pass[0]
    assert all(
        "tools.ci_lock alone" in run and "--below-normal" not in run
        for run in timed_passes
    )


def test_main_is_the_ui_labs_mandatory_timing_measurement() -> None:
    windows = workflow("windows.yml")
    runs = [
        str(step.get("run", ""))
        for step in windows["jobs"]["ui-lab"]["steps"]
        if "tools.ui_lab --out build/ui-lab --gate" in str(step.get("run", ""))
    ]
    assert len(runs) == 1
    assert "github.ref == 'refs/heads/main'" in runs[0]
    assert "--require-timings" in runs[0]


MOST_DAYS_KEPT = 7
"""Limit artifact retention to keep packaged builds within the storage allowance."""


def test_upload_retention_and_failure_policy() -> None:
    """Limit retention and tolerate failed uploads only for diagnostics."""
    distribution = {
        ("linux-release.yml", "linux-publish-${{ github.run_id }}"),
        ("macos.yml", "macos-release-${{ github.run_id }}"),
        ("macos.yml", "macos-app-${{ github.run_id }}"),
        ("macos.yml", "macos-preview-dmg-${{ github.run_id }}"),
    }
    uploads = [
        (path.name, step)
        for path in sorted(WORKFLOWS.glob("*.y*ml"))
        for job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].values()
        for step in job.get("steps", [])
        if uses(step, "actions/upload-artifact@")
    ]
    assert uploads
    for name, step in uploads:
        kept = step.get("with", {}).get("retention-days")
        if name == "ci.yml" and step.get("name") == "Upload Linux CI report":
            assert kept is None
        else:
            assert isinstance(kept, int) and 1 <= kept <= MOST_DAYS_KEPT, (name, step)
        if (name, step["with"].get("name")) in distribution:
            assert "continue-on-error" not in step, (name, step)
            if name == "macos.yml":
                assert step["with"].get("if-no-files-found") == "error", (name, step)
        else:
            assert step.get("continue-on-error") is True, (name, step)
    secrets_steps = workflow("secrets.yml")["jobs"]["secrets"]["steps"]
    assert not any(uses(step, "actions/upload-artifact@") for step in secrets_steps)
    scan = next(
        step["run"] for step in secrets_steps if step.get("name") == "Scan Git history"
    )
    assert "gitleaks" in scan and "--redact=100" in scan


def runs(
    workflow_name: str,
    job: str,
    event: str,
    *labels: str,
    draft: bool = False,
    same_repository: bool = True,
    ref: str = "refs/heads/main",
    base_ref: str = "",
    step: str | None = None,
    scenario: str = "",
) -> bool:
    """Whether a job's `if` lets it run for this event, read as GitHub would
    for the few forms the workflows use: `github.event_name`, `github.ref`,
    `inputs.scenario`, the PR's `draft` and `contains(...labels.*.name, '...')`,
    with `!`, `&&`, `||`, `!=` and `==`. A job without an `if` always runs."""
    selected = workflow(workflow_name)["jobs"][job]
    if step:
        selected = next(s for s in selected["steps"] if s.get("name") == step)
    condition = str(selected.get("if", "${{ true }}"))
    expression = condition.strip().removeprefix("${{").removesuffix("}}")
    # Only stacked PRs may change routing by label. An unrecognised label
    # predicate must fail the check below even when no PR has that label.
    expression = expression.replace(
        "contains(github.event.pull_request.labels.*.name, 'stacked')",
        "('stacked' in labels)",
    )
    expression = re.sub(
        r"startsWith\(github\.(ref|base_ref),\s*'([^']+)'\)",
        r"\1.startswith('\2')",
        expression,
    )
    # Evaluate the step after its prerequisites succeed.
    expression = expression.replace("!cancelled()", "True")
    for prerequisite in ("qt_smoke", "qm"):
        expression = expression.replace(
            f"steps.{prerequisite}.outcome == 'success'", "True"
        )
    expression = expression.replace("github.event.pull_request.draft", "draft")
    expression = expression.replace(
        "github.event.pull_request.head.repo.full_name == github.repository",
        "same_repository",
    )
    pull_request = event == "pull_request"
    return bool(
        expression_value(
            expression,
            event=event,
            ref=ref,
            base_ref=base_ref,
            scenario=scenario,
            same_repository=same_repository,
            labels=list(labels) if pull_request else [],
            draft=draft if pull_request else None,
        )
    )


def expression_value(expression: str, **context: object) -> object:
    """Evaluate the small subset shared by job conditions and concurrency keys."""
    expression = expression.replace("inputs.scenario", "scenario")
    expression = expression.replace("github.event.pull_request.number", "number")
    expression = expression.replace("github.event_name", "event")
    expression = re.sub(r"github\.(ref|sha|run_id|workflow)\b", r"\1", expression)
    assert "github." not in expression, f"unsupported GitHub expression {expression}"
    expression = expression.replace("&&", " and ").replace("||", " or ")
    expression = re.sub(r"!(?!=)", " not ", expression).replace("true", "True")
    # The repo's own workflow, translated above, with no builtins.
    return eval(expression.strip(), {"__builtins__": {}}, context)


def concurrency(
    name: str, event: str, run_id: int, *, ref: str = "refs/heads/main", number: int = 7
) -> tuple[str, bool]:
    """Model a run's cancellation group, including CI calling windows.yml."""
    selected = workflow(name)
    policy = selected["concurrency"]

    def value(match: re.Match[str]) -> str:
        return str(
            expression_value(
                match[1],
                event=event,
                number=number if event == "pull_request" else None,
                ref=ref,
                run_id=run_id,
                sha=f"{run_id:040x}",
                workflow="CI" if name == "windows.yml" else selected["name"],
            )
        )

    group = re.sub(r"\$\{\{(.*?)\}\}", value, policy["group"])
    cancel = re.sub(r"\$\{\{(.*?)\}\}", value, str(policy["cancel-in-progress"]))
    assert cancel in {"True", "False"}
    return group, cancel == "True"


@pytest.mark.parametrize("name", ["ci.yml", "windows.yml", "audit.yml", "secrets.yml"])
def test_newer_pr_checks_only_supersede_the_same_pr(name: str) -> None:
    group, cancel = concurrency(name, "pull_request", 1)
    assert cancel
    assert concurrency(name, "pull_request", 2) == (group, True)
    assert concurrency(name, "pull_request", 3, number=8)[0] != group
    if name != "secrets.yml":
        first = concurrency(name, "workflow_dispatch", 7)[0]
        second = concurrency(name, "workflow_dispatch", 8)[0]
        assert len({group, first, second}) == 3


def test_newer_main_pushes_keep_all_secret_ranges_and_qualification_runs() -> None:
    first, second = (concurrency("secrets.yml", "push", run) for run in (1, 2))
    assert first[0] != second[0] and not first[1] and not second[1]
    main, cancel = concurrency("ci.yml", "push", 1)
    assert cancel and concurrency("ci.yml", "push", 2) == (main, True)
    groups = {main}
    for event, ref, run in (
        ("workflow_dispatch", "refs/heads/main", 3),
        ("workflow_dispatch", "refs/tags/v1", 4),
        ("push", "refs/tags/v1", 5),
    ):
        for name in ("ci.yml", "windows.yml"):
            group, _ = concurrency(name, event, run, ref=ref)
            assert group not in groups
            groups.add(group)


def test_ci_runs_on_pushes_to_main_and_the_tags_that_start_release() -> None:
    push = workflow("ci.yml")[True]["push"]
    assert push["branches"] == ["main"]
    assert push["tags"] == workflow("release.yml")[True]["push"]["tags"]

    for ref in ("refs/heads/main", "refs/tags/v0.2.1"):
        assert runs("ci.yml", "linux", "push", ref=ref)
        assert runs("ci.yml", "linux", "push", ref=ref, step="Functional tests")
    assert runs("ci.yml", "windows", "push", ref="refs/tags/v0.2.1")
    assert not runs("ci.yml", "windows", "push", ref="refs/heads/main")
    assert not runs("ci.yml", "windows", "push", ref="refs/heads/release/0.2.0")
    for job in ("checks", "ui-lab"):
        assert runs("windows.yml", job, "push", ref="refs/tags/v0.2.1")


def test_extra_checks_run_on_demand_without_schedules() -> None:
    for path in WORKFLOWS.glob("*.y*ml"):
        assert "schedule" not in workflow(path.name)[True], path.name
    feed = workflow("feed-check.yml")
    assert set(feed[True]) == {"workflow_dispatch"}
    assert feed["jobs"]["feed"]["if"] == "vars.UPDATE_FEED != ''"


def test_ready_prs_run_linux_and_leave_windows_to_the_path_filters() -> None:
    ci = workflow("ci.yml")
    assert ci[True]["pull_request"]["branches-ignore"] == ["sandbox/**"]
    assert runs("ci.yml", "linux", "pull_request")
    assert not runs("ci.yml", "windows", "pull_request")
    for job in ("linux", "static"):
        assert not runs("ci.yml", job, "pull_request", "stacked")
        assert not runs("ci.yml", job, "pull_request", draft=True)
    assert not runs("secrets.yml", "secrets", "pull_request", draft=True)
    assert runs("secrets.yml", "secrets", "pull_request")
    assert runs("secrets.yml", "secrets", "pull_request", "stacked")
    assert runs("secrets.yml", "secrets", "push")
    for name in ("ci.yml", "windows.yml", "secrets.yml"):
        types = workflow(name)[True]["pull_request"]["types"]
        assert "ready_for_review" in types and "synchronize" in types, name
        assert "labeled" not in types, f"{name}: a label starts nothing"


def test_manual_ci_includes_the_standalone_windows_checks() -> None:
    ci = workflow("ci.yml")
    assert "workflow_dispatch" in ci[True]
    assert set(ci["jobs"]) == {"linux", "static", "windows"}
    assert all(runs("ci.yml", job, "workflow_dispatch") for job in ci["jobs"])
    caller = ci["jobs"]["windows"]
    assert "needs" not in caller
    assert caller["uses"] == "./.github/workflows/windows.yml"
    windows = workflow("windows.yml")
    assert set(windows[True]) == {"workflow_call", "workflow_dispatch", "pull_request"}
    assert set(windows["jobs"]) == {"checks", "ui-lab"}
    assert all(runs("windows.yml", job, "workflow_dispatch") for job in windows["jobs"])


def test_lint_and_types_run_on_every_pull_request_once() -> None:
    """mypy checks as win32 on any machine, so only the static job needs it."""
    ci = workflow("ci.yml")["jobs"]
    assert ci["static"]["if"] == ci["linux"]["if"]
    static = [
        line for s in ci["static"]["steps"] for line in s.get("run", "").splitlines()
    ]
    assert not any("tools.linux_ci" in line for line in static)
    tests = [
        line
        for job in (ci["linux"], workflow("windows.yml")["jobs"]["checks"])
        for step in job["steps"]
        for line in step.get("run", "").splitlines()
    ]
    for command in (
        "uv run --no-sync ruff check --output-format=full",
        "uv run --no-sync ruff format --check",
        "uv run --no-sync mypy",
        "uv run --no-sync python -m tools.mypy_platforms",
        "uv run --no-sync lint-imports",
    ):
        assert static.count(command) == 1 and command not in tests, command


def github_path(pattern: str) -> re.Pattern[str]:
    """A workflow `paths` pattern as GitHub matches it: `**` any characters,
    `*` any but `/`, `?` one character."""
    regex = ""
    for part in re.split(r"(\*\*/?|\*|\?)", pattern):
        if part in ("**", "**/"):
            regex += "(?:.*/)?" if part == "**/" else ".*"
        elif part == "*":
            regex += "[^/]*"
        elif part == "?":
            regex += "[^/]"
        else:
            regex += re.escape(part)
    return re.compile(regex + r"\Z")


def test_github_path_matches_nested_paths_only_with_a_double_star() -> None:
    assert github_path("tests/**/test_*.py").match("tests/ui/test_x.py")
    assert not github_path("tools/*.py").match("tools/ui_lab/lab.py")


def test_ci_runs_for_test_inputs_and_skips_unrelated_markdown() -> None:
    triggers = workflow("ci.yml")[True]
    checked = {
        # Linux runs the caller and trigger tests even for a CI-only edit.
        ".github/workflows/ci.yml",
        "src/app.py",
        "RELEASE-NOTES.md",
        "THIRD_PARTY_NOTICES.md",
        "docs/decisions/9999-new-record.md",
        "docs/design/DESIGN.md",
        "docs/display/RULEBOOK.md",
        "docs/rule-cases/README.md",
        "docs/rule-cases/display.json",
        "src/polyglotic_desktop/platform/data/samples/CREDITS.md",
    }
    skipped = {
        "README.md",
        ".github/pull_request_template.md",
        "docs/decisions/template.md",
        "docs/macos.md",
        "docs/display/DECIDING.md",
    }
    for event in ("pull_request", "push"):
        # The last matching pattern decides each file, including re-inclusions.
        selected: set[str] = set()
        for pattern in triggers[event]["paths"]:
            match = github_path(pattern.removeprefix("!"))
            matches = {path for path in checked | skipped if match.match(path)}
            if pattern.startswith("!"):
                selected -= matches
            else:
                selected |= matches
        assert selected == checked, event


@pytest.mark.parametrize("job", ["checks", "ui-lab"])
def test_windows_pr_checks_only_take_ready_internal_non_stacked_changes(
    job: str,
) -> None:
    name = "windows.yml"
    pr = workflow(name)[True]["pull_request"]
    assert pr["branches-ignore"] == ["sandbox/**"]
    assert set(pr["types"]) == {"opened", "synchronize", "reopened", "ready_for_review"}
    assert runs(name, job, "pull_request")
    assert not runs(name, job, "pull_request", draft=True)
    assert not runs(name, job, "pull_request", same_repository=False)
    assert not runs(name, job, "pull_request", "stacked")


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        (["uv.lock"], False),
        (["pyproject.toml"], False),
        ([".github/workflows/ci.yml"], False),
        ([".github/workflows/windows.yml"], True),
        (["tools/ci_lock.py"], True),
        (["tools/start_record.py"], True),
        (["tools/timing_record.py"], True),
        (["tools/ci_lock.py", "uv.lock"], True),
        ([".github/workflows/ci.yml", "pyproject.toml"], False),
        ([".github/workflows/ci.yml", "tools/ci_lock.py"], True),
        (
            [
                "src/polyglotic_desktop/main.py",
                "src/polyglotic_desktop/ui_next/home.py",
                "tools/ui_lab/goldens/home.png",
                "tests/test_windows_hotkeys.py",
                "translations/polyglotic_ja.ts",
            ],
            False,
        ),
    ],
)
def test_windows_routing_on_a_ready_pr(changes: list[str], expected: bool) -> None:
    paths = workflow("windows.yml")[True]["pull_request"]["paths"]
    assert (
        any(github_path(p).match(path) for p in paths for path in changes) == expected
    )


def test_windows_checks_verify_locked_native_dependencies_before_the_suite() -> None:
    windows = workflow("windows.yml")
    assert windows["permissions"] == {"contents": "read"}
    checks = windows["jobs"]["checks"]
    commands = [step["run"] for step in checks["steps"] if "run" in step]
    assert commands[:2] == ["uv sync --locked", "uv sync --locked --check"]
    assert "PySide6.QtWidgets" in commands[2] and "velopack" in commands[2]
    assert any(
        "tools.windows_checks parallel --deselect" in command
        for command in commands[3:]
    )


def test_windows_shards_functional_tests_and_isolates_timing() -> None:
    name = "windows.yml"
    windows = workflow(name)
    assert "push" not in windows[True]  # on demand, on tags and for CI changes only
    assert "tools/windows_checks.py" in windows[True]["pull_request"]["paths"]
    for config in windows["jobs"].values():
        (checkout,) = [s for s in config["steps"] if uses(s, "actions/checkout@")]
        assert checkout["with"]["persist-credentials"] is False

    steps = windows["jobs"]["checks"]["steps"]
    parallel, serial, evening = [
        s
        for s in steps
        if "tools.windows_checks" in s.get("run", "") or " pytest" in s.get("run", "")
    ]
    lock = "uv run --no-sync python -m tools.ci_lock"
    runner = "uv run --no-sync python -m tools.windows_checks"
    assert "if" not in parallel
    assert (
        parallel["run"]
        == f"{lock} shared --below-normal -- {runner} parallel --deselect {HOUR_MEMORY}"
    )
    assert serial["run"] == f"{lock} alone -- {runner} serial --deselect {HOUR_MEMORY}"
    assert (
        serial["if"]
        == evening["if"]
        == "${{ !cancelled() && steps.qm.outcome == 'success' }}"
    )
    assert (
        evening["run"]
        == f"{lock} shared -- uv run --no-sync pytest {HOUR_MEMORY} -p no:cacheprovider"
    )
    assert not any(s.get("continue-on-error") for s in (parallel, serial, evening))


def test_the_macos_job_runs_only_by_hand_on_githubs_mac_and_keeps_a_day() -> None:
    macos = workflow("macos.yml")
    assert set(macos[True]) == {"workflow_dispatch"}
    (job,) = macos["jobs"].values()
    assert job["runs-on"] == "macos-26"
    assert 0 < job["timeout-minutes"] <= 90
    uploads = [s for s in job["steps"] if uses(s, "actions/upload-artifact@")]
    assert uploads and all(s["with"]["retention-days"] == 1 for s in uploads)
    app = [s for s in uploads if "Polyglotic-macos-arm64.zip" in s["with"]["path"]]
    assert app and all("inputs.keep_app" in s["if"] for s in app)
    measured = [s for s in job["steps"] if "macos_measure" in s.get("run", "")]
    assert measured and all(s["continue-on-error"] is True for s in measured)


def test_only_macos_pytest_needs_the_verified_writers() -> None:
    steps = workflow("macos.yml")["jobs"]["macos"]["steps"]
    provision = next(
        s for s in steps if "settings_corpus provision" in s.get("run", "")
    )
    tests = next(s for s in steps if "macos_test_keychain" in s.get("run", ""))
    types = next(s for s in steps if "mypy_platforms" in s.get("run", ""))
    assert steps.index(provision) < steps.index(tests)
    assert not provision.get("continue-on-error")
    assert "--remote" not in provision["run"]
    assert provision["if"] == types["if"] == "${{ !cancelled() && inputs.tests }}"
    gate = f"steps.{provision['id']}.outcome == 'success'"
    assert tests["if"] == "${{ !cancelled() && inputs.tests && " + gate + " }}"
    assert '-m "not timing"' in tests["run"]
    tls = next(s for s in steps if "--check-tls" in s.get("run", ""))
    assert tls["if"] == "${{ success() && (inputs.pack || inputs.release) }}"


def test_the_macos_job_builds_with_a_pinned_python_of_uvs_own() -> None:
    """0.1.7's Mac app was packed with
    whatever python.org Python the runner image had, and that Python's own
    root list hid a bug every learner met. The job pins an exact version of
    uv's own Python, refuses the image's, and checks the pin holds before
    anything is installed or packed."""
    (job,) = workflow("macos.yml")["jobs"].values()
    assert re.fullmatch(r"3\.12\.\d+", job["env"]["UV_PYTHON"])
    assert job["env"]["UV_PYTHON_PREFERENCE"] == "only-managed"
    runs = [s.get("run", "") for s in job["steps"]]
    checked = next(i for i, r in enumerate(runs) if "tools.package.macos_python" in r)
    pack = next(i for i, r in enumerate(runs) if "tools.package.build" in r)
    assert checked < pack
    assert "if" not in job["steps"][checked]  # every run, whatever its parts


def test_the_macos_job_checks_capture_after_measure_and_keeps_what_it_found() -> None:
    (job,) = workflow("macos.yml")["jobs"].values()
    names = [s.get("run", "") for s in job["steps"]]
    measure = next(i for i, r in enumerate(names) if "tools.macos_measure" in r)
    pack = next(i for i, r in enumerate(names) if "tools.package.build" in r)
    capture = next(i for i, r in enumerate(names) if "tools.macos_capture_checks" in r)
    assert measure < capture and pack < capture
    step = job["steps"][capture]
    assert "inputs.capture" in step["if"] and "continue-on-error" not in step
    assert "--app dist/Polyglotic.app" in step["run"]
    assert "${{" not in step["run"]  # inputs reach the shell through env
    (kept,) = [
        s
        for s in job["steps"]
        if uses(s, "actions/upload-artifact@") and "measure.json" in s["with"]["path"]
    ]
    assert "${{ env.OUT }}/capture/" in kept["with"]["path"]


def test_the_macos_job_signs_with_the_release_certificate_in_a_keychain_it_deletes() -> (
    None
):
    """Only a trusted dispatch can sign. Secrets go into the temporary
    keychain through step env, and cleanup must run even on failure."""
    (job,) = workflow("macos.yml")["jobs"].values()
    steps = job["steps"]
    runs = [s.get("run", "") for s in steps]
    signing = next(i for i, r in enumerate(runs) if "security import" in r)
    pack = next(i for i, r in enumerate(runs) if "tools.package.build" in r)
    deleted = next(i for i, r in enumerate(runs) if "security delete-keychain" in r)
    assert signing < pack < deleted
    step = steps[signing]
    assert "${{" not in step["run"]
    assert "github.repository == 'polyglotic/polyglotic-macos'" in job["if"]
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert "inputs.release || inputs.keep_app" in step["if"]
    assert step["env"] == {
        "P12": "${{ secrets.MACOS_DEVELOPER_P12_BASE64 }}",
        "P12_PASSWORD": "${{ secrets.MACOS_DEVELOPER_P12_PASSWORD }}",
        "IDENTITY": "${{ secrets.MACOS_DEVELOPER_IDENTITY }}",
        "TEAM": "${{ secrets.MACOS_TEAM_ID }}",
        "P8": "${{ secrets.MACOS_NOTARY_P8_BASE64 }}",
        "KEY_ID": "${{ secrets.MACOS_NOTARY_KEY_ID }}",
        "ISSUER": "${{ secrets.MACOS_NOTARY_ISSUER_ID }}",
    }
    assert "notarytool store-credentials" in step["run"]
    assert 'rm -f "$temp/signing.p12" "$temp/notary.p8"' in step["run"]
    assert "POLYGLOTIC_DEVELOPER_ID=1" in step["run"]
    assert "POLYGLOTIC_CODESIGN_IDENTITY=" in step["run"]
    assert "a release needs the signing certificate" in step["run"]
    assert "set-key-partition-list" in step["run"] and "rm -f" in step["run"]
    assert (
        'echo "$P12' not in step["run"]
        and 'cat "$RUNNER_TEMP/signing.p12' not in step["run"]
    )
    assert steps[deleted]["if"] == "${{ always() }}"
    (kept,) = [
        s
        for s in steps
        if uses(s, "actions/upload-artifact@") and "release" in s["name"]
    ]
    assert kept["with"]["path"] == "build/package/release/"
    assert "inputs.release" in kept["if"] and "success()" in kept["if"]
    assert "continue-on-error" not in kept
    inputs = workflow("macos.yml")[True]["workflow_dispatch"]["inputs"]
    assert inputs["release"]["default"] is False and inputs["version"]["default"] == ""


def test_the_macos_jobs_learner_part_runs_as_a_learners_mac() -> None:
    """Decision 0243: off by default (the mirror's
    `--parts learner` turns it on). The settings sweep runs from source
    before pack's sync takes the stand-in server's tools away; the packed
    app's learner checks and the update from the published release after
    pack and the rehearsal; what was hidden is put back whatever happened;
    and every result is kept with the run. A fail fails the job: no
    continue-on-error."""
    macos = workflow("macos.yml")
    inputs = macos[True]["workflow_dispatch"]["inputs"]
    assert inputs["learner"]["default"] is False
    (job,) = macos["jobs"].values()
    steps = job["steps"]
    runs = [s.get("run", "") for s in steps]

    def at(text: str) -> int:
        return next(i for i, r in enumerate(runs) if text in r)

    sweep, pack = at("tools.macos_sweep_evidence"), at("tools.package.build")
    checks = at('macos_learner_checks "$OUT/learner" --app dist/Polyglotic.app')
    shown = at('macos_learner_checks "$OUT/learner" --show')
    published = at("tools/package/macos_update_from_release.sh")
    rehearsal = at("tools/package/macos_update_rehearsal.sh")
    assert at("tools.dictionaries.build") < sweep < pack < rehearsal < checks < shown
    assert checks < published
    assert steps[checks]["if"] == (
        "${{ success() && inputs.learner && !inputs.keep_app && (inputs.pack || inputs.release) }}"
    )
    for i in (sweep, checks, published):
        assert "inputs.learner" in steps[i]["if"]
        assert "continue-on-error" not in steps[i]
    assert steps[shown]["if"] == "${{ always() }}"
    assert "${{" not in runs[published]  # the version reaches it through env
    # Exclude Homebrew and developer tools too.
    tls = at("--check-tls")
    assert "--hide" in runs[tls] and "trap" in runs[tls] and "--show" in runs[tls]
    (kept,) = [
        s
        for s in steps
        if uses(s, "actions/upload-artifact@") and "measure.json" in s["with"]["path"]
    ]
    for part in (
        "learner/",
        "from-release/",
        "sweep/*.png",
        "sweep/*.json",
        "sweep/native-crash.ips",
        "sweep/native-crash.crash",
        "sweep/crash.log",
    ):
        assert "${{ env.OUT }}/" + part in kept["with"]["path"]


def test_a_failing_check_leaves_the_later_checks_running() -> None:
    """One run shows every failure: a step
    that failed used to skip every step after it, so the Windows job's
    evening memory, and Linux's tests after lint, surfaced a run later. Each
    later check runs unless the run was cancelled, once what it needs is in."""
    jobs = workflow("ci.yml")["jobs"]
    for job, name, needs in (
        ("static", "Lint, format, types and import contracts", "install"),
        ("linux", "Functional tests", "qm"),
        ("linux", "Sync tracer integration tests", "qm"),
        ("linux", "Timing tests", "qm"),
    ):
        step = next(s for s in jobs[job]["steps"] if s.get("name") == name)
        assert "!cancelled()" in step["if"], name
        assert f"steps.{needs}.outcome == 'success'" in step["if"], name
        assert not step.get("continue-on-error")
    windows = {
        s.get("name", ""): s for s in workflow("windows.yml")["jobs"]["checks"]["steps"]
    }
    memory = windows["An evening's memory (pytest, its own process)"]
    assert memory["if"] == "${{ !cancelled() && steps.qm.outcome == 'success' }}"
    assert windows["The interface's translations (.qm)"]["id"] == "qm"


LINUX_HOSTED_WORKFLOWS = ("linux-release.yml", "linux.yml")


def test_macos_desktop_dispatch_offers_a_command_for_each_scenario() -> None:
    mac = workflow("macos-deep-qa.yml")
    assert mac["name"] == "macOS desktop integration"
    assert set(mac[True]) == {"workflow_dispatch"}
    inputs = mac[True]["workflow_dispatch"]["inputs"]
    (desktop,) = mac["jobs"].values()
    assert desktop["runs-on"] == "${{ inputs.runner }}"
    assert "${{ inputs.scenario }}" in mac["run-name"]
    assert "${{ inputs.scenario }}" in desktop["name"]
    assert desktop["env"]["SCENARIO"] == "${{ inputs.scenario }}"
    script = next(s["run"] for s in desktop["steps"] if "case " in s.get("run", ""))
    assert 'case "$SCENARIO" in' in script
    choices = inputs["scenario"]
    assert choices["type"] == "choice" and choices["default"] == "windows"
    assert set(choices["options"]) == set(
        re.findall(r"^\s*([a-z-]+)\) \S+", script, re.MULTILINE)
    )
    assert all(option in choices["description"] for option in choices["options"])


def test_linux_desktop_dispatch_keeps_each_scenario_independent() -> None:
    linux = workflow("linux.yml")
    assert linux["name"] == "Linux desktop integration"
    assert "${{ inputs.scenario }}" in linux["run-name"]
    choice = linux[True]["workflow_dispatch"]["inputs"]["scenario"]
    assert choice["type"] == "choice" and choice["default"] == "desktop"
    scenarios = {
        "desktop": {"desktop", "desktops"},
        "fonts": {"fonts"},
        "manners": {"manners"},
        "typing": {"typing", "packed"},
    }
    scenarios["all"] = set().union(*scenarios.values())
    assert set(choice["options"]) == scenarios.keys()
    for scenario, expected in scenarios.items():
        assert scenario in choice["description"]
        assert {
            job
            for job in linux["jobs"]
            if runs("linux.yml", job, "workflow_dispatch", scenario=scenario)
        } == expected
    for job in linux["jobs"].values():
        assert job["runs-on"] == "ubuntu-24.04"
        assert "needs" not in job
    assert "inputs.scenario" in linux["concurrency"]["group"]


@pytest.mark.parametrize("name", LINUX_HOSTED_WORKFLOWS)
def test_the_linux_hosted_workflows_trigger_only_by_workflow_dispatch(
    name: str,
) -> None:
    on = workflow(name)[True]
    assert set(on) == {"workflow_dispatch"}, (name, sorted(on))


@pytest.mark.parametrize("name", LINUX_HOSTED_WORKFLOWS)
def test_the_linux_hosted_workflows_have_no_public_repo_guard(name: str) -> None:
    guarded = [
        job_id
        for job_id, job in workflow(name)["jobs"].items()
        if "repository.private" in str(job.get("if", ""))
    ]
    assert guarded == [], (name, guarded)


def test_linux_release_workflow_takes_version_input_and_drops_snapshot_branch_assumptions() -> (
    None
):
    found = workflow("linux-release.yml")
    inputs = found[True]["workflow_dispatch"]["inputs"]
    assert "version" in inputs
    assert "channel" in inputs
    raw = (WORKFLOWS / "linux-release.yml").read_text(encoding="utf-8")
    assert "GITHUB_REF_NAME#linux-release-" not in raw
    assert "linux-release-*" not in raw
    assert "polyglotic-linux-spike" not in raw


def test_linux_report_can_run_after_failures_with_only_read_access() -> None:
    linux = workflow("ci.yml")["jobs"]["linux"]
    assert linux["permissions"] == {"contents": "read", "actions": "read"}
    steps = linux["steps"]
    report, upload = steps[-3:-1]
    assert report["run"] == "python3 -m tools.ci_report"
    assert report["env"]["CI_METRICS_PATH"] == (
        "${{ runner.temp }}/ci-metrics-${{ github.run_id }}-${{ github.run_attempt }}.jsonl"
    )
    assert report["env"]["CI_JOB_STATUS"] == "${{ job.status }}"
    assert report["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
    assert [
        step.get("id") or step.get("name")
        for step in steps
        if "GITHUB_TOKEN" in step.get("env", {})
    ] == ["Generate Linux CI report"]
    for step in steps:
        if step.get("name") in ("Functional tests", "Timing tests"):
            assert step["env"]["CI_METRICS_PATH"] == report["env"]["CI_METRICS_PATH"]
    for step in (report, upload):
        assert step["if"] == "${{ !cancelled() }}"
        assert step["continue-on-error"] is True
    assert uses(upload, "actions/upload-artifact@")
    assert upload["with"]["path"].splitlines() == [
        "${{ runner.temp }}/ci-report.html",
        "${{ runner.temp }}/ci-report.json",
    ]
    assert "${{ github.run_id }}-${{ github.run_attempt }}" in upload["with"]["name"]


def test_packaging_and_linux_workflows_fetch_pinned_dictionary_releases() -> None:
    action = yaml.safe_load(
        (WORKFLOWS.parent / "actions" / "build-and-pack" / "action.yml").read_text(
            encoding="utf-8"
        )
    )
    job_steps = [
        ("build-and-pack/action.yml", action["runs"]["steps"]),
        ("linux.yml/desktop", workflow("linux.yml")["jobs"]["desktop"]["steps"]),
        ("linux.yml/desktops", workflow("linux.yml")["jobs"]["desktops"]["steps"]),
        ("linux.yml/packed", workflow("linux.yml")["jobs"]["packed"]["steps"]),
        (
            "linux-release.yml/build",
            workflow("linux-release.yml")["jobs"]["build"]["steps"],
        ),
    ]
    for label, steps in job_steps:
        assert not any(
            "build/dictionary-sources" in str(s.get("with", {}))
            or "tools.dictionaries.build" in s.get("run", "")
            for s in steps
        ), label
        (fetch,) = [
            s for s in steps if "tools.dictionaries.release fetch" in s.get("run", "")
        ]
        assert fetch["env"] == {"GITHUB_TOKEN": "${{ github.token }}"}, label
        if label in ("build-and-pack/action.yml", "linux-release.yml/build"):
            smoke_marker = "tools.dictionaries.smoke"
            if label == "build-and-pack/action.yml":
                smoke_index = next(
                    i for i, s in enumerate(steps) if smoke_marker in s.get("run", "")
                )
                assert steps.index(fetch) < smoke_index
                smoke_run = steps[smoke_index]["run"]
            else:
                smoke_run = fetch["run"]
                assert smoke_run.index("tools.dictionaries.release fetch") < (
                    smoke_run.index(smoke_marker)
                )
            assert "--manifest tools/dictionaries/published.json" in smoke_run
    package_steps = workflow("package.yml")["jobs"]["package"]["steps"]
    assert not any(
        "build/dictionary-sources" in str(s.get("with", {})) for s in package_steps
    )
