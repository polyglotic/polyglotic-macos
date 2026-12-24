"""Record and compare the transcript behaviour before the shared renderer.

This is deliberately a small, standalone characterisation.  It uses the real
``TranscriptWindow`` for painting, selection and exporting, but only synthetic
captions and an explicitly stopped UTC clock.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEvent, QLocale, QPoint, QPointF, Qt
from PySide6.QtGui import QFont, QFontInfo, QGuiApplication, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.recheck import RecheckOutcome, RecheckResult
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.placement import Rect

WIDTH_PX = 520
HEIGHT_PX = 300
FONT_PX = 16
FORMATS = ("txt", "srt", "csv")
WINDOWS = ("alpha", "beta")
STATES = ("open", "after-close")

EN = Language("en")
AR = Language("ar")


class _Store:
    """In-memory settings: the proof never scans a learner's files."""

    def __init__(self) -> None:
        self.values: dict[str, object] = {"targets": ["ar"]}

    def load(self) -> dict[str, object]:
        return dict(self.values)

    def save(self, values: object) -> None:
        assert isinstance(values, dict)
        self.values = dict(values)


def _updates(source: SourceId, name: str) -> list[CaptionUpdate]:
    """Public made-up text covering wrapping and difficult Unicode."""
    texts = [
        (f"{name.title()} short line.", f"{name.title()} سطر قصير."),
        (
            f'A wrapped {name} bilingual line that must wrap across the fixed viewport, cafe\u0301, telescope 🔭, combining text, and a quoted "field" repeated for deterministic wrapping.',
            "هذا سطر ثنائي اللغة طويل يلتف من اليمين إلى اليسار.",
        ),
        (f"The {name} correction candidate.", f"تصحيح {name}."),
        (f"Final {name} row for cross-row selection.", f"الصف الأخير {name}."),
    ]
    return [
        CaptionUpdate(
            CaptionId(f"{source}-{index}"),
            source,
            CaptionKind.FINISHED,
            clauses=(Clause(original, translations={AR: translated}),),
            language=EN,
            languages_heard=(EN,),
        )
        for index, (original, translated) in enumerate(texts)
    ]


def _clock() -> Iterator[datetime]:
    moment = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    while True:
        yield moment
        moment += timedelta(seconds=2)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _record_window(
    app: QApplication,
    output: Path,
    name: str,
    state: str,
    window: TranscriptWindow,
    reverse: bool,
    plant: str | None,
) -> list[dict[str, object]]:
    transcript = window.transcript
    window.animate = False
    window.resize(WIDTH_PX, HEIGHT_PX)
    window.show()
    app.processEvents()
    deadline = time.monotonic() + 2.0
    while "save" not in window.buttons and time.monotonic() < deadline:
        QTest.qWait(10)
    assert "save" in window.buttons, "secondary transcript controls did not build"
    app.processEvents()
    window.refresh()
    app.processEvents()
    window.list.zone = UTC

    lines = transcript.lines
    one = (lines[1].key, 0, 2)
    translation = lines[2].rows[1].text
    boundary = len(translation) - 1
    if name == "beta":
        # Select up to the Latin word, not at its bidirectional punctuation.
        boundary = translation.index("beta.")
        if plant == "endpoint" and state == "after-close":
            boundary = len(translation)
    other = (lines[2].key, 1, boundary)
    start, end = (other, one) if reverse else (one, other)

    def point_for(spot: tuple[int, int, int]) -> QPoint:
        for line, laid, at in window.list.drawn:
            if line.key != spot[0]:
                continue
            for row in laid.rows:
                if row.index != spot[1]:
                    continue
                for visual in range(row.layout.lineCount()):
                    text_line = row.layout.lineAt(visual)
                    bounds = text_line.naturalTextRect().translated(at)
                    pixels = range(round(bounds.left()), round(bounds.right()) + 1)
                    # At a bidi boundary the visual caret can round into a different
                    # run on another platform. Use a pixel inside the intended caret.
                    for x in pixels:
                        cursor = text_line.xToCursor(x - at.x())
                        if row.source_index(cursor) == spot[2]:
                            y = (
                                at.y()
                                + row.top
                                + text_line.y()
                                + text_line.height() / 2
                            )
                            return QPoint(x, round(y))
        raise AssertionError(f"selection endpoint is not painted: {spot}")

    # A learner's real forward/reverse mouse drag, not assigned model endpoints.
    begin, finish = point_for(start), point_for(end)
    QTest.mousePress(window.list, Qt.MouseButton.LeftButton, pos=begin)
    QTest.mouseMove(window.list, (begin + finish) / 2)
    QTest.mouseMove(window.list, finish)
    QTest.mouseRelease(window.list, Qt.MouseButton.LeftButton, pos=finish)
    # Copy through the window shortcut, so disconnected Copy wiring fails.
    QTest.keyClick(window, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    selection = QGuiApplication.clipboard().text()
    prefix = f"{state}.{name}"
    selected_path = output / f"{prefix}.selection.txt"
    selected_path.write_text(selection, encoding="utf-8", newline="")

    image_path = output / f"{prefix}.png"
    if plant == "row-shift" and state == "open" and name == "alpha":
        # Move a real painted caption row, rather than doctoring the PNG after it
        # was captured.  The heading stays put, isolating the renderer coordinate.
        original_paint = window.list.engine.paint
        shifted_key = lines[1].key

        def shifted_paint(painter, line, laid, at, ink, marks, **kwargs):
            if line.key == shifted_key:
                at = QPointF(at.x(), at.y() + 1)
            return original_paint(painter, line, laid, at, ink, marks, **kwargs)

        with patch.object(window.list.engine, "paint", side_effect=shifted_paint):
            window.list.grab().save(str(image_path), "PNG")
    else:
        window.list.grab().save(str(image_path), "PNG")
    entries: list[dict[str, object]] = [
        {
            "key": f"{state}/{name}/image",
            "path": image_path.name,
            "kind": "image",
            "sha256": _sha256(image_path),
        },
        {
            "key": f"{state}/{name}/selection",
            "path": selected_path.name,
            "kind": "selection",
            "sha256": _sha256(selected_path),
        },
    ]
    for suffix in FORMATS:
        path = output / f"{prefix}.{suffix}"
        if path.exists():
            raise AssertionError(f"refusing stale Save As output: {path}")
        # Save through the learner-facing action and a deterministic chooser.
        chooser = patch(
            "polyglotic_desktop.ui_next.transcript_window.QFileDialog.getSaveFileName",
            return_value=(str(path), ""),
        )

        def click_visible_save() -> None:
            save = window.buttons["save"]
            if save.isVisible():
                save.click()
                return
            more = window.buttons["more"]
            assert more.isVisible() and more.menu() is not None
            more.click()
            app.processEvents()
            more.menu().actions()[-1].trigger()

        if (
            plant == "drop-srt"
            and state == "open"
            and name == "beta"
            and suffix == "srt"
        ):
            # Remove the actual retained caption for this one learner save, then
            # restore it.  No formatter or captions_kept() replacement is used.
            removed = transcript.captions._built.pop(lines[-1].key)
            try:
                with chooser:
                    click_visible_save()
            finally:
                transcript.captions._built[lines[-1].key] = removed
        else:
            with chooser:
                click_visible_save()
        if not path.exists():
            raise AssertionError(f"Save As did not create {path}")
        entries.append(
            {
                "key": f"{state}/{name}/{suffix}",
                "path": path.name,
                "kind": suffix,
                "sha256": _sha256(path),
            }
        )
    return entries


def capture(
    output: Path,
    plant: str | None = None,
    *,
    expect_product_root: Path | None = None,
    expect_commit: str | None = None,
) -> dict[str, object]:
    """Capture two sources before and after destruction/reopening."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault("QT_SCALE_FACTOR", "1")
    os.environ["TZ"] = "UTC"
    if hasattr(__import__("time"), "tzset"):
        __import__("time").tzset()
    QLocale.setDefault(QLocale.c())
    existing = QApplication.instance()
    app = (
        existing
        if isinstance(existing, QApplication)
        else QApplication(["transcript-step1"])
    )
    app.setCursorFlashTime(0)
    font = QFont("DejaVu Sans")
    font.setPixelSize(FONT_PX)
    app.setFont(font)
    if output.exists():
        raise AssertionError(f"capture output must be fresh: {output}")
    output.mkdir(parents=True)
    product_root = Path(inspect.getfile(TranscriptWindow)).resolve().parents[3]
    product_commit = subprocess.run(
        ["git", "-C", str(product_root), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if (
        expect_product_root is not None
        and product_root != expect_product_root.resolve()
    ):
        raise AssertionError(
            f"imported product {product_root}, expected {expect_product_root.resolve()}"
        )
    if expect_commit is not None and not product_commit.startswith(expect_commit):
        raise AssertionError(
            f"imported commit {product_commit}, expected {expect_commit}"
        )
    store = _Store()
    area = lambda: [Rect(0, 0, 1920, 1040)]
    sources = {name: SourceId(f"proof-{name}") for name in WINDOWS}
    windows = CaptionWindows(store, areas=area)
    windows.set_labels(
        {
            sources["alpha"]: SourceLabel("Alpha", "#4dd0e1"),
            sources["beta"]: SourceLabel("Beta", "#ff8fbe"),
        },
        "You",
    )
    ticks = _clock()
    transcripts = Transcripts(windows, store, areas=area, clock=lambda: next(ticks))
    current_desktop = None
    if not product_commit.startswith("7a479bd92d9f"):
        # Build the learner's actual application object and enter through the
        # startup wiring.  In particular, do not reproduce either consumer's
        # feed subscription here: this proof must fail if startup forgets one.
        from polyglotic_desktop.core.listening.history import CaptionHistory
        from polyglotic_desktop.main import wire_caption_windows, wire_transcripts
        from polyglotic_desktop.ui.app import DesktopApp

        current_desktop = DesktopApp(store, None, None, history=CaptionHistory())
        wire_caption_windows(windows, current_desktop, lambda: None)
        wire_transcripts(transcripts, current_desktop)
    windows.set_captioned([(name, sources[name]) for name in WINDOWS])
    for caption_window in windows.windows.values():
        caption_window.set_language(AR)
    updates = {name: _updates(sources[name], name) for name in WINDOWS}
    for index in range(4):
        for name in WINDOWS:  # deliberately interleaved
            if current_desktop is None:
                transcripts.apply(updates[name][index])
            else:
                update = updates[name][index]
                if name == "alpha" and index == 2:
                    update = replace(update, kind=CaptionKind.LIVE)
                current_desktop.feed.apply(update)
    overflow = CaptionUpdate(
        CaptionId(f"{sources['alpha']}-overflow"),
        sources["alpha"],
        CaptionKind.FINISHED,
        clauses=(Clause("Temporary scroll proof row."),),
        language=EN,
        languages_heard=(EN,),
    )
    if current_desktop is None:
        transcripts.apply(overflow)
    else:
        current_desktop.feed.apply(overflow)
    for name in WINDOWS:
        transcripts.show(name)
        shown = transcripts.shown[name]
        shown.animate = False
        shown.resize(WIDTH_PX, HEIGHT_PX)
        shown.show()
        app.processEvents()
        shown.list.go_to_oldest()
        shown.list.zone = UTC
    anchors = {}
    for name in WINDOWS:
        anchor = transcripts.transcripts[name].scroll.anchor
        anchors[name] = anchor.key if anchor is not None else None
    beta_window = transcripts.shown["beta"]
    beta_export = (
        getattr(beta_window, "_export", None) or beta_window._rail.export_captions
    )
    beta_before = {
        suffix: beta_export(
            transcripts.transcripts["beta"].captions_kept(),
            "text" if suffix == "txt" else suffix,
        ).encode("utf-8-sig" if suffix == "csv" else "utf-8")
        for suffix in FORMATS
    }
    correction = RecheckResult(
        updates["alpha"][2].caption_id,
        RecheckOutcome.CHECKED,
        (
            Clause(
                "The alpha correction only.",
                translations={AR: "صححت ألفا وحدها."},
            ),
        ),
        EN,
        (EN,),
    )
    if current_desktop is None:
        # Repeatability at the old reference intentionally uses its historical,
        # now-retired learner-approved entry rather than pretending it is current.
        windows.use_checked(correction.caption_id, correction)  # type: ignore[attr-defined]
        transcripts.use_checked(  # type: ignore[attr-defined]
            correction.caption_id, correction
        )
    else:
        # The finished answer corrects the live caption through
        # CaptionGroups.project, CaptionFeed.show_answer and normal wiring.
        current_desktop.feed.apply(
            replace(updates["alpha"][2], clauses=correction.clauses)
        )
    app.processEvents()
    held_scroll = True
    for name in WINDOWS:
        scroll = transcripts.transcripts[name].scroll
        anchor = scroll.anchor
        held_scroll = held_scroll and (
            anchor is not None and anchor.key == anchors[name] and not scroll.following
        )
    withdrawn = replace(overflow, kind=CaptionKind.WITHDRAWN, clauses=())
    if current_desktop is None:
        transcripts.apply(withdrawn)
    else:
        current_desktop.feed.apply(withdrawn)
    app.processEvents()
    wrapped = all(
        any(
            row.opacity > 0 and (row.visual_line > 0 or row.layout.lineCount() > 1)
            for line, laid, _ in transcripts.shown[name].list.drawn
            if line.caption_id == updates[name][1].caption_id
            for row in laid.rows
        )
        for name in WINDOWS
    )
    models = dict(transcripts.transcripts)
    shown_before = dict(transcripts.shown)
    beta_bytes_before = tuple(
        row.text for line in models["beta"].lines for row in line.rows
    )
    entries: list[dict[str, object]] = []
    for index, name in enumerate(WINDOWS):
        entries += _record_window(
            app, output, name, "open", transcripts.shown[name], bool(index), plant
        )
    caption = windows.windows["alpha"]
    windows.set_captioned([("beta", sources["beta"])])
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    transcripts.show("alpha")
    refused = "alpha" not in transcripts.shown
    destroyed = "alpha" not in windows.windows and not isValid(caption)
    beta_survived = (
        transcripts.transcripts["beta"] is models["beta"]
        and transcripts.shown["beta"] is shown_before["beta"]
        and beta_bytes_before
        == tuple(row.text for line in models["beta"].lines for row in line.rows)
    )
    beta_after_window = transcripts.shown["beta"]
    beta_after_export = (
        getattr(beta_after_window, "_export", None)
        or beta_after_window._rail.export_captions
    )
    beta_exports_unchanged = beta_before == {
        suffix: beta_after_export(
            transcripts.transcripts["beta"].captions_kept(),
            "text" if suffix == "txt" else suffix,
        ).encode("utf-8-sig" if suffix == "csv" else "utf-8")
        for suffix in FORMATS
    }
    windows.set_captioned([(name, sources[name]) for name in WINDOWS])
    transcripts.show("alpha")
    app.processEvents()
    retained = transcripts.transcripts["alpha"] is models["alpha"]
    alpha_rows_retained = any(
        row.text == "The alpha correction only."
        for line in models["alpha"].lines
        for row in line.rows
    )
    lifecycle = {
        "caption_destroyed": destroyed,
        "absent_reopen_refused": refused,
        "retained_on_readd": retained,
        "alpha_rows_retained": alpha_rows_retained,
        "beta_window_survived": beta_survived,
        "beta_exports_unchanged": beta_exports_unchanged,
        "held_scroll_across_correction": held_scroll,
        "wrapped_row_observed": wrapped,
    }
    if not all(lifecycle.values()):
        raise AssertionError(f"caption lifecycle failed: {lifecycle}")
    lifecycle_path = output / "absent-source.alpha.json"
    lifecycle_path.write_text(json.dumps(lifecycle, sort_keys=True) + "\n", "utf-8")
    entries.append(
        {
            "key": "absent-source/alpha/result",
            "path": lifecycle_path.name,
            "kind": "state",
            "sha256": _sha256(lifecycle_path),
        }
    )
    for index, name in enumerate(WINDOWS):
        entries += _record_window(
            app,
            output,
            name,
            "after-close",
            transcripts.shown[name],
            bool(index),
            plant,
        )
    if plant == "missing-after-close":
        (output / "after-close.alpha.csv").unlink()
    row_fonts = sorted(
        {
            (row.layout.font().family(), row.layout.font().pixelSize())
            for shown in transcripts.shown.values()
            for _, laid, _ in shown.list.drawn
            for row in laid.rows
        }
    )
    alpha_window = transcripts.shown["alpha"]
    viewport = alpha_window.list
    chrome_widget = getattr(alpha_window, "transcript_tab", alpha_window)
    manifest: dict[str, object] = {
        "schema": 1,
        "case": "two-sources-unicode-correction-scrolled-selection",
        "cases": 1,
        "windows": len(WINDOWS),
        "states": len(STATES),
        "images": len(WINDOWS) * len(STATES),
        "selections": len(WINDOWS) * len(STATES),
        "exports": len(WINDOWS) * len(STATES) * len(FORMATS),
        "formats_per_window_state": len(FORMATS),
        "caption_lifecycle": lifecycle,
        "viewport_px": [viewport.width(), viewport.height()],
        "requested_font": [app.font().family(), app.font().pixelSize()],
        "chrome_font": QFontInfo(chrome_widget.font()).family(),
        "resolved_row_fonts": row_fonts,
        "device_scale": viewport.devicePixelRatioF(),
        "locale": QLocale().name(),
        "time_zone": "UTC",
        "product_root": str(product_root),
        "product_commit": product_commit,
        "entries": entries,
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    transcripts.close()
    windows.close()
    return manifest


def _first_image_difference(left: Path, right: Path) -> str:
    expected, actual = QImage(str(left)), QImage(str(right))
    if expected.size() != actual.size():
        return f"image size {expected.width()}x{expected.height()} != {actual.width()}x{actual.height()}"
    for y in range(expected.height()):
        for x in range(expected.width()):
            if expected.pixel(x, y) != actual.pixel(x, y):
                return f"pixel ({x},{y})"
    return "encoded PNG bytes"


def _first_byte_difference(left: bytes, right: bytes) -> int:
    for index, pair in enumerate(zip(left, right, strict=False)):
        if pair[0] != pair[1]:
            return index
    return min(len(left), len(right))


def compare(reference: Path, candidate: Path) -> list[str]:
    """Return precise differences; missing case keys are differences too."""
    manifests = []
    for directory in (reference, candidate):
        path = directory / "manifest.json"
        if not path.exists():
            return [f"missing {path}"]
        manifests.append(json.loads(path.read_text(encoding="utf-8")))
    indexed = [
        {entry["key"]: entry for entry in manifest["entries"]} for manifest in manifests
    ]
    differences: list[str] = []
    for key in sorted(set(indexed[0]) | set(indexed[1])):
        if key not in indexed[0] or key not in indexed[1]:
            differences.append(f"{key}: missing case key")
            continue
        left = reference / indexed[0][key]["path"]
        right = candidate / indexed[1][key]["path"]
        if not left.exists() or not right.exists():
            differences.append(f"{key}: missing output")
            continue
        a, b = left.read_bytes(), right.read_bytes()
        if a == b:
            continue
        if indexed[0][key]["kind"] == "image":
            where = _first_image_difference(left, right)
        else:
            where = f"byte {_first_byte_difference(a, b)}"
        differences.append(f"{key}: first differs at {where}")
    return differences


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    record = commands.add_parser("capture")
    record.add_argument("output", type=Path)
    record.add_argument("--expect-product-root", type=Path)
    record.add_argument("--expect-commit")
    record.add_argument(
        "--plant",
        choices=("row-shift", "endpoint", "drop-srt", "missing-after-close"),
    )
    diff = commands.add_parser("compare")
    diff.add_argument("reference", type=Path)
    diff.add_argument("candidate", type=Path)
    args = parser.parse_args(argv)
    if args.command == "capture":
        manifest = capture(
            args.output,
            args.plant,
            expect_product_root=args.expect_product_root,
            expect_commit=args.expect_commit,
        )
        print(
            json.dumps(
                {
                    key: manifest[key]
                    for key in (
                        "cases",
                        "windows",
                        "states",
                        "images",
                        "selections",
                        "exports",
                    )
                }
            )
        )
        return 0
    differences = compare(args.reference, args.candidate)
    for difference in differences:
        print(difference, file=sys.stderr)
    return bool(differences)


if __name__ == "__main__":
    raise SystemExit(main())
