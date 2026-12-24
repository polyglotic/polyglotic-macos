"""The display's net, tested: the replay is the same twice and sees a 1 px nudge and a
one-frame fall; the rulebook's check passes as committed and fails on each of its
planted faults."""

import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from functools import cache
from io import BytesIO, TextIOWrapper
from pathlib import Path

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication
from tools.scene_replay import (
    deciding,
    drive,
    frames,
    inks,
    pictures,
    plants,
    rulebook,
    streams,
)
from tools.scene_replay.clock import START, Hands

RUNS = [
    ("lines/a", "panel"),
    ("lines/a", "joined"),
    ("lines/d", "panel+narrow"),
    ("rebuild/two_speakers", "transcript"),
    ("rules/revised-shorter", "panel+narrow+paired"),
]


def summary(stream: str, setup: str, plant: str | None = None) -> frames.Summary:
    with plants.planted(plant):
        played = drive.play(streams.load(stream), drive.Setup.named(setup))
        return frames.summarise(f"{stream}@{setup}", played)


@pytest.mark.parametrize(("stream", "setup"), RUNS)
def test_a_replay_is_the_same_twice(
    qapp: QApplication, stream: str, setup: str
) -> None:
    first, second = summary(stream, setup), summary(stream, setup)
    assert first.changed, "nothing was drawn"
    assert frames.first_difference(first, second) is None


@pytest.mark.parametrize("plant", ["nudge", "fall"])
def test_the_diff_sees_a_planted_fault(qapp: QApplication, plant: str) -> None:
    clean = summary("rules/revised-shorter", "panel+narrow")
    broken = summary("rules/revised-shorter", "panel+narrow", plant)
    assert frames.first_difference(clean, broken) is not None


def test_a_nudge_of_one_px_is_64_units(qapp: QApplication) -> None:
    stream, setup = streams.load("lines/a"), drive.Setup.named("panel")
    clean = list(drive.play(stream, setup))[-1]
    with plants.planted("nudge"):
        nudged = list(drive.play(stream, setup))[-1]
    moved = {b.top - a.top for a, b in zip(clean.rows, nudged.rows, strict=True)}
    assert moved == {frames.q(plants.NUDGE_PX)}
    assert any("top" in line for line in frames.explain(clean, nudged))


def test_characters_are_read_in_the_same_order_every_launch(qapp: QApplication) -> None:
    """Qt can return mixed-font glyph runs in a different order on each launch."""
    stream = streams.load("rebuild/japanese_readings")
    played = list(drive.play(stream, drive.Setup.named("panel+narrow+paired")))
    rows = [row for frame in played for row in frame.rows]
    assert any(len({char.glyph for char in row.chars}) > 1 for row in rows)
    for row in rows:
        assert list(row.chars) == sorted(
            row.chars, key=lambda c: (c.index, c.left, c.top, str(c.glyph))
        )


def test_frames_keep_no_text_and_round_trip(qapp: QApplication) -> None:
    played = list(drive.play(streams.load("lines/a"), drive.Setup.named("panel")))
    busiest = max(played, key=lambda frame: len(frame.rows))
    kept = frames.to_json(busiest)
    assert frames.from_json(kept) == busiest
    assert kept.isascii() and "boat" not in kept


LinkedInk = Callable[[], tuple[frames.Frame, ...]]


def _linked_words(*, ink: bool) -> tuple[frames.Frame, ...]:
    stream, setup = streams.load("rules/linked-words"), drive.Setup.named("panel+links")
    return tuple(drive.play(stream, setup, ink=ink))


@pytest.fixture(scope="module")
def linked_ink(qapp: QApplication) -> LinkedInk:
    """Capture after per-test Qt setup and keep only the immutable frames."""

    @cache
    def capture() -> tuple[frames.Frame, ...]:
        return _linked_words(ink=True)

    return capture


def test_reading_ink_changes_nothing_else_the_replay_sees(
    linked_ink: LinkedInk,
) -> None:
    """Photographing each repainted frame paints it once more; the rows and characters
    read are the same as without it, frame by frame."""
    plain = _linked_words(ink=False)
    inked = linked_ink()
    assert any(row.colours for frame in inked for row in frame.rows)
    bare = [
        replace(
            f, rows=tuple(replace(r, paper=-1, colours=(), bars=()) for r in f.rows)
        )
        for f in inked
    ]
    assert [frames.body(f) for f in bare] == [frames.body(f) for f in plain]


def test_ink_is_kept_and_round_trips(linked_ink: LinkedInk) -> None:
    busiest = max(linked_ink(), key=lambda frame: sum(len(r.bars) for r in frame.rows))
    assert any(row.bars for row in busiest.rows), "no word link's underline was read"
    kept = frames.to_json(busiest)
    assert frames.from_json(kept) == busiest
    assert "chat" not in kept


def test_bar_reader_masks_hinted_glyph_edges_and_reads_a_close_underline() -> None:
    q = frames.q
    original = frames.Row(
        surface="list",
        key=1,
        kind="original",
        clause=0,
        visual=0,
        nth=0,
        lines=1,
        top=q(4),
        left=q(5),
        width=q(24),
        height=q(8),
        opacity=frames.UNIT,
        scale=frames.UNIT,
        ink=(q(20), q(5), q(24), q(12)),
        chars=(frames.Char(0, 1, q(20), q(5)),),
    )
    translation = replace(
        original,
        kind="translation",
        top=q(18),
        ink=(q(6), q(20), q(11), q(28)),
        chars=(frames.Char(0, 1, q(6), q(20)),),
    )
    frame = frames.Frame(0, (), (original, translation))
    shapes = (
        inks.Shape(((20, 5, 24, 12),), ((5, 29, 12),), 21),
        inks.Shape(((6, 20, 11, 28),), (), 21),
    )
    image = QImage(32, 32, QImage.Format.Format_ARGB32)
    image.fill(QColor("#11151d"))
    colour = QColor("#a3abb9")
    painter = QPainter(image)
    painter.fillRect(5, 19, 5, 1, colour)  # above and left of the glyph box
    painter.fillRect(20, 12, 3, 1, colour)  # directly below the original glyph
    painter.end()

    # The photographed text can have alpha, but ink colours are RGB.
    image.setPixelColor(21, 7, QColor(255, 0, 1, 128))
    row = inks.read(image, frame, shapes).rows[0]
    assert row.colours == (0xFF0001,)
    assert row.bars == ((q(20), q(23), 0xA3ABB9),)


def test_read_ignores_same_ink_descender_fringe_below_a_glyph() -> None:
    from tools.scene_replay.frames import q

    paper = QColor("#0a0c10")
    original = frames.Row(
        "list",
        2,
        "translation",
        0,
        0,
        0,
        1,
        q(0),
        q(0),
        q(40),
        q(20),
        q(1.0),
        q(1.0),
        (q(4), q(4), q(12), q(12)),
        (frames.Char(0, 1, q(4), q(4)),),
    )
    frame = frames.Frame(0, (), (original,))
    shapes = (inks.Shape(((4, 4, 12, 12),), ((0, 32, 12),), 16),)
    image = QImage(32, 32, QImage.Format.Format_ARGB32)
    image.fill(paper)
    painter = QPainter(image)
    painter.fillRect(4, 4, 8, 8, QColor("#ffd76e"))
    # Simulated antialiased descender curl 1 px below the glyph box in the same hue.
    painter.fillRect(6, 12, 4, 1, QColor(0x66, 0x58, 0x33))
    painter.end()

    row = inks.read(image, frame, shapes).rows[0]
    assert row.colours == (0xFFD76E,)
    assert row.bars == ()


def test_every_stream_plays_and_the_two_formats_meet() -> None:
    names = streams.names()
    assert len([n for n in names if n.startswith("lines/")]) == 15
    assert {n.removeprefix("rebuild/") for n in names if n.startswith("rebuild/")} == {
        "clause_resegmentation",
        "english_to_mandarin",
        "finished_replaces_live",
        "japanese_readings",
        "join_two_visible_captions",
        "language_switch",
        "late_translation",
        "live_supersedes_words",
        "mandarin_to_english",
        "provisional_to_finished_burst",
        "two_speaker_interleave_late_translation",
        "two_speakers",
        "word_link_classes",
        "word_link_class_unavailable",
    }
    for name in names:
        stream = streams.load(name)
        assert stream.events
        assert [t for t, _ in stream.events] == sorted(t for t, _ in stream.events)
        assert {u.source_id for _, u in stream.events} <= {streams.FIRST, streams.OTHER}


def test_the_patched_clock_rings_timers_in_order(qapp: QApplication) -> None:
    hands = Hands()
    rung: list[tuple[str, float]] = []
    with hands.patched():
        once = QTimer(singleShot=True, interval=50)
        often = QTimer(interval=20)
        once.timeout.connect(lambda: rung.append(("once", round(hands.now - START, 3))))
        often.timeout.connect(
            lambda: rung.append(("often", round(hands.now - START, 3)))
        )
        once.start()
        often.start()
        QTimer.singleShot(
            30, lambda: rung.append(("shot", round(hands.now - START, 3)))
        )
        assert once.isActive()
        hands.advance(START + 0.06)
        assert not once.isActive() and often.isActive()
        often.stop()
        hands.advance(START + 1.0)
    assert rung == [
        ("often", 0.02),
        ("shot", 0.03),
        ("often", 0.04),
        ("once", 0.05),
        ("often", 0.06),
    ]
    real = QTimer(singleShot=True, interval=1)
    real.start()
    assert real.isActive()  # the real timer is back
    real.stop()


def test_the_kept_list_of_deciding_functions_is_a_list() -> None:
    kept = json.loads((rulebook.RULES / "deciding.json").read_text("utf-8"))
    files = {*deciding.FILES, *deciding.LATER}
    assert set(kept["files"]) == files
    assert kept["deciding"]
    assert {entry["file"] for entry in kept["deciding"]} <= files
    today = {each.key for each in deciding.scan(rulebook.ROOT).listed}
    for rule in rulebook.load():
        assert {each["function"] for each in rule.decided} <= today


def test_every_display_file_is_scanned() -> None:
    found = deciding.scan(rulebook.ROOT)
    declared = (*deciding.FILES, *deciding.LATER)
    scanned = set(found.files)
    assert scanned == set(declared)
    assert len(declared) == len(scanned)
    assert {
        "core/listening/display.py",
        "ui_next/caption/appearance.py",
        "ui_next/caption/band.py",
        "ui_next/caption/canvas.py",
        "ui_next/caption/frames.py",
        "ui_next/caption/interactions.py",
        "ui_next/caption/notices.py",
        "ui_next/caption/panel_paint.py",
        "ui_next/caption/pointer_state.py",
        "ui_next/caption/popovers.py",
        "ui_next/caption/presentation.py",
        "ui_next/caption/scrolling.py",
        "ui_next/caption/widgets.py",
        "ui_next/caption/wording.py",
        "ui_next/render/caption_layout.py",
        "ui_next/render/caption_marks.py",
        "ui_next/caption_window.py",
        "ui_next/joined_window.py",
        "ui_next/transcript_canvas.py",
    } <= scanned


# --- the rulebook's check -------------------------------------------------------


def test_the_rulebook_as_committed_holds() -> None:
    # Reproduce the pictures with the same fresh Qt application as --write.
    # The shared application inherits text and font settings from earlier tests.
    subprocess.run(
        [sys.executable, "-m", "tools.scene_replay", "rulebook", "--check"],
        cwd=rulebook.ROOT,
        check=True,
        timeout=120,
    )


def _problems(path: Path, replacement: str | None) -> list[str]:
    """Plant one fault after checking the same paths clean. None hides a file."""
    edits: dict[Path, str | None] = {}

    # Path joins retain this subclass, so the checker still discovers the real
    # family modules and pictures. Only this call sees the edited inputs.
    class BookPath(Path):
        def exists(self, *, follow_symlinks: bool = True) -> bool:
            if self in edits and edits[self] is None:
                return False
            return super().exists(follow_symlinks=follow_symlinks)

        def open(
            self, mode="r", buffering=-1, encoding=None, errors=None, newline=None
        ):
            assert mode in ("r", "rt")
            if self not in edits:
                return super().open(mode, buffering, encoding, errors, newline)
            text = edits[self]
            if text is None:
                raise FileNotFoundError(self)
            return TextIOWrapper(
                BytesIO(text.encode("utf-8")),
                encoding=encoding,
                errors=errors,
                newline=newline,
            )

    rules, written = BookPath(rulebook.RULES), BookPath(rulebook.BOOK)
    assert list(rulebook.problems(rules, written)) == []
    edits[path] = replacement
    if path == rules / "rules.toml":
        # Isolate the invalid rule from the separate stale-book check.
        edits[written / "RULEBOOK.md"] = rulebook.render(rulebook.load(rules))
    return list(rulebook.problems(rules, written))


def _edit(path: Path, old: str, new: str, *, count: int = 1) -> list[str]:
    text = path.read_text("utf-8")
    assert old in text
    return _problems(path, text.replace(old, new, count))


def test_a_rule_with_no_test_fails() -> None:
    found = _edit(
        rulebook.RULES / "test_wrapping.py",
        '@pins("wrapping.every-row-is-a-single-line")',
        '@pins("wrapping.another-rule")',
        count=-1,
    )
    assert any("a rule with no test" in each for each in found)
    assert any("which is not a rule" in each for each in found)


def test_a_rule_with_no_planted_break_fails() -> None:
    found = _edit(
        rulebook.RULES / "test_wrapping.py",
        '@breaks("wrapping.every',
        '@pins("wrapping.every',
    )
    assert any("no planted break" in each for each in found)


def test_a_test_that_names_no_rule_fails() -> None:
    module = rulebook.RULES / "test_movement.py"
    extra = "\n\ndef test_something_nobody_ruled_on() -> None:\n    pass\n"
    found = _problems(module, module.read_text("utf-8") + extra)
    assert any("a test that names no rule" in each for each in found)


def test_a_stale_rulebook_fails() -> None:
    found = _edit(
        rulebook.BOOK / "RULEBOOK.md", "Words never fall", "Words sometimes fall"
    )
    assert "RULEBOOK.md is stale: run rulebook --write" in found


FIRST_UNCHANGED = {
    "movement.words-never-fall": "keep",
    "wrapping.every-row-is-a-single-line": "keep",
    "movement.no-sideways-slide": "keep",
    "movement.the-approved-glide": "keep",
}


def test_the_founders_marks_on_the_first_five_are_recorded() -> None:
    """A mark binds the approved statement to its digest."""
    rules = {rule.id: rule for rule in rulebook.load()}
    for rule_id, mark in FIRST_UNCHANGED.items():
        rule = rules[rule_id]
        assert (rule.mark, rule.marked_on) == (mark, "2026-11-27")
        assert rule.his_words == "Yes sounds good with display rules"
        assert rule.marked_statement == rule.statement_digest()
    waits = rules["movement.a-new-row-waits-then-fades-in"]
    # The prior "change" mark belongs to the earlier wording only.
    previous = replace(waits, statement=waits.said_before[0])
    assert previous.statement_digest() == "31603e1207c4"
    assert waits.statement.startswith("Every new row enters in reading order")
    assert not (
        waits.mark or waits.marked_on or waits.marked_statement or waits.his_words
    )
    marked = FIRST_UNCHANGED.keys() | INK_SIX.keys()
    unmarked = [r.id for r in rules.values() if r.mark and r.id not in marked]
    assert unmarked == []  # no other rule is marked yet


INK_SIX = {
    "ink.own-colours": "keep",
    "ink.fainter-while-spoken": "keep",
    "ink.older-captions-step-back": "change",
    "ink.a-link-is-one-colour": "keep",
    "ink.links-clear-of-the-text": "keep",
    "ink.no-links-while-spoken": "keep",
}


def test_claudes_marks_on_the_ink_family_are_recorded() -> None:
    """The ink marks cover five unchanged rules and the revised contrast step."""
    rules = {rule.id: rule for rule in rulebook.load()}
    for rule_id, mark in INK_SIX.items():
        rule = rules[rule_id]
        assert (rule.mark, rule.marked_on) == (mark, "2026-11-28")
        assert rule.his_words == (
            "marked by Claude under the founder's hand-off (2026-11-28 15:48)"
        )
        assert rule.marked_statement == rule.statement_digest()


def test_a_marked_rule_whose_statement_changed_fails() -> None:
    rule = next(r for r in rulebook.load() if r.id == "movement.no-sideways-slide")
    assert rule.mark == "keep"
    found = _edit(
        rulebook.RULES / "rules.toml",
        "Text never slides in from the side.",
        "Text slides.",
    )
    assert any("its statement changed after the founder marked it" in e for e in found)


def test_a_picture_that_no_longer_reproduces_fails(
    qapp: QApplication, tmp_path: Path
) -> None:
    picture = rulebook.Picture("one.png", "lines/a", "panel", (29, 36), "")
    pictures.take([picture], tmp_path)
    assert pictures.problems([picture], tmp_path) == ([], "")
    path = tmp_path / "pictures" / "one.png"
    image = QImage(str(path))
    for x in range(120, 220):
        for y in range(40, 60):
            image.setPixelColor(x, y, QColor("#ff00ff"))
    image.save(str(path))
    found, _ = pictures.problems([picture], tmp_path)
    assert found and "no longer reproduces" in found[0]
    moved = rulebook.Picture("one.png", "lines/a", "panel", (29, 37), "")
    found, _ = pictures.problems([moved], tmp_path)
    assert found and "another recipe" in found[0]
    # Retiring the last picture can leave either a PNG or a recipe on its own.
    path.rename(path.with_name("other.png"))
    found, _ = pictures.problems([], tmp_path)
    assert any("one.png" in error for error in found)
    assert any("other.png" in error for error in found)


def test_a_rule_decided_in_a_function_that_is_gone_fails() -> None:
    found = _edit(
        rulebook.RULES / "rules.toml", "Canvas._reveal_wraps", "Canvas._reveal_wrap"
    )
    assert any("not on the list of deciding functions" in each for each in found)


def test_a_missing_picture_fails() -> None:
    found = _problems(
        rulebook.BOOK / "pictures" / "movement.no-sideways-slide.png", None
    )
    assert found == [
        "movement.no-sideways-slide: its picture movement.no-sideways-slide.png is missing"
    ]
