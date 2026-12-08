import json
from pathlib import Path

import pytest

from tools import size_ratchet


def tree(tmp_path: Path, monkeypatch, lines: int = 900) -> tuple[Path, Path]:
    source = tmp_path / "src"
    source.mkdir()
    (source / "large.py").write_text("line\n" * lines, encoding="utf-8")
    baseline = tmp_path / "baseline.json"
    baseline.write_text('{"src/large.py": 900}\n', encoding="utf-8")
    monkeypatch.setattr(size_ratchet, "SOURCE_ROOT", source)
    monkeypatch.setattr(size_ratchet, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(size_ratchet, "BASELINE", baseline)
    monkeypatch.setattr(size_ratchet, "RAISES", tmp_path / "raises.json")
    totals = tmp_path / "totals.json"
    totals.write_text(
        json.dumps({"physical_lines": lines, "files": 1}), encoding="utf-8"
    )
    monkeypatch.setattr(size_ratchet, "TOTALS", totals)
    return source / "large.py", baseline


def test_growth_past_total_slack_fails_with_way_out(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    file, _ = tree(tmp_path, monkeypatch, 951)
    assert size_ratchet.main([]) == 1
    assert (
        "baseline 900, size now 951; move code out (see polyglotic-hq 763's SPLIT-PLAN), or record a raise"
        in capsys.readouterr().out
    )
    assert file.exists()


def test_update_only_lowers_ceiling(tmp_path: Path, monkeypatch) -> None:
    file, baseline = tree(tmp_path, monkeypatch, 850)
    assert size_ratchet.main(["--update"]) == 0
    assert json.loads(baseline.read_text())["src/large.py"] == 850
    (tmp_path / "totals.json").write_text(
        json.dumps({"physical_lines": 900, "files": 1}), encoding="utf-8"
    )
    file.write_text("line\n" * 880, encoding="utf-8")
    assert size_ratchet.main(["--update"]) == 0
    assert json.loads(baseline.read_text())["src/large.py"] == 850


def test_raise_with_reason_records_visible_entry_and_passes(
    tmp_path: Path, monkeypatch
) -> None:
    _, baseline = tree(tmp_path, monkeypatch, 951)
    assert (
        size_ratchet.main(
            ["--raise", "src/large.py", "--reason", "temporary migration seam"]
        )
        == 0
    )
    assert json.loads(baseline.read_text())["src/large.py"] == 951
    assert json.loads((tmp_path / "raises.json").read_text())[0].keys() == {
        "date",
        "file",
        "new_ceiling",
        "reason",
    }


def test_raise_without_reason_is_refused(tmp_path: Path, monkeypatch) -> None:
    tree(tmp_path, monkeypatch, 951)
    with pytest.raises(SystemExit):
        size_ratchet.main(["--raise", "src/large.py"])


@pytest.mark.parametrize(
    ("extra_contents", "dimension"),
    [("line\n", "files"), ("line\n" * 2, "physical_lines")],
)
def test_total_budget_fails_when_a_new_small_file_tips_it(
    tmp_path: Path, monkeypatch, capsys, extra_contents: str, dimension: str
) -> None:
    file, _ = tree(tmp_path, monkeypatch, 10)
    totals = tmp_path / "totals.json"
    ceilings = {"physical_lines": 11, "files": 2}
    ceilings[dimension] -= 1
    totals.write_text(json.dumps(ceilings), encoding="utf-8")
    file.with_name("small.py").write_text(extra_contents, encoding="utf-8")

    assert size_ratchet.main([]) == 1
    output = capsys.readouterr().out
    assert f"total {dimension}: ceiling" in output
    assert "src/small.py" not in "\n".join(
        size_ratchet.warnings(size_ratchet.source_sizes(), size_ratchet.read_baseline())
    )


def test_total_budget_lowers_and_records_explicit_raises(
    tmp_path: Path, monkeypatch
) -> None:
    file, baseline = tree(tmp_path, monkeypatch, 10)
    second = file.with_name("second.py")
    second.write_text("small\n" * 3, encoding="utf-8")
    totals = tmp_path / "totals.json"
    totals.write_text(json.dumps({"physical_lines": 13, "files": 2}), encoding="utf-8")
    second.unlink()
    assert size_ratchet.main(["--update"]) == 0
    assert json.loads(totals.read_text()) == {"physical_lines": 10, "files": 1}

    added = file.with_name("added.py")
    added.write_text("", encoding="utf-8")
    before_baseline = baseline.read_bytes()
    before_totals = totals.read_bytes()
    assert size_ratchet.main(["--update"]) == 1
    assert baseline.read_bytes() == before_baseline
    assert totals.read_bytes() == before_totals

    assert (
        size_ratchet.main(
            ["--raise-total", "files", "--reason", "split one source module"]
        )
        == 0
    )
    assert json.loads(totals.read_text())["files"] == 2
    record = json.loads((tmp_path / "raises.json").read_text())[-1]
    assert record == {
        "date": record["date"],
        "dimension": "files",
        "prior_ceiling": 1,
        "new_ceiling": 2,
        "reason": "split one source module",
    }
