"""Keep the import set stable while the composition root is split."""

from functools import cache
from pathlib import Path

import pytest
from tools.import_set import (
    import_diff,
    loaded_modules,
    read_snapshot,
    snapshot_modules,
)

NOT_BEFORE_THE_WINDOW = (
    "numpy",
    "onnxruntime",
    "pydantic",
    "websockets",
    "nacl",
    "genanki",
    "urllib.request",
    "polyglotic_desktop.connection.protocol",
    "polyglotic_desktop.platform.speech_pipeline",
    # The install and network checks are split out of main in R1 (859, M4).
    "polyglotic_desktop.main.install_checks",
    "polyglotic_desktop.main.network_checks",
    # Mandarin in Traditional (375): read when a caption first needs it;
    # Thai's split: when a Thai pack opens (400)
    "polyglotic_desktop.adapters.traditional_table",
    "polyglotic_desktop.core.lexicon.traditional",
    "polyglotic_desktop.core.lexicon.thai",
)
"""Imported after the window's first paint (or never, from source)."""

DEFERRED_UI_AND_DIALOGS = (
    # History pages and helpers (2930): tunables register from views.history_tiles.
    "polyglotic_desktop.ui_next.session_words",
    "polyglotic_desktop.ui_next.history_groups",
    # Side panel widgets (2930): imported when a side panel is first built.
    "polyglotic_desktop.ui_next.side_panel",
    "polyglotic_desktop.ui_next.panel_glass",
    "polyglotic_desktop.ui_next.views.side_panel",
    # Transcript window widgets (2930): imported when a transcript opens.
    "polyglotic_desktop.ui_next.transcript_canvas",
    "polyglotic_desktop.ui_next.transcript_window",
    "polyglotic_desktop.ui_next.transcript_controls",
    # Caption window, canvas and layout (2930): imported when captioning starts.
    "polyglotic_desktop.ui_next.caption_window",
    "polyglotic_desktop.ui_next.caption.canvas",
    "polyglotic_desktop.ui_next.caption_layout",
    "polyglotic_desktop.ui_next.caption_marks",
    "polyglotic_desktop.ui_next.joined_window",
    "polyglotic_desktop.ui_next.end_session",
    "polyglotic_desktop.ui_next.pointer_watch",
    "polyglotic_desktop.ui_next.settings_popover",
    "polyglotic_desktop.ui_next.views.flow",
    # Post-paint dialogs, crash/problem reports and exit helpers (2930).
    "polyglotic_desktop.adapters.crash_report",
    "polyglotic_desktop.adapters.feedback_files",
    "polyglotic_desktop.adapters.problem_report_files",
    "polyglotic_desktop.adapters.relaunch",
    "polyglotic_desktop.adapters.windows_session",
    "polyglotic_desktop.perf.trace_summary",
    "polyglotic_desktop.ui.delete_learning",
    "polyglotic_desktop.ui.feedback",
    "polyglotic_desktop.ui.move_to_applications",
    "polyglotic_desktop.ui.problem_report",
    "polyglotic_desktop.ui_next.crash_offer",
)
"""UI windows, History helpers and post-paint dialogs kept out of startup (2930)."""


@cache
def _imports_at_start() -> set[str]:
    return loaded_modules()


def test_importing_main_has_the_snapshot_import_set() -> None:
    changes = import_diff(read_snapshot(), snapshot_modules(_imports_at_start()))
    assert not changes, (
        f"Startup import set changed\n{changes}\n"
        "For an intentional change, run "
        'python -m tools.import_set --update --reason "..."'
    )


def test_importing_main_leaves_the_connection_and_speech_libraries_for_later() -> None:
    too_early = sorted(set(NOT_BEFORE_THE_WINDOW) & _imports_at_start())
    assert not too_early, f"Imported with main: {', '.join(too_early)}"


def test_importing_main_defers_caption_history_side_panel_and_post_paint_modules() -> (
    None
):
    too_early = sorted(set(DEFERRED_UI_AND_DIALOGS) & _imports_at_start())
    assert not too_early, (
        f"Deferred startup modules imported with main: {', '.join(too_early)}"
    )


@pytest.mark.parametrize(
    "surface",
    [
        "word_links_control",
        "transcript_canvas",
        "transcript_window",
        "side_panel",
        "archive_canvas",
    ],
)
def test_reading_surfaces_leave_the_caption_window_unloaded(surface: str) -> None:
    loaded = loaded_modules(f"polyglotic_desktop.ui_next.{surface}")
    assert not loaded.intersection(
        {
            "polyglotic_desktop.ui_next.caption_window",
            "polyglotic_desktop.ui_next.caption.canvas",
        }
    )


def test_startup_registers_deferred_tunables_without_importing_their_pages() -> None:
    import json
    import subprocess
    import sys

    script = """import json, sys
import polyglotic_desktop.main
from polyglotic_desktop.core.shared.tunables import declarations
print(json.dumps({
    "registered": sorted(declarations()),
    "loaded": [
        name for name in (
            "numpy",
            "polyglotic_desktop.ui_next.session_playback",
            "polyglotic_desktop.app.transcript_player",
            "polyglotic_desktop.ui_next.session_review_panel",
            "polyglotic_desktop.ui_next.session_words",
            "polyglotic_desktop.ui_next.history_groups",
            "polyglotic_desktop.ui_next.caption_window",
            "polyglotic_desktop.ui_next.end_session",
            "polyglotic_desktop.ui_next.strip_tips",
            "polyglotic_desktop.ui_next.transcript_canvas",
            "polyglotic_desktop.ui_next.transcript_window",
        )
        if name in sys.modules
    ],
}))
"""
    found = json.loads(
        subprocess.check_output([sys.executable, "-c", script], text=True)
    )
    expected = {
        "history.session_new_words_limit",
        "language_tag_min_captions",
        "history.language_tag_alpha",
        "session_playback.seek_step",
        "session_playback.seek_page",
        "playback.skip_silence_after_seconds",
        "playback.skip_silence_lead_in_seconds",
        "session_page.open_width",
        "session_page.review_column_min_width",
        "session_page.review_column_width",
        "caption_window.notice_edge",
        "history.end_card",
        "caption_window.notice_keycap_gap_px",
        "transcript_focused_line_alpha",
        "transcript.saved_line_anchor",
    }
    assert expected <= set(found["registered"])
    assert found["loaded"] == []


def test_import_set_reports_an_eager_numpy_import(tmp_path: Path) -> None:
    (tmp_path / "planted_start.py").write_text(
        "import polyglotic_desktop.main\nimport numpy\n", encoding="utf-8"
    )
    actual = snapshot_modules(loaded_modules("planted_start", import_path=tmp_path))
    changes = import_diff(read_snapshot(), actual)
    assert "Added modules\n" in changes
    assert "  + numpy" in changes.splitlines(), changes
    assert not any(line.startswith("  + numpy.") for line in changes.splitlines())


def test_the_interpreter_s_own_start_hooks_are_not_main_s_imports() -> None:
    """GitHub's Linux image loads a `sitecustomize` before any code runs."""
    recorded = snapshot_modules({"sitecustomize", "numpy.core", "json", "PySide6"})
    assert recorded == {"numpy", "PySide6"}
