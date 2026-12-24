"""Keep new UI modules in packages and shrink this inventory as modules move."""

from pathlib import Path

UI_NEXT = Path(__file__).resolve().parents[1] / "src" / "polyglotic_desktop" / "ui_next"

# Remove each retired filename in the same commit that moves the module.
FLAT_UI_MODULES = {
    "__init__.py",
    "account_page.py",
    "alpha_notice.py",
    "archive_canvas.py",
    "archive_presentation.py",
    "audio_clips.py",
    "canvas_host.py",
    "caption_copy.py",
    "caption_delay.py",
    "caption_set_up.py",
    "caption_window.py",
    "caption_windows.py",
    "capture_status.py",
    "consent.py",
    "crash_offer.py",
    "dictation_sign.py",
    "end_session.py",
    "explain.py",
    "first_run.py",
    "first_window.py",
    "follow_trace.py",
    "heard_lines.py",
    "help_page.py",
    "history_groups.py",
    "history_page.py",
    "history_tile_actions.py",
    "home.py",
    "hotkeys_card.py",
    "joined_window.py",
    "language_picker.py",
    "language_tags.py",
    "learning_page.py",
    "level_picker.py",
    "line_bookmarks.py",
    "line_karaoke.py",
    "live_strip.py",
    "lookup_card.py",
    "main_window.py",
    "no_tray.py",
    "pack_row.py",
    "panel_cards.py",
    "panel_glass.py",
    "panel_saved.py",
    "panels.py",
    "plan.py",
    "save_folder.py",
    "save_strip.py",
    "save_strip_hosts.py",
    "saved_sentence_history.py",
    "saved_sentence_readings.py",
    "saved_sentence_row.py",
    "saved_sentence_view.py",
    "saved_sentences.py",
    "selection_reading.py",
    "sentence_card.py",
    "session_chrome.py",
    "session_page.py",
    "session_playback.py",
    "session_recall.py",
    "session_retention.py",
    "session_review.py",
    "session_review_panel.py",
    "session_timeline.py",
    "session_words.py",
    "settings_accordion.py",
    "settings_finder.py",
    "settings_groups.py",
    "settings_page.py",
    "settings_popover.py",
    "side_panel.py",
    "side_panels.py",
    "sound_card.py",
    "spoken_list.py",
    "strip_tips.py",
    "study_page.py",
    "surface_playback.py",
    "system_move.py",
    "transcript_canvas.py",
    "transcript_editing.py",
    "transcript_window.py",
    "transcripts.py",
    "unlock_spot.py",
    "upgrade.py",
    "upgrade_terms.py",
    "usage.py",
    "word_speech.py",
    "word_table.py",
    "words_page.py",
}


def _flat_ui_modules() -> set[str]:
    return {path.name for path in UI_NEXT.glob("*.py") if path.is_file()}


def test_no_new_flat_ui_modules() -> None:
    added = _flat_ui_modules() - FLAT_UI_MODULES
    assert not added, "Move new UI modules into a package: " + ", ".join(
        f"ui_next/{name}" for name in sorted(added)
    )


def test_retired_ui_modules_leave_the_inventory() -> None:
    retired = FLAT_UI_MODULES - _flat_ui_modules()
    assert not retired, "Remove retired modules from FLAT_UI_MODULES: " + ", ".join(
        f"ui_next/{name}" for name in sorted(retired)
    )
