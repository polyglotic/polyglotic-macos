"""Keep audio session enumeration off the UI thread.

The first lookup can block while Windows discovers audio devices. The
picker and caption sources share the cached list, initially empty, and
receive updates through `found`. App names stay on this PC.

Defer the first scan until the first paint or the `FIRST_LOOK_MS` timeout
to avoid competing for the GIL during startup. Reuse the worker until
`stop` so it joins the Windows COM apartment only once.
"""

import contextlib
import logging
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from polyglotic_desktop.ports.capture import AppList, PlayingApp

log = logging.getLogger(__name__)

FIRST_LOOK_MS = 500
"""The first look starts this long after the first ask, unless `look` is
asked for sooner."""


class AppsWithSound(QObject):
    found = Signal()  # a look finished: `playing_apps` has its answer
    _looked = Signal(object)  # from the looking thread: a list of PlayingApp

    def __init__(self, apps: AppList, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._apps = apps
        self._last: list[PlayingApp] | None = None
        self._looking = False
        self.scan_failed = False
        self._looked.connect(self._take, Qt.ConnectionType.QueuedConnection)
        self._worker = ThreadPoolExecutor(1, thread_name_prefix="apps-with-sound")
        self._first = QTimer(self, singleShot=True, interval=FIRST_LOOK_MS)
        self._first.timeout.connect(self.look)

    def playing_apps(self) -> list[PlayingApp]:
        """The apps found last; none until the first look answers - which
        starts `FIRST_LOOK_MS` after the first ask at the latest (`found`
        when done)."""
        if self._last is None:
            if not self._looking and not self._first.isActive():
                self._first.start()
            return []
        return list(self._last)

    def look(self) -> None:
        """Looks again, on its thread; `found` when done. A look already
        under way answers this one too; after `stop`, nothing."""
        self._first.stop()
        if self._looking:
            return
        try:
            self._worker.submit(self._look)
        except RuntimeError:  # stopped: the app is closing
            return
        self._looking = True

    def stop(self) -> None:
        """No more looks; the thread ends once a look under way is done
        (tens of milliseconds at most)."""
        self._worker.shutdown(wait=True, cancel_futures=True)

    def _look(self) -> None:
        try:
            apps = self._apps.playing_apps()
        except Exception:
            log.exception("couldn't list the apps with sound")
            apps = None
        with contextlib.suppress(RuntimeError):  # this went (the app closing)
            self._looked.emit(apps)

    @Slot(object)
    def _take(self, apps: list[PlayingApp] | None) -> None:
        self._looking = False
        self.scan_failed = apps is None
        if apps is not None:
            self._last = apps
        self.found.emit()
