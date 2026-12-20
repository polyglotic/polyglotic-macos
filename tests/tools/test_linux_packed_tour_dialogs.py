"""Focused regressions for the packed tour's native save-dialog route."""

from argparse import Namespace
from itertools import count
from pathlib import Path
from unittest.mock import Mock, patch

from tools import linux_packed_tour as tour


def test_anki_export_route_opens_the_counted_saved_words_tab(tmp_path: Path) -> None:
    # The tour exchanges files with dbus-monitor and records the driver's output.
    args = Namespace(out=tmp_path, tray="no")
    bus = Mock()
    bus.run.return_value = Mock(
        stdout='{"pressed": "Anki deck (.apkg)"}\n', stderr="", returncode=0
    )
    windows = [{"shown": True, "name": "Polyglotic", "width": 900}]
    with (
        patch.object(tour, "subprocess", bus),
        patch.object(tour, "Packed"),
        patch.object(tour, "returning_learner"),
        patch.object(tour, "x_windows", return_value=windows),
        patch.object(tour, "time", monotonic=count(step=31).__next__),
        patch.object(tour, "RESULTS", {"checks": [], "facts": {}}),
    ):
        tour.the_dialogs(args, Path("Polyglotic"), Mock(), Mock())
        bus.Popen.call_args.kwargs["stdout"].close()
        # A successful driver alone cannot stand in for the portal call.
        assert tour.RESULTS["checks"][0]["ok"] is False

    command = bus.run.call_args.args[0]
    assert Path(command[1]).name == "linux_atspi_press.py"
    assert command[2:] == [
        "visible:Library",
        "visible:Export to Anki…",
        "visible:menu:Anki deck (.apkg)",
    ]
    assert (tmp_path / "dialogs/anki-export-press.txt").read_text() == (
        '{"pressed": "Anki deck (.apkg)"}\n'
    )


def test_portal_check_fails_without_the_expected_save_file_call() -> None:
    title = "Export an Anki deck"

    assert not tour.portal_save_file_called(f'string "{title}"', title)
    assert not tour.portal_save_file_called("member=SaveFile", title)
    assert tour.portal_save_file_called(f'member=SaveFile\nstring "{title}"', title)
