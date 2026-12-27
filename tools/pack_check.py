"""Find a completed pack build on this PR for the checked-out merge tree."""

import hashlib
import json
import os
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

import yaml

WORKFLOW = ".github/workflows/dictionary-packs.yml"
# Preserved here after removing pull_request from dictionary-packs.yml so
# test_packs_paths.py continues verifying the pack build's loaded inputs.
PACK_PATHS = (
    ".github/workflows/dictionary-packs.yml",
    "uv.lock",
    "tools/__init__.py",
    "tools/dictionaries/__init__.py",
    "tools/dictionaries/cantonese.py",
    "tools/dictionaries/cedict.py",
    "tools/dictionaries/coverage.py",
    "tools/dictionaries/entry_ids.py",
    "tools/dictionaries/frequency.py",
    "tools/dictionaries/jmdict.py",
    "tools/dictionaries/kaikki.py",
    "tools/dictionaries/korean.py",
    "tools/dictionaries/packs.py",
    "tools/dictionaries/rank_check.py",
    "tools/dictionaries/reviewed_classes.py",
    "tools/dictionaries/sense_classes.py",
    "tools/dictionaries/russian.py",
    "tools/dictionaries/sources.py",
    "tools/dictionaries/spanish.py",
    "tools/dictionaries/tatoeba.py",
    "tools/dictionaries/thai.py",
    "tools/dictionaries/treebanks.py",
    "tools/dictionaries/vietnamese.py",
    "tools/dictionaries/wordfreq_ranks.py",
    "tools/dictionaries/probe/*.txt",
    "tools/dictionaries/registry/canto.tsv",
    "tools/dictionaries/registry/jmdict.tsv",
    "tools/dictionaries/registry/wiktar.tsv",
    "tools/dictionaries/registry/wiktcs.tsv",
    "tools/dictionaries/registry/wiktde.tsv",
    "tools/dictionaries/registry/wiktel.tsv",
    "tools/dictionaries/registry/wiktes.tsv",
    "tools/dictionaries/registry/wiktfa.tsv",
    "tools/dictionaries/registry/wiktfr.tsv",
    "tools/dictionaries/registry/wikthi.tsv",
    "tools/dictionaries/registry/wiktid.tsv",
    "tools/dictionaries/registry/wiktms.tsv",
    "tools/dictionaries/registry/wiktit.tsv",
    "tools/dictionaries/registry/wiktko.tsv",
    "tools/dictionaries/registry/wiktmk.tsv",
    "tools/dictionaries/registry/wiktnl.tsv",
    "tools/dictionaries/registry/wiktpl.tsv",
    "tools/dictionaries/registry/wiktpt.tsv",
    "tools/dictionaries/registry/wiktro.tsv",
    "tools/dictionaries/registry/wiktru.tsv",
    "tools/dictionaries/registry/wiktsv.tsv",
    "tools/dictionaries/registry/wiktth.tsv",
    "tools/dictionaries/registry/wikttl.tsv",
    "tools/dictionaries/registry/wikttr.tsv",
    "tools/dictionaries/registry/wiktuk.tsv",
    "tools/dictionaries/registry/wiktvi.tsv",
    "src/polyglotic_desktop/__init__.py",
    "src/polyglotic_desktop/adapters/__init__.py",
    "src/polyglotic_desktop/adapters/*_split.py",
    "src/polyglotic_desktop/adapters/read_connections.py",
    "src/polyglotic_desktop/adapters/sqlite_dictionary.py",
    "src/polyglotic_desktop/adapters/sqlite_dictionary_queries.py",
    "src/polyglotic_desktop/adapters/traditional_table.py",
    "src/polyglotic_desktop/core/__init__.py",
    "src/polyglotic_desktop/core/lexicon/__init__.py",
    "src/polyglotic_desktop/core/lexicon/arabic.py",
    "src/polyglotic_desktop/core/lexicon/basic.py",
    "src/polyglotic_desktop/core/lexicon/chinese.py",
    "src/polyglotic_desktop/core/lexicon/compounds.py",
    "src/polyglotic_desktop/core/lexicon/english.py",
    "src/polyglotic_desktop/core/lexicon/dictionary.py",
    "src/polyglotic_desktop/core/lexicon/han.py",
    "src/polyglotic_desktop/core/lexicon/japanese_grammar.py",
    "src/polyglotic_desktop/core/lexicon/korean_forms.py",
    "src/polyglotic_desktop/core/lexicon/entries.py",
    "src/polyglotic_desktop/core/lexicon/pinyin.py",
    "src/polyglotic_desktop/core/lexicon/readings.py",
    "src/polyglotic_desktop/core/lexicon/thai.py",
    "src/polyglotic_desktop/core/lexicon/traditional.py",
    "src/polyglotic_desktop/core/lexicon/turkish.py",
    "src/polyglotic_desktop/core/lexicon/vietnamese.py",
    "src/polyglotic_desktop/core/shared/__init__.py",
    "src/polyglotic_desktop/core/shared/language_rules.py",
    "src/polyglotic_desktop/ports/__init__.py",
    "src/polyglotic_desktop/ports/dictionary.py",
    "src/polyglotic_desktop/ports/word_classes.py",
    "src/polyglotic_desktop/ports/word_split.py",
    "tests/lexicon/sample.py",
    "tests/lexicon/test_basic.py",
    "tests/lexicon/test_compounds.py",
    "tests/tools/test_coverage.py",
    "tests/tools/test_packs.py",
    "tests/tools/test_spanish_forms.py",
    "tests/tools/wordfreq_data.py",
)
# These also affect execution or the evidence itself, but changing shared
# pytest or project settings alone shouldn't start a half-hour pack build.
SETUP = (
    "tools/pack_check.py",
    ".python-version",
    "pyproject.toml",
    "tests/conftest.py",
    "tests/tools/conftest.py",
    "tests/known_flaky.toml",
    "tests/known_flaky_plugin.py",
    "tests/shared_runner.py",
)


def patterns(repo: Path) -> list[str]:
    workflow = yaml.safe_load((repo / WORKFLOW).read_text(encoding="utf-8"))
    # YAML 1.1 reads the key 'on' as true.
    triggers = workflow.get("on", workflow.get(True))
    if isinstance(triggers, dict) and "pull_request" in triggers:
        return list(triggers["pull_request"]["paths"])
    return list(PACK_PATHS)


def fingerprint(repo: Path) -> str:
    # Hash paths as well as bytes so swapping or renaming probe files counts.
    # Some registries don't exist until their first entry is assigned.
    digest = hashlib.sha256()
    for pattern in [*patterns(repo), *SETUP]:
        for path in sorted(repo.glob(pattern)):
            digest.update(path.relative_to(repo).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _actions(repo: str, endpoint: str) -> dict[str, Any]:
    request = Request(
        f"https://api.github.com/repos/{repo}/actions/{endpoint}",
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}"},
    )
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def _previous(repo: str, pr: int, name: str) -> int | None:
    # Ask only for matching metadata. No old build files enter the checkout.
    result = _actions(repo, f"artifacts?name={name}&per_page=1")
    match result["artifacts"]:
        case [
            {"name": str(label), "expired": False, "workflow_run": {"id": int(run_id)}}
        ] if label == name and run_id > 0:
            run = _actions(repo, f"runs/{run_id}")
        case _:
            return None
    # Only first attempts publish evidence. A later rerun invalidates it,
    # including when the initial attempt was cancelled after uploading.
    # GitHub can drop PR associations on old heads. The artifact name always
    # contains the original PR number. Reject any conflicting association.
    associations = run["pull_requests"]
    if (
        run["id"] == run_id
        and run["run_attempt"] == 1
        and run["status"] == "completed"
        and run["conclusion"] == "success"
        and run["path"] == WORKFLOW
        and run["event"] == "pull_request"
        and run["head_repository"]["full_name"] == repo
        and run["head_branch"] == os.environ["GITHUB_HEAD_REF"]
        and isinstance(associations, list)
        and [p["number"] for p in associations] in ([], [pr])
    ):
        return run_id
    return None


def main() -> None:
    repo = os.environ["GITHUB_REPOSITORY"]
    pr = int(os.environ["PR_NUMBER"])
    digest = fingerprint(Path.cwd())
    name = f"pack-check-pr-{pr}-{digest}"
    try:
        source = _previous(repo, pr, name)
    except (HTTPException, KeyError, OSError, TypeError, ValueError):
        print("Pack evidence unavailable. Running a fresh build.")
        source = None

    if source:
        url = f"https://github.com/{repo}/actions/runs/{source}/attempts/1"
        summary = f"Reusing [successful build and coverage probe]({url}) for PR #{pr}."
        output = f"source={source}"
    else:
        summary = f"Building packs and probing coverage for PR #{pr}."
        output = f"name={name}"
        # Only the upload after a successful probe makes this record visible.
        record = Path(os.environ["RUNNER_TEMP"]) / "pack-check.txt"
        record.write_text(f"{name}\n{os.environ['GITHUB_SHA']}\n", encoding="utf-8")
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        print(f"{summary}\n\nPack inputs SHA-256 `{digest}`", file=stream)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        print(output, file=stream)


if __name__ == "__main__":
    main()
