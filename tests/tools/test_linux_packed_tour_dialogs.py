"""Focused regressions for the packed tour's native save-dialog route."""

from tools.linux_packed_tour import (
    ANKI_EXPORT_BUTTON,
    ANKI_EXPORT_STEPS,
    portal_save_file_called,
)


def test_anki_export_route_opens_the_counted_saved_words_tab() -> None:
    assert ANKI_EXPORT_STEPS == (
        "?Words",
        "Export to Anki…",
        ANKI_EXPORT_BUTTON,
    )


def test_portal_check_fails_without_the_expected_save_file_call() -> None:
    title = "Export an Anki deck"

    assert not portal_save_file_called(f'string "{title}"', title)
    assert not portal_save_file_called("member=SaveFile", title)
    assert portal_save_file_called(f'member=SaveFile\nstring "{title}"', title)
