"""Load verified dictionary packs, their riders, and caption fonts for the app."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.adapters import japanese_dictionary
from polyglotic_desktop.adapters.japanese_split import JapaneseSplit
from polyglotic_desktop.adapters.meanings_file import MeaningsShelf
from polyglotic_desktop.adapters.spaced_split import SpacedSplit
from polyglotic_desktop.adapters.sqlite_dictionary import (
    DictionaryDamaged,
    DictionaryFormatError,
    SqliteDictionary,
)
from polyglotic_desktop.core.learning.languages import Tier, tier_of
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.lexicon.pack_download import (
    BUILT_IN_FIRST_RETRIES_MIN,
    PackProgress,
    Problem,
)
from polyglotic_desktop.core.lexicon.pack_download import Step as PackStep
from polyglotic_desktop.core.lexicon.packs import (
    BuiltIn,
    InstalledPack,
    PackOffer,
    Reader,
    Rider,
    best_offer,
    needs_meanings_rider,
    needs_newer_app,
    riders_wanted,
    update_for,
)
from polyglotic_desktop.core.lexicon.vietnamese import VietnameseSplit
from polyglotic_desktop.core.releases.identity import current
from polyglotic_desktop.core.shared import language_rules
from polyglotic_desktop.perf.turns import short_turns
from polyglotic_desktop.ports.word_split import WordSplit
from polyglotic_desktop.ui_next import caption_faces, fonts
from polyglotic_desktop.ui_next.pack_row import failed_notice, ready_notice
from polyglotic_desktop.ui_next.views.learning import InstalledPackLine, PackLine

if TYPE_CHECKING:
    from polyglotic_desktop.adapters.audio_file import SqliteAudio
    from polyglotic_desktop.adapters.pack_downloads import PackDeliveries, PackFolder
    from polyglotic_desktop.platform.recorded_voices import Recordings

log = logging.getLogger("polyglotic_desktop.main")

PACKS = current().packs
"""Where the dictionary packs' signed list and files are (decision 0122):
the update storage, under `packs/`. `--packs-from` overrides it to try a
stand-in on this PC, checked against `--packs-key` as well as `PACKS_KEYS`."""

_READ_OR_NONE = (None, Problem.NOT_OFFERED)
"""A refresh's outcomes that say whether a pack can be had: the list read,
or none published."""
LIST_AGAIN_SEC = 600.0
"""Learning asks for the list again at most this often once it has one (a
download asks for it every time)."""
LIST_OLD_AFTER_SEC = 3600.0
"""A list read this long ago - or kept from an earlier run - is checked
again when Learning opens (`PackDelivery.learning_opened`; polyglotic-hq
425: preview 2's Learning said "No dictionary yet" for two minutes from
the list an earlier version had kept)."""
PACK_OLD_CLOSED_AFTER_MS = 2000
"""A replaced pack's file is closed this long after the new one is in: a
lookup under way on another thread finishes on it first."""

FONT_DOWNLOAD = "font:"
"""A caption face's download's name among the downloads: `font:<pack>`."""


def open_pack(
    path: Path, language: str, *, traditional_glosses: bool = False
) -> tuple[BasicDictionary, SqliteDictionary]:
    """A pack file as its language's basic dictionary, with its word split -
    and its file, for closing."""
    file = SqliteDictionary(path, traditional_glosses=traditional_glosses)
    # imported here: a pack opens after the first paint (400)
    from polyglotic_desktop.core.lexicon.han import HanSplit
    from polyglotic_desktop.core.lexicon.thai import ThaiSplit

    sudachi = path.parent / japanese_dictionary.RIDER.file
    kinds = language_rules.Split
    kind = language_rules.rules(language).split
    if kind is kinds.JAPANESE and not sudachi.is_file():
        # A pack may predate the separately delivered Sudachi dictionary.
        # Keep it open for exact lookups, captions and translation while the
        # rider is fetched instead of letting Sudachi fail on its first use.
        split: WordSplit = SpacedSplit(language, simplemma=False)
    else:
        engines: dict[language_rules.Split, Callable[[], WordSplit]] = {
            kinds.JAPANESE: lambda: JapaneseSplit(sudachi),
            kinds.VIETNAMESE: lambda: VietnameseSplit(file),
            kinds.THAI: lambda: ThaiSplit(file),
            kinds.HAN: lambda: HanSplit(file),
        }
        split = engines.get(kind, lambda: SpacedSplit(language))()
    return BasicDictionary(file, split, language), file


class PackDelivery(QObject):
    """Dictionary packs onto this PC and into the lookups (decision 0122):
    the downloads' steps moved from their thread to this one, Learning's
    rows kept current, each pack opened as it arrives - no restart - and
    the one it replaces closed, then deleted.

    `basic` is the lookups' own: every learner's tools read it (`LearningTools.basic`),
    so a pack put in it is looked up from the next hover."""

    _progress = Signal(object)  # a PackProgress, from the downloads' thread
    _installed = Signal(object, object)  # a PackOffer and its path, from there
    _listed = Signal(object, object)  # the offers (or None) and why, from there
    _rider = Signal(object, object, object)  # a pack's offer, its rider, its path
    _font_progress = Signal(object)
    _warmed = Signal(object)  # a pack's dictionary, its split read, from its thread
    changed = Signal()
    """Learning's cards change: a pack in or out, or the list arrived."""
    readied = Signal(str)
    """A language pack's word split has read its data (`ready`)."""
    line_changed = Signal(str)
    """A language's pack line changed: its row only (`line`)."""
    notice = Signal(str)
    """Home's notice, once (the learner isn't on Learning)."""

    def __init__(
        self,
        folder: Path,
        basic: dict[str, BasicDictionary],
        meanings: str,
        reader: Reader,
        address: str = PACKS,
        keys: Sequence[str] = current().feed_keys,
        metered: Callable[[], bool] = lambda: False,
        also: Sequence[Path] = (),
        open_url: Any = None,
        parent: QObject | None = None,
        recordings: Recordings | None = None,
        built_in: Mapping[str, str] | None = None,
        built_in_folder: Path | None = None,
        learning: Callable[[], Collection[str]] = tuple,
        explained: MeaningsShelf | None = None,
        explained_in: str | None = None,
        traditional_japanese_glosses: bool = False,
        schedule_after: Callable[[float, Callable[[], None]], None] | None = None,
        font_folder: Path | None = None,
        font_reader: Reader | None = None,
    ) -> None:
        """`built_in`: each language whose dictionary is built into the
        app, and its name (`{"zh": "cedict"}`), in `built_in_folder`: its
        riders come as riders of their own (decision 0197), for a language
        `learning` names (the languages learned now). `explained_in`: the
        learner's language (`meanings_wanted`), whose meanings files are
        fetched with each dictionary and put on `explained`, which the
        dictionaries read them through (decision 0234)."""
        super().__init__(parent)
        self.explained = explained if explained is not None else MeaningsShelf()
        self.explained_in = explained_in
        self.traditional_japanese_glosses = traditional_japanese_glosses
        self.recordings = recordings
        """Where each open pack's recorded words go, for the speaker."""
        self.built_in = dict(built_in or {})
        self._built_in_folder = built_in_folder
        self._learning = learning
        self._schedule_after = schedule_after or (
            lambda seconds, callback: QTimer.singleShot(round(seconds * 1000), callback)
        )
        self._built_in_fetching: set[str] = set()
        self._built_in_retry_at: dict[str, int] = {}
        self._built_in_retry_pending: set[str] = set()
        self._recorded: dict[str, SqliteAudio] = {}  # each pack's audio file
        self.folder_path = folder
        # A carried pack is a fallback, not an undeletable second copy.  A
        # marker in the learner's pack folder remembers that they removed it;
        # app updates may replace the read-only installer folder, but must not
        # silently opt them back in (project 1127).
        removed_bundles = folder / ".removed-bundled-packs"
        try:
            removed = set(removed_bundles.read_text(encoding="utf-8").splitlines())
        except FileNotFoundError:
            removed = set()
        self._removed_bundles_path = removed_bundles
        self._removed_bundles = removed
        self.also = tuple(also)
        self.basic = basic
        self.meanings = meanings
        self.reader = reader
        self._address = address
        self._keys = tuple(keys)
        self._metered = metered
        self._open_url = open_url
        self.deliveries: PackDeliveries | None = None
        self.font_deliveries: PackDeliveries | None = None
        self.font_folder = font_folder
        self.font_reader = font_reader
        self._fonts_asked: set[str] = set()
        self._fonts_waiting: list[tuple[str, bool, bool]] = []
        self.progress: dict[str, PackProgress] = {}
        self.here: dict[str, tuple[InstalledPack, Path]] = {}
        """The packs open for lookups, by language."""
        self._files: dict[str, SqliteDictionary] = {}  # each one's file, to close
        self._closing: set[Any] = set()  # replaced files waiting for their close timer
        self.ready: set[str] = set()
        """The packs open whose word split has read its data, by language
        (`readied`). A pack learner's learning data opens only then
        (polyglotic-hq 436): the read - simplemma's Spanish about 0.4 s of
        Python on its thread - beside that opening's work on this thread
        took turns at the interpreter with it, and the interface froze
        0.4-0.7 s."""
        self.offers: tuple[PackOffer, ...] | None = None
        self.list_problem: Problem | None = None
        """Why the last refresh couldn't read the list (None: it did, or none
        was tried): `NOT_OFFERED`, none published (a 404) - no dictionary is
        ready, whatever list is kept; anything else, it couldn't be checked
        (polyglotic-hq 330)."""
        self._list_asked = -LIST_AGAIN_SEC  # when Learning last asked for the list
        self._list_read: float | None = None
        """When this run last read the list (None: not yet - the one held, if
        any, was kept by an earlier run)."""
        self.list_checking = False
        """The list held is being checked again, for Learning (425): until
        the answer, no line says no dictionary can be had from it."""
        self.on_learning: Callable[[], bool] = lambda: False
        """Whether the learner is looking at Learning (`main`): no notice then."""
        self._asked: set[str] = set()  # downloads the learner asked for, this run
        self._warm_lock = threading.Lock()
        self._to_warm: list[BasicDictionary] = []  # packs whose split reads next
        self._warmer: threading.Thread | None = None  # the thread reading them
        self._progress.connect(self._step)
        self._installed.connect(self._in)
        self._listed.connect(self._list)
        self._rider.connect(self._rider_in)
        self._warmed.connect(self._ready)
        self._font_progress.connect(self._font_step)

    # -- the start --------------------------------------------------------------

    def _signed_worker(
        self,
        folder: PackFolder,
        reader: Reader,
        progress: Callable[[PackProgress], None],
        installed: Callable[..., None],
        listed: Callable[..., None],
        rider: Callable[..., None] = lambda _offer, _rider, _path: None,
        *,
        explained_in: str | None = None,
        list_through_opener: bool = False,
    ) -> PackDeliveries:
        """Build either signed delivery lane, varying only its list route."""
        from polyglotic_desktop.adapters.pack_downloads import PackDeliveries
        from polyglotic_desktop.adapters.pack_list import PackList
        from polyglotic_desktop.adapters.signed_feed import fetch, public_keys

        get = (lambda url: fetch(url, self._open_url)) if list_through_opener else None
        packs = PackList(
            self._address,
            public_keys(self._keys),
            folder.folder / "list",
            **({"get": get} if get is not None else {}),
        )
        return PackDeliveries(
            packs,
            folder,
            reader,
            progress,
            installed,
            listed,
            rider,
            metered=self._metered,
            open_url=self._open_url,
            explained_in=explained_in,
        )

    def start(self, dictionaries_started: Callable[[], None] = lambda: None) -> None:
        """After the first paint: the packs on this PC opened for lookups,
        older versions left by an update deleted, and the downloads' thread
        started (the list fetched if a learned language needs it)."""
        from polyglotic_desktop.adapters.pack_downloads import PackFolder

        folder = PackFolder(self.folder_path, self.also)
        installed, outdated = folder.inventory()
        chosen: dict[str, tuple[InstalledPack, Path]] = {}
        for (language, meanings), (pack, path) in sorted(installed.items()):
            if path.parent != self.folder_path and language in self._removed_bundles:
                continue
            held = chosen.get(language)
            if held is not None and held[0].meanings == self.meanings:
                continue  # the learner's meanings first, else English
            if meanings != self.meanings and meanings != "en":
                continue
            chosen[language] = (pack, path)
        for pack, path in chosen.values():
            self._open(pack, path)
        removed = folder.remove(outdated)
        if removed:
            log.info("dictionary packs: %d bytes of older versions deleted", removed)
        for language, dictionary in self.built_in.items():  # a built-in's riders
            self.record(language)
            self.explain(dictionary)
        self.deliveries = self._signed_worker(
            folder,
            self.reader,
            self._progress.emit,
            self._installed.emit,
            self._listed.emit,
            self._rider.emit,
            explained_in=self.explained_in,
            list_through_opener=True,
        )
        self.offers = self.deliveries.offers
        log.info(
            "dictionary packs: %s open; list %s",
            ", ".join(
                f"{l}/{p.meanings} {p.version}"
                for l, (p, _) in sorted(self.here.items())
            )
            or "none",
            "kept" if self.offers is not None else "not fetched yet",
        )
        if self.on_learning():  # Learning was open before the packs were
            self.learning_opened()
        dictionaries_started()
        self._start_fonts()

    def _start_fonts(self) -> None:
        """Start the independent caption-face lane after dictionaries are visible."""
        if self.font_folder is None or self.font_reader is None:
            return
        from polyglotic_desktop.adapters.pack_downloads import PackFolder

        folder = PackFolder(self.font_folder)
        folder.remove(folder.outdated_riders())
        self.font_deliveries = self._signed_worker(
            folder,
            self.font_reader,
            self._font_progress.emit,
            lambda _offer, _path: None,
            lambda _offers, _problem: None,
        )
        waiting, self._fonts_waiting = self._fonts_waiting, []
        for pack, anyway, quietly in waiting:
            self.want_font(pack, anyway, quietly)

    def fonts_here(self) -> frozenset[str]:
        """The packs whose caption faces are on this PC."""
        if self.font_folder is None or not self.font_folder.is_dir():
            return frozenset()
        return frozenset(
            path.name.split("-")[0]
            for path in self.font_folder.iterdir()
            if path.suffix in caption_faces.DOWNLOADED_SUFFIXES
        )

    def want_font(self, pack: str, anyway: bool = False, quietly: bool = False) -> None:
        """Download `pack`'s face, retaining requests made before startup."""
        if pack not in fonts.BY_PACK:
            return
        if self.font_deliveries is None:
            self._fonts_waiting.append((pack, anyway, quietly))
            return
        self.font_deliveries.want(
            FONT_DOWNLOAD + pack, "", metered_ok=anyway, update=quietly, font=pack
        )

    def follow_fonts(
        self, codes: Sequence[str], chosen: Mapping[str, str] | None = None
    ) -> None:
        """Fetch missing default and chosen faces for captioned languages."""
        here = self.fonts_here()
        for code in codes:
            for family in (
                fonts.DEFAULTS.get(fonts.script(code), ""),
                (chosen or {}).get(code, ""),
            ):
                face = fonts.FACES.get(family)
                if (
                    face is None
                    or not face.pack
                    or face.pack in here | self._fonts_asked
                ):
                    continue
                self._fonts_asked.add(face.pack)
                self.want_font(face.pack, quietly=True)

    @Slot(object)
    def _font_step(self, progress: PackProgress) -> None:
        if self.font_folder is None or progress.step is not PackStep.DONE:
            return
        pack = progress.language.removeprefix(FONT_DOWNLOAD)
        arrived = sorted(
            path
            for path in self.font_folder.glob(f"{pack}-*")
            if path.suffix in caption_faces.DOWNLOADED_SUFFIXES
        )
        families = caption_faces.add(arrived)
        log.info("caption face %s: in, %d files (%s)", pack, len(arrived), families)
        for widget in QApplication.topLevelWidgets():
            widget.update()

    def wanted_list(self, codes: Sequence[str]) -> None:
        """Learning shows `codes`' cards: fetch the list if one of them is a
        basic language without its pack (its size is said)."""
        now = time.monotonic()
        recent = self.offers is not None and now - self._list_asked < LIST_AGAIN_SEC
        if not recent and any(
            c not in self.here and tier_of(c) is Tier.BASIC for c in codes
        ):
            self._refresh_list(now)  # Learning shows often; the list changes rarely

    def learning_opened(self) -> None:
        """Learning (with "Learn another language") came into view: a list
        kept from an earlier run, or read over an hour ago, is checked again
        now - not only at the two-minute check - and its lines say it's
        checking until the answer (polyglotic-hq 425). Once in a while at
        most (`LIST_AGAIN_SEC`): a list that couldn't be read is said as
        before, and asked for again on a later visit."""
        now = time.monotonic()
        if now - self._list_asked >= LIST_AGAIN_SEC and self._list_old():
            self._refresh_list(now, opened=True)

    def _refresh_list(self, now: float, *, opened: bool = False) -> None:
        if self.deliveries is None or self.list_checking:
            return
        self._list_asked = now
        self.list_checking = True
        if opened:
            self.changed.emit()  # "checking", not a no from the old list
        self.deliveries.refresh()

    def _list_old(self) -> bool:
        """The list held (if any) wasn't read in this run, or was read over
        `LIST_OLD_AFTER_SEC` ago."""
        read = self._list_read
        return read is None or time.monotonic() - read >= LIST_OLD_AFTER_SEC

    def check_updates(self) -> None:
        """A newer version of each pack on this PC, fetched quietly - only on
        a connection Windows doesn't call metered; on one, Learning offers
        Update (decision 0122)."""
        if self.deliveries is None:
            return
        for language, (pack, _) in sorted(self.here.items()):
            self.deliveries.want(language, pack.meanings, update=True)
        self.check_built_in()

    def check_built_in(self, *, retry: str | None = None) -> None:
        """The recorded words of each built-in dictionary learned now
        (decision 0197), fetched quietly if the list has newer ones than
        this PC: as a pack's update, never on a metered connection.
        A retry asks for the named built-in only, once its backoff is over."""
        if self.deliveries is None:
            return
        learned = set(self._learning())
        for language, dictionary in sorted(self.built_in.items()):
            if language in learned and (retry is None or retry == language):
                if retry is not None or self._recorded_size(language) == 0:
                    self._built_in_fetching.add(language)
                self.deliveries.want(language, "", built_in=dictionary)

    def _retry_built_in(self, language: str) -> None:
        """Try initial built-in riders again at each short backoff."""
        if language in self._built_in_retry_pending:
            return
        at = self._built_in_retry_at.get(language, 0)
        if at >= len(BUILT_IN_FIRST_RETRIES_MIN):
            return
        self._built_in_retry_at[language] = at + 1
        self._built_in_retry_pending.add(language)

        def retry() -> None:
            if language not in self._built_in_retry_pending:
                return
            self._built_in_retry_pending.discard(language)
            self.check_built_in(retry=language)

        self._schedule_after(BUILT_IN_FIRST_RETRIES_MIN[at].value * 60.0, retry)

    # -- what Learning shows ------------------------------------------------------

    def line(self, code: str) -> PackLine:
        here = self.here.get(code)
        if here is None and code == "ja" and "japanese" not in self.reader.splits:
            return PackLine(
                progress=PackProgress(
                    code, PackStep.LIST, problem=Problem.SPLIT_UNAVAILABLE
                )
            )
        installed = here[0] if here is not None else None
        recorded = self._recorded.get(code)
        none_published = self.list_problem is Problem.NOT_OFFERED  # a 404 (330)
        checking = self.list_checking and self._list_old()  # kept, or old (425)
        offers = None if none_published else self.offers  # what can be had now
        offer = (
            best_offer(offers, code, self.meanings, self.reader)
            if offers is not None
            else None
        )
        update = (
            update_for(installed, offers, self.reader)
            if installed is not None and offers is not None
            else None
        )
        current = (
            installed is not None
            and offer is not None
            and self.list_problem is None
            and not self._list_old()
            and (installed.dictionary, installed.meanings, installed.version)
            == (offer.dictionary, offer.meanings, offer.version)
        )
        progress = self.progress.get(code)
        if progress is not None and progress.update and progress.problem is None:
            progress = None  # quiet, until it's in
        newer_app = (
            offers is not None
            and here is None
            and needs_newer_app(offers, code, self.meanings, self.reader)
        )
        absent = here is None and offer is None and not newer_app
        audio = (
            [r for r in riders_wanted(offer, self.reader) if r.kind == "audio"]
            if offer is not None
            else []
        )
        return PackLine(
            size=offer.gz_size if offer is not None else 0,  # what comes down
            # and then its recorded words, if this app plays them (0192)
            recorded_offered=sum(rider.gz_size for rider in audio),
            recorded_generated=(
                any(rider.generated for rider in audio)
                if offer is not None
                else recorded is not None and recorded.info.get("generated") != "false"
            ),
            installed_version=installed.version if installed is not None else "",
            installed_size=installed.size if installed is not None else 0,
            up_to_date=current,
            progress=progress,
            newer_app=newer_app,
            update_size=update.gz_size if update is not None and self._metered() else 0,
            credits=self._credits(recorded, offer),
            recorded_size=recorded.size if recorded is not None else 0,
            # no list held, and the last try couldn't read one: unknown
            unlisted=(
                self.offers is None
                and self.list_problem not in _READ_OR_NONE
                and not checking
            ),
            # the list held has nothing for it, or none is published: no
            # dictionary yet (330) - unless that list is being checked (425)
            not_offered=(offers is not None or none_published)
            and absent
            and not checking,
            checking=checking and absent,
        )

    def installed_lines(self) -> list[InstalledPackLine]:
        return [
            # its recorded words go with it (decision 0192): their space too
            InstalledPackLine(code, pack.version, pack.size + self._recorded_size(code))
            for code, (pack, path) in sorted(self.here.items())
            if path.parent == self.folder_path  # the installer's own can't go
        ]

    # -- what's asked ---------------------------------------------------------------

    def asked(self, code: str, action: str) -> None:
        """Learning's buttons: `download`, `retry`, `anyway`, `update`,
        `cancel`, `remove`."""
        if self.deliveries is None:
            return
        log.info("dictionary pack %s: %s asked", code, action)
        if action == "cancel":
            self.deliveries.cancel(code)
        elif action == "remove":
            self.remove(code)
        else:
            self._asked.add(code)
            self.deliveries.want(
                code, self.meanings, metered_ok=action in ("anyway", "update")
            )

    def remove(self, code: str) -> None:
        """Its pack out of the lookups, closed, and deleted from this PC - one
        the learner downloaded; the installer's own stays (decision 0124)."""
        if code in self.here and self.here[code][1].parent != self.folder_path:
            self._removed_bundles.add(code)
            self._removed_bundles_path.parent.mkdir(parents=True, exist_ok=True)
            self._removed_bundles_path.write_text(
                "".join(f"{language}\n" for language in sorted(self._removed_bundles)),
                encoding="utf-8",
            )
        held = self.here.pop(code, None)
        self.basic.pop(code, None)
        self.ready.discard(code)
        if (file := self._files.pop(code, None)) is not None:
            file.close()
        if self.recordings is not None:  # the speaker's first, then the file
            self.recordings.use(code, "", "", None)
        if (recorded := self._recorded.pop(code, None)) is not None:
            recorded.close()
        if held is not None and self.deliveries is not None:
            folder = self.deliveries.folder
            paths = [held[1], *folder.riders(held[0].dictionary)]
            if language_rules.rules(code).split is language_rules.Split.JAPANESE:
                paths.append(folder.folder / japanese_dictionary.RIDER.file)
            freed = folder.remove(paths)
            log.info("dictionary pack %s: removed, %d bytes freed", code, freed)
        self.progress.pop(code, None)
        self.changed.emit()

    # -- from the downloads' thread, on this one --------------------------------

    @Slot(object)
    def _step(self, progress: PackProgress) -> None:
        code = progress.language
        if code in self._built_in_fetching:
            if progress.step is PackStep.DONE:
                self._built_in_fetching.discard(code)
                self._built_in_retry_at.pop(code, None)
                self._built_in_retry_pending.discard(code)
            elif progress.step is not PackStep.CANCELLED and progress.stopped:
                self._built_in_fetching.discard(code)
                self._retry_built_in(code)
        if progress.step is PackStep.CANCELLED:
            self.progress.pop(code, None)
        else:
            self.progress[code] = progress
        self.line_changed.emit(code)
        if progress.stopped and not progress.update:
            self._tell(failed_notice(code))

    @Slot(object, object)
    def _in(self, offer: PackOffer, path: Path) -> None:
        """A pack in: opened, put in the lookups in place of any older one
        (closed a little later, then deleted)."""
        from polyglotic_desktop.adapters.pack_downloads import PackFolder

        old = self.here.get(offer.language)
        try:
            pack = InstalledPack(
                offer.language,
                offer.meanings,
                offer.dictionary,
                offer.version,
                path.name,
                offer.size,
            )
            self._open(pack, path)
        except (DictionaryFormatError, DictionaryDamaged, OSError) as e:
            log.warning(
                "dictionary pack %s: not opened: %s", offer.language, type(e).__name__
            )
            return
        self.progress.pop(offer.language, None)
        if old is not None and old[1] != path:
            replaced = old[1]
            log.info(
                "dictionary pack %s: %s replaces %s",
                offer.language,
                offer.version,
                old[0].version,
            )

            QTimer.singleShot(
                PACK_OLD_CLOSED_AFTER_MS + 500,
                lambda: PackFolder(self.folder_path).remove([replaced]),
            )
        self.changed.emit()
        if offer.language in self._asked:
            self._asked.discard(offer.language)
            self._tell(ready_notice(offer.language))

    @Slot(object, object)
    def _list(
        self, offers: tuple[PackOffer, ...] | None, problem: Problem | None
    ) -> None:
        """The list as the downloads' thread found it (the one kept if it
        couldn't be read, None if none is), and why it couldn't: Learning
        then says so rather than "checking" for good - and none published
        (a 404) as no dictionary to download yet (330)."""
        became_current = problem is None and self._list_old()
        if problem is None:
            self._list_read = time.monotonic()
        was_checking, self.list_checking = self.list_checking, False
        if (
            became_current
            or was_checking
            or offers != self.offers
            or problem != self.list_problem
        ):
            self.offers, self.list_problem = offers or self.offers, problem
            self.changed.emit()

    def _open(self, pack: InstalledPack, path: Path) -> None:
        dictionary, file = open_pack(
            path,
            pack.language,
            traditional_glosses=(
                self.traditional_japanese_glosses
                and pack.language == "ja"
                and pack.meanings == "zh"
            ),
        )
        old = self._files.get(pack.language)
        self.basic[pack.language] = dictionary
        self._files[pack.language] = file
        self.here[pack.language] = (pack, path)
        dictionary.explain_in(self.explained.view(pack.dictionary))
        self.explain(pack.dictionary, pack.meanings)
        if old is not None:  # a lookup on another thread finishes on it first
            self._close_later(old)
        self.record(pack.language)
        self.ready.discard(pack.language)  # this one's split hasn't read yet
        self._warm(dictionary)

    def _warm(self, dictionary: BasicDictionary) -> None:
        """Its word split reads its data, off this thread: on one thread for
        every pack, one after another - each in short turns at the
        interpreter (decision 0207), which many reading at once would spend
        on handing it round (polyglotic-hq 436: 50 packs, 12 s became 100)."""
        with self._warm_lock:
            self._to_warm.append(dictionary)
            if self._warmer is not None:
                return  # it reads this one after those before it
            self._warmer = threading.Thread(
                target=self._warm_each, name="pack warm", daemon=True
            )
            self._warmer.start()

    def _warm_each(self) -> None:
        while True:
            with self._warm_lock:
                if not self._to_warm:
                    self._warmer = None
                    return
                dictionary = self._to_warm.pop(0)
            try:
                with short_turns():  # the interface's turns kept short (436)
                    dictionary.words("a")
            except Exception as e:  # noqa: BLE001 - the next pack still reads
                log.warning(
                    "a pack's word split couldn't read: %s", type(e).__name__
                )  # type only
            finally:  # failed too: its learner isn't left waiting
                self._warmed.emit(dictionary)

    @Slot(object)
    def _ready(self, dictionary: BasicDictionary) -> None:
        """A pack's word split has read its data: `ready`, if it's still
        the one open for its language."""
        language = next((c for c, d in self.basic.items() if d is dictionary), None)
        if language is not None and language not in self.ready:
            self.ready.add(language)
            self.readied.emit(language)

    @Slot(object, object, object)
    def _rider_in(self, offer: PackOffer | BuiltIn, rider: Rider, path: Path) -> None:
        """A pack's recordings arrived: said from the next click on the
        card's speaker; or its meanings in the learner's language: shown
        from the next lookup (decision 0234). The file they replace is
        deleted once it's closed."""
        if rider.kind == "meanings":
            own = offer.meanings if isinstance(offer, PackOffer) else None
            self.explain(offer.dictionary, own)
        else:
            self.record(offer.language)
            self.changed.emit()  # Learning says the pack's words are recorded
        if self.deliveries is not None:
            folder = self.deliveries.folder
            QTimer.singleShot(
                2 * PACK_OLD_CLOSED_AFTER_MS,
                lambda: folder.remove(folder.outdated_riders()),
            )

    def _recorded_size(self, code: str) -> int:
        recorded = self._recorded.get(code)
        return recorded.size if recorded is not None else 0

    def _credits(
        self, recorded: SqliteAudio | None, offer: PackOffer | None = None
    ) -> str:
        """The pack's credits from the list, and its recorded words' from
        their file: who said them, under what licence (SIWIS's CC BY asks
        for its authors and licence where French is heard)."""
        lines = [offer.credits] if offer is not None and offer.credits else []
        if recorded is not None:
            said = (recorded.info.get("voice", ""), recorded.info.get("licence", ""))
            lines.append("; ".join(part for part in said if part))
        return "\n".join(line for line in lines if line)

    def recorded_line(self, code: str) -> tuple[int, str]:
        """A built-in dictionary's recorded words on this PC, as its card
        says them: the file's size (0: none), and who said them."""
        if code not in self.built_in:
            return 0, ""
        recorded = self._recorded.get(code)
        return recorded.size if recorded is not None else 0, self._credits(recorded)

    def record(self, language: str) -> None:
        """`language`'s recorded words from its open pack's audio file - or
        its built-in dictionary's (decision 0197) - if one is on this PC
        (decision 0133), given to the speaker: asked as the pack opens (at
        the start, for a built-in one), and again when an audio file
        arrives."""
        from polyglotic_desktop.adapters.audio_file import audio_beside

        held = self.here.get(language)
        dictionary = held[0].dictionary if held else self.built_in.get(language)
        if dictionary is None or self.recordings is None:
            return
        folders = (self.folder_path, *self.also)
        if held is None and self._built_in_folder is not None:
            folders += (self._built_in_folder,)  # one the installer brought
        found = audio_beside(folders, dictionary)
        old = self._recorded.pop(language, None)
        if found is None:
            self.recordings.use(language, "", "", None)
        else:
            self._recorded[language] = found
            self.recordings.use(
                language,
                found.info.get("voice_language", language),
                found.info.get("voice", "Polyglotic"),
                found,
            )
            log.info(
                "dictionary pack %s: %s words recorded",
                language,
                found.info.get("words", "?"),
            )
        if old is not None:  # a closure, as a replaced pack's file (441)
            self._close_later(old)

    def explain(self, dictionary: str, own: str | None = None) -> None:
        """`dictionary`'s meanings file in the learner's language, if one is
        on this PC (decision 0234), put on the shelf its dictionary reads
        through - as a pack opens (at the start, for a built-in one), and
        again when a meanings file arrives. JMdict may use Chinese drafts
        for English fallbacks in its Chinese pack."""
        from polyglotic_desktop.adapters.meanings_file import (
            ConvertedMeanings,
            meanings_beside,
        )

        wanted = self.explained_in
        folders = (self.folder_path, *self.also)
        if self._built_in_folder is not None:
            folders += (self._built_in_folder,)  # one the installer brought
        found: Any = (
            meanings_beside(folders, dictionary, wanted)
            if wanted and needs_meanings_rider(dictionary, own, wanted)
            else None
        )
        # The two approved Japanese -> Chinese riders cover one another when
        # a release has only one. Conversion uses the same bundled OpenCC
        # table as captions (project 897); no other pair gains a fallback.
        if found is None and dictionary == "jmdict" and wanted in {"zh", "zh_TW"}:
            other = "zh" if wanted == "zh_TW" else "zh_TW"
            source = meanings_beside(folders, dictionary, other)
            if source is not None:
                from polyglotic_desktop.adapters.traditional_table import read_table
                from polyglotic_desktop.core.lexicon.traditional import (
                    TraditionalChinese,
                )

                traditional = TraditionalChinese(read_table())
                if wanted == "zh_TW":
                    convert = traditional.convert
                else:
                    simplified_of = traditional.simplified_of()
                    convert = lambda text: "".join(
                        simplified_of.get(c, c) for c in text
                    )
                found = ConvertedMeanings(source, convert)
        old = self.explained.put(dictionary, found)
        if found is not None:
            log.info(
                "dictionary %s: meanings in %s (%s entries)",
                dictionary,
                wanted,
                found.info.get("entries", "?"),
            )
        if old is not None:  # a closure, as a replaced pack's file (441)
            self._close_later(old)

    def _tell(self, text: str) -> None:
        if not self.on_learning():
            self.notice.emit(text)

    def _close_later(self, old: Any) -> None:
        """Close a replaced file once in-flight reads finish, or on `close`."""
        self._closing.add(old)

        # a closure, not `old.close`: PySide drops a timer's bound method
        # once nothing else holds its object, so the old file was never
        # closed, and Windows couldn't delete it (polyglotic-hq 441)
        QTimer.singleShot(PACK_OLD_CLOSED_AFTER_MS, partial(self._close_replaced, old))

    def _close_replaced(self, file: Any) -> None:
        if file in self._closing:
            self._closing.remove(file)
            file.close()

    def close(self) -> None:
        """At the end: the downloads' thread stops after its step, and the
        word splits' reads after the one under way; the packs' files are
        closed."""
        for worker in (self.deliveries, self.font_deliveries):
            if worker is not None:
                worker.close()
        with self._warm_lock:
            self._to_warm.clear()
        for file in self._files.values():
            file.close()
        for old in tuple(self._closing):
            self._close_replaced(old)
        for recorded in self._recorded.values():
            recorded.close()
        self.explained.close()
