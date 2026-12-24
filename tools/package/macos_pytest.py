"""Run the hosted Mac's protected tests alone, then independent modules together."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


def _files(directory: str, names: str) -> set[str]:
    return {f"{directory}/test_{name}.py" for name in names.split()}


# Only reviewed modules may overlap. Keep the slow synthetic recording journeys
# apart from the shell probes and from the bulk of the offscreen widget tests.
WORKERS = {
    "playback": _files(
        "tests/ui_next",
        """
        recording_playback_everywhere karaoke_playback line_replay
        recorded_words session_page_review session_page_redesign session_header
        session_find session_recall save_strip save_strip_surfaces
        save_sentence save_in_any_language saved_at_once saved_sentence_readings
        end_card_rows end_session history_rows history_live_and_recovery
        bar_readable_on_every_panel audio_clips a_named_note_keeps_its_role
        first_window_set_up fits_the_floor settings_explain colour_presets
        missing_cjk_fonts chinese_named_by_its_script chinese_fonts_named
        glyph_button fonts_ahead spoken_language_per_window keys_card_rows
        established_drawn detect_by_default field_hints_read
        one_click_learning_view combo_draws_its_own_mark
        """,
    )
    | _files(
        "tests/learning",
        """
        vocabulary anki_export learning_languages heard_coverage knowing
        lookups_kept levels from_server first_known words_index bands
        words_upgrade_bilingual listening_time exposures word_data saved_words
        merged_entries lookups facts_read_ahead your_words_order
        """,
    )
    | _files(
        "tests/lexicon",
        """
        korean packs english compounds chinese traditional turkish han arabic
        vietnamese korean_and_hindi entries chinese_names zhuyin stress jyutping scripts
        """,
    ),
    "history": _files(
        "tests/shell",
        """
        cantonese_restart delete_all_history delete_unkept_recordings
        durable_recording_deletion first_kept_notice history_local_privacy
        history_rollout_startup history_worker_failure live_retention
        live_retention_recovery opus_recovery_startup record_pause_resume
        recording_retention_quit recording_storage_failure
        recordings_play_everywhere_journey undo_quit_recording_deletion
        """,
    )
    | _files(
        "tests/ui_next",
        """
        history_page history_multi_delete_undo history_keep_choice history_tile_actions
        learning_page study_page words_sentences words_floor_rows words_note_rows
        words_tab_rows words_never_fall words_by_language learning_notice
        lookup_view lookup_counterpart lookup_counterpart_card line_arrival
        reading_lines reading_lines_shown reading_queue language_fit
        stress_shown gender_display jyutping_shown zhuyin_shown korean_hindi_shown
        mandarin_script_row respelling_shown translation_size
        """,
    )
    | _files(
        "tests",
        """
        captions caption_display caption_history caption_hold caption_model
        caption_selection continuations delays established_text failing_captions
        held_back line_keys line_languages pending_speech recent_speech
        settling short_turns transcript unanswered word_classes word_counterpart
        word_gaps word_split protocol timing dictation session_summary trace_summary
        caption_check usage_per_app reconnect mandarin_script sqlite_curriculum
        learning_resync unstable_connection follow_trace report_text listening_settings
        history_calls dictionary_writer_equivalence dictionary_genders warm_up
        respeaking japanese_romaji history_search_index minimum_ages learning_recount
        """,
    ),
    "views": _files(
        "tests/ui_next",
        """
        arrivals arrival_revisions attached_transcript_rows captions_sharp_over_video
        caption_chrome_text_size caption_delay caption_edges caption_flow
        caption_gestures caption_large_text_paint caption_layout caption_lines
        caption_overflow caption_paint_recovery caption_panel_drawn_once
        caption_panel_switch caption_pipeline_fuzz caption_lookup_actions
        caption_scene_ordering caption_scroll_shortcuts caption_surface
        caption_top_buffer caption_viewport flow flow_live_updates
        home home_views help_desktop_shortcuts
        joined_window_resizes joined_window_states language_names_in_a_sentence
        language_order latin_in_brushed_lines light_mode_caption_polish
        line_actions line_surfaces link_colours_told_apart link_shade_kept
        listening_bar long_headword main_window_resizes main_window_theme
        many_words_at_once mixed_stream_readings moved_characters names_stay_names
        newest_line_brighter notes_measure notice_keeps_clear older_step_by_step
        panel_fills_the_window panel_theme_pixels panel_views panels placement
        player_activity_map_and_nav interface_details reading_colour
        scene_orchestrator scene_orchestrator_fuzz scroll settings_arrival
        settings_captions_page settings_completeness settings_look_and_history_menus
        show_in_transcript_rows side_panel_narrow_playback speech_view spoken_language_list
        strip_never_overlaps strip_tips studying_rows tab_bars theme_switch
        tone tone_on_captions traditional_recorded transcript_lookup transcript_view
        transcript_window_resizes transcript_word_links watching_rows word_links_kept
        """,
    )
    | _files(
        "tests/ui",
        """
        retired_settings caption_feed words_read_ahead languages_not_offered
        caption_check_help settings_english larger_text_by_default language_choices
        level_line first_run_papers source_labels settings_handoff retired_video_settings
        learning_window_and_links arrows_back mandarin_sample listening_categories
        learning_load_view display
        """,
    ),
}


def pytest_addoption(parser: pytest.Parser) -> None:
    # tests.faulthandler_kept reads ci_batch before opening its trace.
    parser.addoption("--mac-batch", type=Path, dest="ci_batch")


def pytest_configure(config: pytest.Config) -> None:
    config.pluginmanager.register(_Report(config.getoption("ci_batch")))


class _Report:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.outcomes: list[tuple[str, str]] = []

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtestloop(self, session: pytest.Session) -> None:
        # After pytest's own mark filtering, before the first fixture. Only the
        # first process imports unknown files. Never infer coverage from -v.
        if self.folder.name != "protected" or session.testsfailed:
            return
        collection: dict[str, list[str]] = {}
        protected = []
        for item in session.items:
            path = item.path.relative_to(session.config.rootpath).as_posix()
            collection.setdefault(path, []).append(item.nodeid)
            if not any(path in files for files in WORKERS.values()):
                protected.append(item)
        (self.folder / "collection.json").write_text(
            json.dumps(collection), encoding="utf-8"
        )
        session.items[:] = protected

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.when == "call" or (report.when == "setup" and not report.passed):
            outcome: str = report.outcome
            if hasattr(report, "wasxfail"):
                outcome = "xfail" if report.skipped else "xpass"
            self.outcomes.append((report.nodeid, outcome))

    def pytest_sessionfinish(self) -> None:
        (self.folder / "results.json").write_text(
            json.dumps(self.outcomes), encoding="utf-8"
        )


def _child(folder: Path, args: list[str], env: dict[str, str], files: list[str]) -> int:
    folder.mkdir()
    private = dict(
        env,
        TMPDIR=str(folder),
        TMP=str(folder),
        TEMP=str(folder),
    )
    if "POLYGLOTIC_WINDOWS_LEFT_REPORT" in env:
        private["POLYGLOTIC_WINDOWS_LEFT_REPORT"] = str(folder / "windows.txt")
    if "GITHUB_STEP_SUMMARY" in env:
        private["GITHUB_STEP_SUMMARY"] = str(folder / "summary.md")
    if files:
        private["QT_QPA_PLATFORM"] = "offscreen"
    command = [
        sys.executable,
        "-m",
        "pytest",
        *args,
        "-p",
        __name__,
        f"--mac-batch={folder}",
        f"--basetemp={folder / 'tmp'}",
        *files,
    ]
    print(f"Starting Mac pytest {folder.name}", flush=True)
    with (folder / "output.log").open("wb") as log:
        try:
            return subprocess.run(
                command,
                env=private,
                stdout=log if files else None,
                stderr=subprocess.STDOUT,
                check=False,
            ).returncode
        except OSError as error:
            print(f"{folder.name}: could not start pytest: {error}", flush=True)
            return 1


def _finish(folder: Path, code: int, expected: list[str]) -> bool:
    print(f"Mac pytest {folder.name} exited {code}", flush=True)
    for name in ("output.log", "faulthandler.log"):
        path = folder / name
        if path.exists():
            print(
                path.read_text(encoding="utf-8", errors="replace"), end="", flush=True
            )
    summary = folder / "summary.md"
    if summary.exists():
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("ab") as out:
            out.write(summary.read_bytes())
    results = folder / "results.json"
    if not results.exists():
        print(f"{folder.name}: missing pytest results")
        return False
    rows = json.loads(results.read_text(encoding="utf-8"))
    actual = Counter(node for node, _ in rows)
    wanted = Counter(expected)
    if actual != wanted or len(actual) != len(expected):
        print(f"{folder.name}: missing {wanted - actual}, unexpected {actual - wanted}")
        return False
    # Compare IDs and outcomes against the same source run serially, even
    # when the hosted logger combines or drops lines of verbose output.
    digest = sha256(json.dumps(sorted(rows)).encode()).hexdigest()
    print(
        f"{folder.name}: {len(actual)} verified, {Counter(result for _, result in rows)}"
        f", SHA256 {digest}"
    )
    return code == 0


def run(args: list[str], env: dict[str, str]) -> int:
    # Keep macOS local socket names short even under a long RUNNER_TEMP.
    with TemporaryDirectory(dir="/tmp" if sys.platform == "darwin" else None) as tmp:
        root = Path(tmp)
        protected = root / "protected"
        code = _child(protected, args, env, [])
        plan = protected / "collection.json"
        if not plan.exists():
            _finish(protected, code, [])
            print("Missing pytest collection")
            return 1
        collection = json.loads(plan.read_text(encoding="utf-8"))
        batches = {
            name: [path for path in collection if path in files]
            for name, files in WORKERS.items()
        }
        remaining = dict(collection)
        expected = {
            name: [node for path in paths for node in remaining.pop(path)]
            for name, paths in batches.items()
        }
        ok = _finish(
            protected, code, [node for ids in remaining.values() for node in ids]
        )
        # Drain every started process before reading results or restoring the
        # keychain, including when a sibling cannot start.
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = {
                name: pool.submit(_child, root / name, args, env, paths)
                for name, paths in batches.items()
                if paths
            }
        for name, job in jobs.items():
            if not _finish(root / name, job.result(), expected[name]):
                ok = False
        return 0 if ok else 1
