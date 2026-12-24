"""Problem reports waiting to be sent: one file each, in the data folder's `problem-reports` folder.

`ProblemReportFolder` implements `WaitingProblemReports`. Each report is
kept as the request body it will be sent as (protocol.md, Problem
reports), written whole - to a temporary name, then renamed - so a crash
or a closed app loses nothing; it's deleted once the server has it. At
most `KEEP` wait - each can be a few MB of audio - and past that the
oldest go.

They hold what the tester sent: their words, the log, and the captions and
audio they left ticked - in the user's own data folder, like their
settings; deleting `%APPDATA%\\Polyglotic` deletes them, and so do signing
out and deleting listening data.
"""

import logging
from collections.abc import Sequence

from polyglotic_desktop.adapters.feedback_files import ReportFolder

KEEP = 5
log = logging.getLogger(__name__)


class ProblemReportFolder(ReportFolder):
    KEEP = KEEP
    LABEL = "problem report"

    def add(self, report_id: str, body: bytes) -> None:
        self._write(report_id, body)

    def waiting(self) -> Sequence[tuple[str, bytes]]:
        found = []
        for path in self._files():
            try:
                found.append((path.stem, path.read_bytes()))
            except OSError as e:
                log.warning(
                    "a waiting problem report couldn't be read (%s)", type(e).__name__
                )
        return found
