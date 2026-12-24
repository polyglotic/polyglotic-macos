"""Dictionary packs onto this PC: storage folder and single-worker downloads.

Steps (`core.lexicon.pack_download.Step`):
1. fetch and verify the signed list (`PackList`);
2. check free space for the archive and unpacked file;
3. stream `<name>.gz.part` with `Range` resume (`signed_feed.fetch_to`),
   pausing on metered connections unless allowed;
4. verify downloaded size/SHA-256, unpack to `<name>.part` capped at the
   listed size, and verify the unpacked file (refused files are deleted);
5. open and match `info` metadata, move into place, and write credits.

Transient failures retry automatically (`retry_after`) from the last byte.
Logs carry content-free facts only (never URLs or paths).
"""

import gzip
import hashlib
import json
import logging
import os
import queue
import shutil
import threading
import time
import urllib.error
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from http import HTTPStatus
from pathlib import Path
from typing import NoReturn

from polyglotic_desktop.adapters.pack_list import PackList, PackListNotTrusted
from polyglotic_desktop.adapters.signed_feed import OpenUrl, fetch_to
from polyglotic_desktop.adapters.sqlite_dictionary import (
    DictionaryDamaged,
    DictionaryFormatError,
    SqliteDictionary,
)
from polyglotic_desktop.core.lexicon.pack_download import (
    STALL_SEC,
    TRIES,
    PackProgress,
    Problem,
    Rate,
    Step,
    retry_after,
)
from polyglotic_desktop.core.lexicon.packs import (
    RIDER_SUFFIXES,
    SHA256_HEX,
    BuiltIn,
    FontOffer,
    InstalledPack,
    PackOffer,
    Reader,
    Rider,
    best_offer,
    needs_newer_app,
    newer,
    riders_wanted,
    update_for,
    version_key,
)

log = logging.getLogger(__name__)

ROOM_TO_SPARE = 32_000_000
"""Free space kept beyond a pack's own, so a download never fills the disk."""
REPORT_EVERY_SEC = 0.25
"""At most this often, progress is handed over while bytes arrive."""
METERED_EVERY = 16_000_000
"""While downloading, whether the connection is metered is asked again
every this many bytes."""
BLOCK = 256 * 1024


class PackFailed(Exception):
    """A try failed: why (`problem`), and the HTTP status if the storage
    gave one."""

    def __init__(self, problem: Problem, status: int | None = None) -> None:
        super().__init__(problem.value)
        self.problem = problem
        self.status = status


class Cancelled(Exception):
    """The learner cancelled the download."""


def failure_of(error: BaseException) -> str:
    """A failure as the log says it: its class, and an OSError's number -
    never its message, which can name a folder under the user's name."""
    number = getattr(error, "errno", None)
    return type(error).__name__ + (f" (errno {number})" if number else "")


def _all_rider_suffixes() -> tuple[str, ...]:
    return tuple(s for suffixes in RIDER_SUFFIXES.values() for s in suffixes)


def _matches_size(path: Path, size: int) -> bool:
    return path.is_file() and path.stat().st_size == size


def _sha256(path: Path, on_block: Callable[[int], None]) -> str:
    digest = hashlib.sha256()
    done = 0
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            digest.update(block)
            done += len(block)
            on_block(done)
    return digest.hexdigest()


def _unpack(
    packed: Path, out: Path, limit: int, on_block: Callable[[int], None]
) -> str:
    """`packed` (gzip) unpacked into `out`, never past `limit` + 1 bytes (a
    file that unpacks longer is cut, then refused by its size: no gzip bomb
    fills the disk); the SHA-256 of what was written."""
    digest = hashlib.sha256()
    done = 0
    with gzip.open(packed, "rb") as source, out.open("wb") as target:
        while done <= limit and (block := source.read(min(1 << 20, limit + 1 - done))):
            target.write(block)
            digest.update(block)
            done += len(block)
            on_block(done)
    return digest.hexdigest()


def _pack_of(path: Path) -> InstalledPack | None:
    """The pack in `path`, by its own `info` - None if it isn't a basic
    dictionary this app reads."""
    try:
        file = SqliteDictionary(path)
    except (DictionaryDamaged, DictionaryFormatError, OSError) as e:
        log.warning("dictionary pack left out: %s", type(e).__name__)
        return None
    try:
        info = file.info
    finally:
        file.close()
    language = info.get("language", "")
    if info.get("tier") != "basic" or not language:
        return None
    return InstalledPack(
        language=language,
        meanings=info.get("meanings_language", "en") or "en",
        dictionary=info.get("dictionary", ""),
        version=info.get("pack_version", "0") or "0",
        file=path.name,
        size=path.stat().st_size,
    )


class PackFolder:
    """Packs on this PC: one writable folder read by each file's `info`, plus
    read-only `also` folders (e.g. bundled installer packs)."""

    def __init__(self, folder: Path, also: Iterable[Path] = ()) -> None:
        self.folder = folder
        self.also = tuple(also)

    def _verified_bundled(self, path: Path) -> bool:
        """Check a published pack carried by the app once per unchanged file.

        The build copies its signed-list digest into the manifest.  The cache
        is deliberately in the learner's writable pack folder: app updates
        replace the read-only bundle, changing at least its path metadata.
        """
        manifest_path = path.parent / "bundled_packs.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            expected = manifest["packs"][path.name]["sha256"]
            stat = path.stat()
        except (FileNotFoundError, KeyError, OSError, TypeError, ValueError):
            log.warning("bundled dictionary pack left out: no valid manifest")
            return False
        if not isinstance(expected, str) or not SHA256_HEX.fullmatch(expected):
            log.warning("bundled dictionary pack left out: invalid digest")
            return False
        key = str(path.resolve())
        cache_path = self.folder / ".bundled-pack-verifications.json"
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError):
            cache = {}
        fingerprint = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
        if cache.get(key) == fingerprint:
            return True
        if _sha256(path, lambda _done: None) != expected:
            log.warning("bundled dictionary pack left out: digest mismatch")
            return False
        cache[key] = fingerprint
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cache, sort_keys=True), encoding="utf-8")
        except OSError:
            pass  # valid now; a read-only data folder merely means checking again
        return True

    def inventory(
        self,
    ) -> tuple[dict[tuple[str, str], tuple[InstalledPack, Path]], list[Path]]:
        """The newest pack per language and meanings, with superseded local files."""
        found: dict[tuple[str, str], tuple[InstalledPack, Path]] = {}
        local: set[Path] = set()
        for folder in (self.folder, *self.also):
            if not folder.is_dir():
                continue
            bundled = folder != self.folder
            for path in sorted(folder.glob("*.sqlite")):
                if bundled and not self._verified_bundled(path):
                    continue
                pack = _pack_of(path)
                if pack is None:
                    continue
                if not bundled:
                    local.add(path)
                key = (pack.language, pack.meanings)
                held = found.get(key)
                if held is None or (version_key(pack.version) or ()) > (
                    version_key(held[0].version) or ()
                ):
                    found[key] = (pack, path)
        return found, sorted(local - {path for _, path in found.values()})

    def installed(self) -> dict[tuple[str, str], tuple[InstalledPack, Path]]:
        """The newest pack per language and meanings language."""
        return self.inventory()[0]

    def remove(self, paths: Iterable[Path]) -> int:
        """Delete writable-folder `paths` (never `also`) and return bytes freed."""
        freed = 0
        for path in paths:
            if path.parent != self.folder:
                continue
            try:
                size = path.stat().st_size
                path.unlink()
            except OSError as e:
                log.info("dictionary pack kept for now (%s)", type(e).__name__)
                continue
            freed += size
        return freed

    def riders(self, dictionary: str) -> list[Path]:
        """`dictionary`'s rider files in the writable folder (never `also`)."""
        if not self.folder.is_dir():
            return []
        return sorted(
            path
            for suffix in _all_rider_suffixes()
            for path in self.folder.glob(f"{dictionary}-*{suffix}")
        )

    def outdated_riders(self) -> list[Path]:
        """Rider files superseded by a newer `<name>-<version>.<kind>`."""
        if not self.folder.is_dir():
            return []
        newest: dict[tuple[str, str], tuple[tuple[int, ...], Path]] = {}
        every: list[tuple[tuple[str, str], Path]] = []
        for suffix in _all_rider_suffixes():
            for path in sorted(self.folder.glob(f"*{suffix}")):
                name, _, version = path.name[: -len(suffix)].rpartition("-")
                key, order = (name, suffix), version_key(version) or ()
                every.append((key, path))
                if key not in newest or order > newest[key][0]:
                    newest[key] = (order, path)
        return [path for key, path in every if newest[key][1] != path]

    def part(self, offer: PackOffer | Rider) -> Path:
        """Where `offer`'s download comes down, gzipped, until it's whole."""
        return self.folder / (offer.download + ".part")

    def unpacking(self, offer: PackOffer | Rider) -> Path:
        """Where it's unpacked to, until it's checked and opened."""
        return self.folder / (offer.file + ".part")

    def drop_parts(self, offer: PackOffer) -> None:
        """Remove partial downloads for other versions of `offer`'s pack."""
        prefix = f"{offer.dictionary}-{offer.meanings}-"
        for part in self.folder.glob(prefix + "*.part"):
            if part != self.part(offer):
                part.unlink(missing_ok=True)


@dataclass(frozen=True)
class Wanted:
    """A download asked for."""

    language: str
    meanings: str
    metered_ok: bool = False
    """The learner said go on, on a metered connection."""
    update: bool = False
    built_in: str = ""
    """A dictionary built into the app (`cedict`): its riders, not a pack
    (decision 0197) - always quietly, as an update is."""
    font: str = ""
    """A caption face (`notosanstc`): its riders, not a pack - each step said, as a pack's are."""


class PackDeliveries:
    """Single-worker pack downloader; callbacks run on the worker thread."""

    def __init__(
        self,
        packs: PackList,
        folder: PackFolder,
        reader: Reader,
        on_progress: Callable[[PackProgress], None],
        on_installed: Callable[[PackOffer, Path], None],
        on_listed: Callable[
            [tuple[PackOffer, ...] | None, Problem | None], None
        ] = lambda _o, _p: None,
        on_rider: Callable[
            [PackOffer | BuiltIn | FontOffer, Rider, Path], None
        ] = lambda _o, _r, _p: None,
        metered: Callable[[], bool] = lambda: False,
        open_url: OpenUrl | None = None,
        clock: Callable[[], float] = time.monotonic,
        free_space: Callable[[Path], int] = lambda p: shutil.disk_usage(p).free,
        stall_sec: float = STALL_SEC,
        retry: Callable[[int, Problem], float | None] = retry_after,
        explained_in: str | None = None,
    ) -> None:
        """`explained_in`: the learner's language, whose meanings riders
        come with a pack (decision 0234; None: none)."""
        self._packs = packs
        self.folder = folder
        self.reader = reader
        self.explained_in = explained_in
        self._progress = on_progress
        self._installed = on_installed
        self._listed = on_listed
        self._rider = on_rider
        self._metered = metered
        self._open_url = open_url
        self._clock = clock
        self._free = free_space
        self._stall = stall_sec
        self._retry = retry
        self._queue: queue.Queue[Wanted | str | None] = queue.Queue()
        self._lock = threading.Lock()
        self._closed = False
        self._cancelled: set[str] = set()
        self._now = threading.Event()  # a wait for the next try cut short
        self._current: str | None = None
        self._waiting: list[str] = []
        self._go_on = False  # Download anyway, for the current download
        self._pausing = False  # the current download waits: for a try, or a go on
        self._last: dict[str, PackProgress] = {}  # each language's, as said last
        self._parts: dict[str, Path] = {}  # each language's download, once known
        self._reported = 0.0
        self.offers: tuple[PackOffer, ...] | None = packs.kept()
        """The list as last checked (None: never): read on the worker
        thread; on any other, a snapshot."""
        self._thread = threading.Thread(
            target=self._work, name="dictionary packs", daemon=True
        )
        self._thread.start()

    # -- asked from any thread ------------------------------------------------

    def refresh(self) -> None:
        """Fetch and check the list again, then `on_listed`."""
        self._queue.put("list")

    def want(
        self,
        language: str,
        meanings: str,
        metered_ok: bool = False,
        update: bool = False,
        built_in: str = "",
        font: str = "",
    ) -> None:
        """`language`'s pack in `meanings`, a `built_in` dictionary's riders
        (quietly), or a caption `font`'s files."""
        update = update or bool(built_in)
        with self._lock:
            self._cancelled.discard(language)
            if language == self._current:  # under way: Retry now, Download anyway
                if self._pausing:
                    self._go_on = metered_ok or self._go_on
                    self._now.set()
                return
            if language in self._waiting:
                return
            ahead = self._current is not None or any(
                other not in self._cancelled for other in self._waiting
            )
            self._waiting.append(language)
        if not update:
            # waiting only behind another download; else the list comes first
            step = Step.WAITING if ahead else Step.LIST
            self._progress(PackProgress(language, step))
        self._queue.put(Wanted(language, meanings, metered_ok, update, built_in, font))

    def cancel(self, language: str) -> None:
        """Stops it, and deletes what was downloaded."""
        with self._lock:
            self._cancelled.add(language)
            if language == self._current and self._pausing:
                self._now.set()

    def close(self) -> None:
        """Stop the worker after draining tasks already queued."""
        self._queue.put(None)

    def abort(self) -> None:
        """Abort waits and suppress further callbacks before close()/join()."""
        with self._lock:
            self._closed = True
            self._now.set()

    def join(self, timeout: float) -> None:
        self._thread.join(timeout)

    def _closed_now(self) -> bool:
        with self._lock:
            return self._closed

    # -- the worker -----------------------------------------------------------

    def _work(self) -> None:
        while (task := self._queue.get()) is not None:
            if self._closed_now():
                return
            if task == "list":
                self._refresh()
                continue
            assert isinstance(task, Wanted)
            with self._lock:
                if self._closed:
                    return
                if task.language in self._waiting:
                    self._waiting.remove(task.language)
                if task.language in self._cancelled:
                    self._progress(PackProgress(task.language, Step.CANCELLED))
                    continue
                self._current = task.language
                self._go_on = task.metered_ok
                self._now.clear()
            final = None
            try:
                final = self._deliver(task)
            except Exception as e:  # noqa: BLE001 - never the thread's end: the next runs
                log.error("dictionary pack: unexpected failure: %s", failure_of(e))
            finally:
                with self._lock:
                    self._current = None
            if final is not None and not self._closed_now():
                # said once it's over: a Retry then starts anew
                self._progress(final)

    def _cancelled_now(self, language: str) -> bool:
        with self._lock:
            return language in self._cancelled

    def _metered_blocked(self, wanted: Wanted) -> bool:
        return not wanted.metered_ok and not self._go_on and self._metered()

    def _allow_metered(
        self, wanted: Wanted, progress: PackProgress | None = None, done: int = 0
    ) -> None:
        if self._metered_blocked(wanted):
            if progress is not None:
                self._last[wanted.language] = replace(
                    progress, step=Step.DOWNLOADING, done=done
                )
            raise PackFailed(Problem.METERED)

    def _refresh(self) -> None:
        """Refresh the list without ever ending the worker thread."""
        try:
            self._list()
        except PackFailed as failed:
            if not self._closed_now():
                self._listed(self.offers, failed.problem)
        except Exception as e:  # noqa: BLE001 - a refresh never ends the thread
            log.error("packs list: unexpected failure: %s", failure_of(e))
            if not self._closed_now():
                self._listed(self.offers, Problem.OFFLINE)

    def _list(self) -> tuple[PackOffer, ...]:
        """Fetch and verify the list; 404 maps to `NOT_OFFERED`."""
        started = self._clock()
        try:
            offers = self._packs.fetch()
        except PackListNotTrusted as e:
            log.warning("packs list refused: %s", e)
            raise PackFailed(Problem.LIST_REFUSED) from None
        except urllib.error.HTTPError as e:
            log.info("packs list not fetched: HTTP %d", e.code)
            if e.code == HTTPStatus.NOT_FOUND:
                raise PackFailed(Problem.NOT_OFFERED) from None
            raise PackFailed(Problem.SERVER, e.code) from None
        except (OSError, ValueError) as e:  # URLError, timeouts, a refused TLS
            log.info("packs list not fetched: %s", type(e).__name__)
            raise PackFailed(Problem.OFFLINE) from None
        self.offers = offers
        log.info(
            "packs list checked: %d packs (%.0f ms)",
            len(offers),
            1000 * (self._clock() - started),
        )
        if not self._closed_now():
            self._listed(offers, None)
        return offers

    def _deliver(self, wanted: Wanted) -> PackProgress | None:
        """Tries until it's installed, cancelled, or stopped; what to say
        once it's over (None: said already, or quiet)."""
        language, tries = wanted.language, 0
        progress = PackProgress(language, Step.LIST, update=wanted.update)
        while True:
            tries += 1
            progress = replace(progress, tries=tries, problem=None, retry_in=None)
            try:
                self._try(wanted, progress)
                return None
            except Cancelled:
                return None if self._closed_now() else self._dropped(language)
            except PackFailed as failed:
                if self._closed_now():
                    return None
                wait = self._retry(tries, failed.problem)
                log.info(
                    "dictionary pack %s: try %d of %d failed: %s%s%s",
                    language,
                    tries,
                    TRIES,
                    failed.problem.value,
                    f" (HTTP {failed.status})" if failed.status else "",
                    f"; next try in {wait:.0f} s" if wait is not None else "",
                )
                progress = replace(
                    self._last.get(language, progress),
                    problem=failed.problem,
                    status=failed.status,
                    tries=tries,
                    retry_in=wait,
                    seconds_left=None,
                )
                if wanted.update and failed.problem is not Problem.NO_ROOM:
                    return None  # quiet: tried again at the next day's check
                metered = failed.problem is Problem.METERED
                if wait is None and not metered:
                    return progress
                if not self._wait(None if metered else wait, progress):
                    return None if self._closed_now() else self._dropped(language)
                if metered:
                    wanted = replace(wanted, metered_ok=True)
                    tries = 0

    def _dropped(self, language: str) -> PackProgress:
        """Cancelled: what was downloaded is deleted."""
        part = self._parts.pop(language, None)
        if part is not None:
            part.unlink(missing_ok=True)
        log.info("dictionary pack %s: cancelled", language)
        return PackProgress(language, Step.CANCELLED)

    def _wait(self, seconds: float | None, progress: PackProgress) -> bool:
        """The current download waits from now: a Retry or Download anyway
        asked from here on cuts the wait short (`want`).

        Waits for the next try - counting down, each second said - or
        until Retry cuts it short; False if cancelled meanwhile.
        With no countdown it is paused on a metered connection until the learner
        says go on (or cancels), or Windows stops calling it metered.
        """
        with self._lock:
            if self._closed:
                return False
            self._pausing = True  # before it's said: a click then is heard
        self._progress(progress)
        if seconds is None:
            while not self._now.wait(5.0):
                if self._closed_now() or not self._metered():
                    break
        else:
            end = self._clock() + seconds
            while (left := end - self._clock()) > 0:
                if self._now.wait(min(1.0, left)):
                    break
                if self._closed_now():
                    break
                self._progress(
                    replace(progress, retry_in=max(0.0, end - self._clock()))
                )
        with self._lock:
            self._pausing = False
            self._now.clear()
            return not self._closed and progress.language not in self._cancelled

    def _try(self, wanted: Wanted, progress: PackProgress) -> None:
        if wanted.font:
            self._font(wanted, progress)
            return
        if wanted.built_in:  # no pack: the list's entry for it (decision 0197)
            self._list()
            for entry in self._packs.built_in:
                if entry.dictionary == wanted.built_in:
                    self._riders(wanted, entry, progress)
            return
        language = wanted.language
        started = self._clock()
        self._report(progress, force=True)
        offers = self._list()
        offer = best_offer(offers, language, wanted.meanings, self.reader)
        if offer is None:
            newer_app = needs_newer_app(offers, language, wanted.meanings, self.reader)
            raise PackFailed(
                Problem.NEEDS_NEWER_APP
                if newer_app
                else Problem.SPLIT_UNAVAILABLE
                if any(o.language == language for o in offers)
                else Problem.NOT_OFFERED
            )
        installed = self.folder.installed().get((offer.language, offer.meanings))
        if wanted.update and (
            installed is None or update_for(installed[0], offers, self.reader) is None
        ):
            if installed is not None and installed[0].version == offer.version:
                self._riders(wanted, offer, progress)  # one that didn't arrive
            return  # nothing newer after all
        here = installed[0].version if installed is not None else None
        already = here == offer.version
        if installed is not None and already:
            path = installed[1]
            log.info("dictionary pack %s %s: on this PC already", language, here)
            self._progress(
                PackProgress(language, Step.DONE, offer.gz_size, offer.gz_size)
            )
        elif here is not None and not newer(offer.version, here):
            # never an older version over a newer one, whatever a list says
            log.info(
                "dictionary pack %s: %s on this PC is newer than the list's %s",
                language,
                here,
                offer.version,
            )
            self._progress(PackProgress(language, Step.DONE))
            return
        else:
            self.folder.folder.mkdir(parents=True, exist_ok=True)
            self.folder.drop_parts(offer)
            path = self._download(wanted, offer, progress)
            log.info(
                "dictionary pack %s/%s %s: installed, %d bytes, try %d (%.1f s)",
                offer.language,
                offer.meanings,
                offer.version,
                offer.size,
                progress.tries,
                self._clock() - started,
            )
        self._required_dictionary(wanted, offer, progress)
        if not already and not self._closed_now():
            self._progress(
                PackProgress(
                    language,
                    Step.DONE,
                    offer.gz_size,
                    offer.gz_size,
                    update=wanted.update,
                )
            )
        if self._closed_now():
            return
        self._installed(offer, path)
        self._riders(wanted, offer, progress)

    def _required_dictionary(
        self, wanted: Wanted, offer: PackOffer, progress: PackProgress
    ) -> None:
        """Fetch Japanese's pinned Sudachi data as a required pack part."""
        if offer.split != "japanese":
            return
        from polyglotic_desktop.adapters.japanese_dictionary import RIDER

        path = self.folder.folder / RIDER.file
        if path.is_file():
            if (
                path.stat().st_size == RIDER.size
                and _sha256(path, lambda _n: None) == RIDER.sha256
            ):
                return
            path.unlink(missing_ok=True)
        self._download(wanted, RIDER, progress, required=True)

    def _riders(
        self, wanted: Wanted, offer: PackOffer | BuiltIn, progress: PackProgress
    ) -> None:
        """Quietly fetch missing riders for `offer`; skips on metered unless allowed."""
        quiet = replace(progress, update=True)
        for rider in riders_wanted(offer, self.reader, self.explained_in):
            path = self.folder.folder / rider.file
            if _matches_size(path, rider.size):
                continue
            try:
                self._allow_metered(wanted)
                # a built-in dictionary's may be the first file in it
                self.folder.folder.mkdir(parents=True, exist_ok=True)
                self._download(wanted, rider, quiet, check_language=offer.language)
            except Cancelled:
                return
            except PackFailed as failed:
                log.info(
                    "dictionary pack %s: its %s file not fetched: %s",
                    offer.language,
                    rider.kind,
                    failed.problem.value,
                )
                continue
            log.info(
                "dictionary pack %s: its %s file is in (%d bytes)",
                offer.language,
                rider.kind,
                rider.size,
            )
            if self._closed_now():
                return
            self._rider(offer, rider, path)

    def _font(self, wanted: Wanted, progress: PackProgress) -> None:
        """Download missing files for a caption face with combined progress."""
        self._report(progress, force=True)
        self._list()
        # The list last read is the authority for published caption faces.
        offer = next((f for f in self._packs.fonts if f.font == wanted.font), None)
        if offer is None:
            raise PackFailed(Problem.NOT_OFFERED)
        riders = riders_wanted(offer, self.reader)
        if not riders:
            raise PackFailed(Problem.NEEDS_NEWER_APP)
        language, total = wanted.language, sum(r.gz_size for r in riders)
        progress = replace(progress, total=total)
        done = 0
        self.folder.folder.mkdir(parents=True, exist_ok=True)
        for rider in riders:
            if self._closed_now():
                return
            path = self.folder.folder / rider.file
            if not _matches_size(path, rider.size):
                self._allow_metered(wanted, progress, done)
                self._download(wanted, rider, progress, offset=done)
                log.info("caption face %s: %s is in", offer.font, rider.file)
                if self._closed_now():
                    return
                self._rider(offer, rider, path)
            done += rider.gz_size
        if not self._closed_now():
            self._progress(
                PackProgress(language, Step.DONE, total, total, update=wanted.update)
            )

    def _download(
        self,
        wanted: Wanted,
        offer: PackOffer | Rider,
        progress: PackProgress,
        *,
        required: bool = False,
        check_language: str | None = None,
        offset: int = 0,
    ) -> Path:
        dictionary = isinstance(offer, PackOffer)
        part = self.folder.part(offer)
        report_space = dictionary or required or bool(wanted.font)
        if report_space:
            self._parts[wanted.language] = part
        have = part.stat().st_size if part.is_file() else 0
        # room for both the download and its unpacked file, for a while
        needed = offer.gz_size + offer.size
        reserve = 0
        if dictionary or required:
            needed -= have
            reserve = ROOM_TO_SPARE
        if self._free(self.folder.folder) < needed + reserve:
            if report_space:
                self._last[wanted.language] = replace(progress, needed=needed)
            raise PackFailed(Problem.NO_ROOM)
        if dictionary or required:
            progress = replace(progress, total=offer.gz_size)
            if dictionary:
                self._allow_metered(wanted, progress, have)
            else:
                self._allow_metered(wanted)
        self._transfer(wanted, offer, part, have, progress, offset)
        checked = self._checked(
            offer, part, progress, check_language or wanted.language
        )
        if isinstance(offer, PackOffer):
            return self._open(offer, checked, progress)
        path = self.folder.folder / offer.file
        os.replace(checked, path)
        return path

    def _transfer(
        self,
        wanted: Wanted,
        offer: PackOffer | Rider,
        part: Path,
        have: int,
        progress: PackProgress,
        offset: int,
    ) -> None:
        """Stream `offer` into `part` from byte `have` (`offset` tracks multi-file faces)."""
        language = wanted.language
        rate = Rate()
        started = self._clock()
        next_metered = have + METERED_EVERY
        log.info(
            "dictionary pack %s: %s: downloading from byte %d of %d, try %d",
            language,
            offer.file,
            have,
            offer.gz_size,
            progress.tries,
        )
        state = replace(progress, step=Step.DOWNLOADING, done=offset + have)
        total = (
            progress.total
            if offset or progress.total > offer.gz_size
            else offer.gz_size
        )
        self._report(state, force=True)

        def on_block(done: int) -> bool:
            nonlocal state, next_metered
            if self._closed_now() or self._cancelled_now(language):
                return False
            now = self._clock()
            rate.add(now, done)
            state = replace(
                state,
                done=offset + done,
                seconds_left=rate.seconds_left(total - offset),
            )
            self._report(state)
            if done >= next_metered:
                next_metered = done + METERED_EVERY
                if self._metered_blocked(wanted):
                    return False
            return True

        try:
            if have < offer.gz_size:
                fetch_to(
                    self._packs.file_address(offer),
                    part,
                    offer.gz_size + 1,  # one more: a longer file is cut and refused
                    open_url=self._open_url,
                    timeout=self._stall,
                    on_block=on_block,
                    block=BLOCK,
                )
        except urllib.error.HTTPError as e:
            if e.code == HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE:
                part.unlink(missing_ok=True)  # not ours to carry on: anew
            raise PackFailed(Problem.SERVER, e.code) from None
        except TimeoutError:
            self._last[language] = state
            raise PackFailed(Problem.STALLED) from None
        except (OSError, ValueError) as e:
            log.info("dictionary pack %s: connection: %s", language, type(e).__name__)
            self._last[language] = state
            raise PackFailed(Problem.OFFLINE) from None
        self._last[language] = state
        if self._closed_now() or self._cancelled_now(language):
            raise Cancelled
        got = part.stat().st_size if part.is_file() else 0
        log.info(
            "dictionary pack %s: %d bytes this try (%.1f s)",
            language,
            got - have,
            self._clock() - started,
        )
        if got < offer.gz_size:
            self._allow_metered(wanted)
            raise PackFailed(Problem.OFFLINE)  # the connection ended early

    def _open(self, offer: PackOffer, part: Path, progress: PackProgress) -> Path:
        """Verify unpacked pack metadata matches `offer`, install it, and write credits."""
        language = offer.language
        self._report(
            replace(progress, step=Step.OPENING, done=offer.size, total=offer.size),
            force=True,
        )
        pack = _pack_of(part)
        if pack is None or (pack.language, pack.meanings, pack.version) != (
            offer.language,
            offer.meanings,
            offer.version,
        ):
            part.unlink(missing_ok=True)
            log.warning(
                "dictionary pack %s: not the pack the list says: deleted", language
            )
            raise PackFailed(Problem.UNREADABLE)
        path = self.folder.folder / offer.file
        os.replace(part, path)
        if offer.credits_text:
            credits = self.folder.folder / f"{offer.dictionary}.CREDITS.md"
            credits.write_text(offer.credits_text, encoding="utf-8")
        return path

    def _checked(
        self,
        offer: PackOffer | Rider,
        part: Path,
        progress: PackProgress,
        language: str,
    ) -> Path:
        """Verify `part` against the list, unpack into `.part`, and verify again."""

        def refuse(reason: str, *paths: Path, detail: str = "deleted") -> NoReturn:
            for path in paths:
                path.unlink(missing_ok=True)
            log.warning("dictionary pack %s: %s: %s", language, reason, detail)
            raise PackFailed(Problem.FILE_REFUSED) from None

        started = self._clock()
        if part.stat().st_size != offer.gz_size:
            refuse("not the list's size", part)
        checking = replace(progress, step=Step.CHECKING, done=0, total=offer.gz_size)
        self._report(checking, force=True)
        digest = _sha256(part, lambda done: self._report(replace(checking, done=done)))
        if digest != offer.gz_sha256:
            refuse("not the list's SHA-256", part)
        unpacked = self.folder.unpacking(offer)
        checking = replace(checking, done=0, total=offer.size)
        try:
            digest = _unpack(
                part,
                unpacked,
                offer.size,
                lambda done: self._report(replace(checking, done=done)),
            )
        except (OSError, EOFError, zlib.error) as e:  # BadGzipFile is an OSError
            refuse("not unpacked", unpacked, part, detail=type(e).__name__)
        part.unlink(missing_ok=True)
        if unpacked.stat().st_size != offer.size or digest != offer.sha256:
            refuse("unpacked, not the list's", unpacked)
        log.info(
            "dictionary pack %s: checked and unpacked (%.1f s)",
            language,
            self._clock() - started,
        )
        return unpacked

    def _report(self, progress: PackProgress, force: bool = False) -> None:
        """Emit progress on forced step transitions or at most every `REPORT_EVERY_SEC`."""
        now = self._clock()
        if force or now - self._reported >= REPORT_EVERY_SEC:
            self._reported = now
            self._last[progress.language] = progress
            if not progress.update and not self._closed_now():
                self._progress(progress)
