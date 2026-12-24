"""Measure private memory growth over an extra hour of synthetic captions after the
window and transcript histories fill. Exercise two sources and repeated lookups so the
Windows counters include both Python and Qt allocations (decision 0049)."""

import ctypes
import gc
import itertools
import sys
from collections.abc import Iterator
from dataclasses import replace

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import MemorySettingsStore, make_app
from tests.ui_next.made_up import OTHER_APP
from tools.recorded_captions import APP, recorded_captions

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
)
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main import (
    Interface,
    new_interface,
    wire_caption_windows,
    wire_transcripts,
)
from polyglotic_desktop.perf.budgets import MEMORY_HOUR
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.caption_window import Marked
from polyglotic_desktop.ui_next.render import caption_layout

PER_MINUTE = 16
"""Finished captions a minute, both apps together: what 223's hour of two
apps heard (953 in 60 minutes)."""
FILLED_MINUTES = 150
"""Minutes of captions before the hour judged: past each transcript's 1,000
lines listed (8 a minute each), so what's bounded is full."""


def private_mb() -> float:
    """This process's private memory (Windows' PrivateUsage), in MB."""
    if sys.platform != "win32":  # the test is Windows only; mypy checks the rest there
        raise NotImplementedError("Windows' process counters")
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (name, ctypes.c_size_t)
            for name in [
                "PeakWorkingSetSize",
                "WorkingSetSize",
                "QuotaPeakPagedPoolUsage",
                "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage",
                "QuotaNonPagedPoolUsage",
                "PagefileUsage",
                "PeakPagefileUsage",
                "PrivateUsage",
            ]
        ]

    kernel32 = ctypes.WinDLL("kernel32")
    psapi = ctypes.WinDLL("psapi")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    assert psapi.GetProcessMemoryInfo(
        kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
    )
    return int(counters.PrivateUsage) / 2**20


def _said_anew(clause: Clause, n: int) -> Clause:
    """`clause` as caption `n` says it: text of its own, as every caption's
    is - shared text would keep nothing (the word links stay where they
    were: the number goes at the end)."""
    return Clause(
        f"{clause.original}{n}",
        {language: f"{text}{n}" for language, text in clause.translations.items()},
        clause.links,
    )


class Evening:
    """Two apps captioned on the interface as `main` wires it."""

    KEYS = (("Discord.exe", APP), ("vlc.exe", OTHER_APP))

    def __init__(self, qapp: QApplication) -> None:
        self.qapp = qapp
        store = MemorySettingsStore({"learning": "zh"})
        self.desktop: DesktopApp = make_app(store, tools=True)
        self.interface: Interface = new_interface(
            self.desktop, store, self.desktop.tools, per_app=True
        )
        wire_caption_windows(self.interface.windows, self.desktop, lambda: None)
        wire_transcripts(self.interface.transcripts, self.desktop)
        self.interface.windows.set_captioned(list(self.KEYS))
        self.interface.transcripts.follow()
        for key, _ in self.KEYS:
            self.interface.transcripts.show(key)
        qapp.processEvents()
        pool = [u for _, u in recorded_captions() if u.kind is CaptionKind.FINISHED]
        self._said = itertools.cycle(pool)
        self._serial = itertools.count()

    def minutes(self, count: int) -> None:
        for _ in range(count):
            for _ in range(PER_MINUTE):
                self._caption()
            self._look_up()

    def _caption(self) -> None:
        n = next(self._serial)
        said: CaptionUpdate = next(self._said)
        heard = replace(
            said,
            caption_id=CaptionId(f"evening-{n}"),
            source_id=self.KEYS[n % 2][1],
            clauses=tuple(_said_anew(clause, n) for clause in said.clauses),
            replaces=(),
        )
        for _ in range(2):  # live updates first, as the timing rules send them
            self.desktop.feed.worker_ingress(replace(heard, kind=CaptionKind.LIVE))
            self.qapp.processEvents()
        self.desktop.feed.worker_ingress(heard)
        self.qapp.processEvents()

    def _look_up(self) -> None:
        """A lookup pinned on the newest line's first characters, then closed."""
        windows = self.interface.windows
        shown, card = windows.windows.get("Discord.exe"), windows.card
        if shown is None or card is None or not shown.canvas.placed:
            return
        line, laid, _ = shown.canvas.placed[-1]
        row = laid.rows[0]
        wanted = shown.word_at(
            Marked(line.key, row.index, 0, min(2, len(row.row.text)))
        )
        if wanted is not None:
            card.pin(wanted)
            self.qapp.processEvents()
            card.close_card()

    def close(self) -> None:
        self.interface.close()
        self.desktop.close()


@pytest.fixture
def evening(qapp: QApplication) -> Iterator[Evening]:
    found = Evening(qapp)
    yield found
    found.close()


@pytest.mark.windows_only  # Windows' process counters
def test_an_hour_of_captions_once_full_keeps_little(evening: Evening) -> None:
    """Measure steady-state growth only after all bounded histories have filled."""
    evening.minutes(FILLED_MINUTES)
    gc.collect()
    before = private_mb()
    evening.minutes(60)
    gc.collect()
    grown = private_mb() - before
    lines = {
        key: len(shown.transcript.lines)
        for key, shown in evening.interface.transcripts.shown.items()
    }
    assert grown <= MEMORY_HOUR.mb, (
        f"{grown:.1f} MB more after an hour of captions (budget {MEMORY_HOUR.mb} MB;"
        f" transcripts listing {lines})"
    )


def test_chinese_evening_does_not_run_japanese_romanisation(
    evening: Evening, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Japanese's converter stays out of the common Chinese caption path.

    The Windows memory workload learns Chinese. Calling the converter there
    would make temporary strings for every reading even though they can never
    be displayed, magnifying allocator high-water variation over an evening.
    """
    calls = 0

    def counted(kana: str) -> str:
        nonlocal calls
        calls += 1
        return kana

    monkeypatch.setattr(caption_layout, "romaji", counted)
    evening.minutes(1)

    assert calls == 0
