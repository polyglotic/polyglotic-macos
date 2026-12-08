"""The first Cantonese save is reviewable after restarting the real app."""

from contextlib import closing
from pathlib import Path

import PySide6.QtWidgets  # noqa: F401
from tests.shell.cantonese_words import CANTONESE_LINE, TRANSLATION
from tests.shell.test_shell_net import record_in_subprocess

from polyglotic_desktop.adapters.sqlite_learning import open_learning_store
from polyglotic_desktop.main import learning_file


def test_caption_word_and_cold_cantonese_sentence_survive_cli_restart(
    tmp_path: Path,
) -> None:
    saved = record_in_subprocess("cantonese_caption_save", tmp_path)["notes"]
    assert "words_restart_error" not in saved, saved.get("words_restart_error")
    data = tmp_path / "run" / "data"
    cantonese_file = learning_file(data, "yue")
    assert cantonese_file.is_file()
    with closing(open_learning_store(cantonese_file)) as cantonese:
        assert [
            (sentence.original, sentence.translation)
            for sentence in cantonese.saved_sentences()
        ] == [(CANTONESE_LINE, TRANSLATION)]
    reopened = record_in_subprocess("cantonese_words_reopen", tmp_path)["notes"]
    assert "words_restart_error" not in reopened, reopened.get("words_restart_error")
    assert reopened["words_restart"] == {**saved["words_restart"], "theme": "light"}
