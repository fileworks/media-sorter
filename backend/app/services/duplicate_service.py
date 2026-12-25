"""Duplicate detection service — hash-based and perceptual."""

from __future__ import annotations

import asyncio
import hashlib
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from app.core.config import Config
from app.core.logging_config import get_logger
from app.core.sort_plan import source_fingerprint
from app.services.filesystem_service import image_dimensions, open_image
from app.utils.ffmpeg_utils import extract_frame, probe_duration, sample_fractions
from app.utils.media_utils import is_image, is_video

if TYPE_CHECKING:
    from app.background_tasks.task_manager import CancellationToken, Task

from app.services.verified_transfer import stream_sha256

logger = get_logger(__name__)

# Minimum Euclidean distance between mean RGB values (0-255 each channel)
# below which we allow the perceptual hash comparison to proceed.
# Two images with very different average colors (e.g. all-black vs all-red)
# cannot be perceptual duplicates regardless of what the hash says.
_COLOR_DISTANCE_THRESHOLD = 40.0

# Number of frames sampled per video for perceptual comparison.
# More frames = better accuracy but higher compute cost.
VIDEO_SAMPLE_COUNT = 5

# Hash size for perceptual hashing; 16 → 256-bit hash.
_PHASH_SIZE = 16
_PHASH_WORDS = _PHASH_SIZE * _PHASH_SIZE // 64


class DuplicateCheckCancelled(Exception):
    """Raised at a safe read-only signature boundary after cancellation."""


# ------------------------------------------------------------------ #
# Result + registry types                                              #
# ------------------------------------------------------------------ #


@dataclass
class DuplicateMatch:
    """Result returned by check_duplicate."""

    is_duplicate: bool
    # "exact" | "perceptual" | "derived": made from this file, so never identical
    match_type: str | None = None
    similarity: int | None = None  # 0-100 (100 for exact)
    original_path: str | None = None  # the first-seen file this matched
    # Where the match came from: "run" (another source file this run) or
    # "destination" (a file already in the destination index). None when not
    # a duplicate.
    scope: str | None = None
    evaluation: Literal["known", "unknown"] = "known"
    unknown_reason: str | None = None
    # The SHA-256 computed during this check, when exact matching ran. Callers
    # reuse it to authorize the file's placement without a second full read.
    content_sha256: str | None = None
    # What the matched destination file must hash to when it is not a byte copy
    # but the file an earlier run made from this content, such as a conversion.
    keeper_sha256: str | None = None
    # The version of the file all of this was measured on.
    source_version: str | None = None


def current_version(path: Path) -> str | None:
    """A token that changes when the file is replaced or rewritten."""
    try:
        return source_fingerprint(path)
    except OSError:
        return None


@dataclass
class _ImageSig:
    phash: Any  # imagehash.ImageHash (256-bit)
    mean_rgb: tuple[float, float, float] | None
    path: str


#: Perceptual hash and mean colour of one frame, or None if it was unreadable.
_Frame = tuple[Any, tuple[float, float, float] | None] | None


@dataclass
class _VideoSig:
    # Per-frame list of (phash, mean_rgb) sampled at evenly-spaced fractions of
    # duration. A frame that failed to extract is stored as None so the list
    # stays positionally aligned with the sample fractions — frame i of one
    # signature always corresponds to the same timestamp fraction in another.
    frames: list[_Frame]
    path: str


class _HammingIndex:
    """Every perceptual hash seen so far, compared in one step.

    A packed array beats a search tree here: two unrelated photos differ in about
    half of their bits, so a tree can rule out almost none of them, while counting
    the differing bits of 50,000 packed hashes takes about two milliseconds.
    """

    def __init__(self) -> None:
        import numpy as np

        self._words = np.empty((64, _PHASH_WORDS), dtype=np.uint64)
        self._items: list[int] = []

    @staticmethod
    def _pack(value: Any) -> Any:
        import numpy as np

        return np.packbits(value.hash.reshape(-1)).view(np.uint64)

    def add(self, value: Any, item_index: int) -> None:
        import numpy as np

        count = len(self._items)
        if count == len(self._words):
            self._words = np.concatenate([self._words, np.empty_like(self._words)])
        self._words[count] = self._pack(value)
        self._items.append(item_index)

    def query(self, value: Any, radius: int) -> list[int]:
        """Items at most *radius* bits away, in the order they were added."""
        import numpy as np

        known = self._words[: len(self._items)]
        distances = np.bitwise_count(known ^ self._pack(value)).sum(axis=1, dtype=np.int64)
        return [self._items[position] for position in np.flatnonzero(distances <= radius)]


@dataclass
class DuplicateRegistry:
    """Per-run, in-memory record of everything seen so far. Mutated by check_duplicate."""

    exact: dict[str, str] = field(default_factory=dict)  # sha256 hex -> first-seen path
    images: list[_ImageSig] = field(default_factory=list)
    videos: list[_VideoSig] = field(default_factory=list)
    _image_index: _HammingIndex | None = field(default=None, init=False, repr=False)
    _indexed_images: int = field(default=0, init=False, repr=False)
    _video_indexes: list[_HammingIndex] = field(default_factory=list, init=False, repr=False)
    _indexed_videos: int = field(default=0, init=False, repr=False)
    #: Optional disk-backed fallback for exact lookups. A destination registry
    #: built this way answers "have I already got these bytes?" from the
    #: persistent catalog's index instead of holding every hash in memory,
    #: which is the difference between a large library working and not.
    exact_lookup: Callable[[str], str | None] | None = field(default=None, repr=False)
    #: Original content -> the library files earlier runs made from it, each
    #: with its own checksum and the suffix that run was asked for.
    derived: dict[str, list[tuple[str, str, str]]] = field(default_factory=dict)
    #: The suffix this run would give a file. What an earlier run made for
    #: another wish does not stand for the original.
    result_suffix: Callable[[Path], str] | None = field(default=None, repr=False)
    #: Whether a path lies in a "Compare only" folder.
    in_reference: Callable[[str], bool] = field(default=lambda _path: False, repr=False)
    #: Files and folders of the library that could not be compared, by path.
    unread: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)

    def wants(self, source: Path, suffix: str) -> bool:
        """Whether this run would be asked for ``suffix`` as well."""
        return self.result_suffix is None or self.result_suffix(source).lower() == suffix

    def find_exact(self, sha256: str) -> str | None:
        """First-seen path for this content, from memory or from the catalog."""
        seen = self.exact.get(sha256)
        if seen is not None:
            return seen
        return None if self.exact_lookup is None else self.exact_lookup(sha256)

    def image_candidates(self, phash: Any, radius: int) -> list[int]:
        """Positions in ``images`` that can still match, oldest first."""
        if self._image_index is None:
            self._image_index = _HammingIndex()
        while self._indexed_images < len(self.images):
            self._image_index.add(self.images[self._indexed_images].phash, self._indexed_images)
            self._indexed_images += 1
        return self._image_index.query(phash, radius)

    def video_candidates(self, frames: list[_Frame], radius: int) -> list[int]:
        """Positions in ``videos`` with at least one matching frame, oldest first."""
        while self._indexed_videos < len(self.videos):
            for number, frame in enumerate(self.videos[self._indexed_videos].frames):
                if number == len(self._video_indexes):
                    self._video_indexes.append(_HammingIndex())
                if frame is not None:
                    self._video_indexes[number].add(frame[0], self._indexed_videos)
            self._indexed_videos += 1
        found: set[int] = set()
        for frame, index in zip(frames, self._video_indexes, strict=False):
            if frame is not None:
                found.update(index.query(frame[0], radius))
        return sorted(found)


# ------------------------------------------------------------------ #
# Module-level helpers                                                  #
# ------------------------------------------------------------------ #


def _mean_rgb_of_image(img: Any) -> tuple[float, float, float] | None:
    """Return the mean (R, G, B) of a downsampled PIL.Image, or None."""
    try:
        small = img.convert("RGB").resize((16, 16))
        getter = getattr(small, "get_flattened_data", None) or small.getdata
        pixels = list(getter())
        n = len(pixels)
        if n == 0:
            return None
        r = sum(p[0] for p in pixels) / n
        g = sum(p[1] for p in pixels) / n
        b = sum(p[2] for p in pixels) / n
        return (r, g, b)
    except Exception:
        return None


def _color_distance(c1: tuple[float, float, float], c2: tuple[float, float, float]) -> float:
    """Euclidean distance between two RGB colour vectors."""
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(c1, c2, strict=True)))


# ------------------------------------------------------------------ #
# Service                                                               #
# ------------------------------------------------------------------ #


class DuplicateService:
    """Detect duplicate files by SHA-256 hash and perceptual image/video hash."""

    # ------------------------------------------------------------------ #
    # Public API                                                            #
    # ------------------------------------------------------------------ #

    def check_duplicate(
        self,
        file_path: Path,
        registry: DuplicateRegistry,
        *,
        exact: bool = True,
        perceptual: bool = True,
        threshold: int = 95,
        sample_video: bool = True,
        destination_registry: DuplicateRegistry | None = None,
        cancel_token: CancellationToken | None = None,
    ) -> DuplicateMatch:
        """Return a DuplicateMatch for *file_path* against *registry*.

        Registers the file's signatures when it is NOT a duplicate, so later
        files can match it.  With ``sample_video=False`` videos are only
        exact-matched (no ffmpeg frame sampling) — used by the preview/dry-run
        path to avoid expensive subprocess calls.

        ``destination_registry`` (the persisted index of media already in the
        destination) is consulted *read-only*, before the per-run registry, and
        each match is labelled via ``DuplicateMatch.scope`` so callers can route
        the two outcomes to different quarantine folders. Signatures are
        computed once and shared across both checks.

        A file that is replaced meanwhile matches nothing: what was measured is
        not what lies there now.
        """
        version = current_version(file_path)
        match = self._compare(
            file_path,
            version,
            registry,
            exact=exact,
            perceptual=perceptual,
            threshold=threshold,
            sample_video=sample_video,
            destination_registry=destination_registry,
            cancel_token=cancel_token,
        )
        if match.is_duplicate and current_version(file_path) != version:
            return DuplicateMatch(False)
        match.source_version = version
        return match

    def _compare(
        self,
        file_path: Path,
        version: str | None,
        registry: DuplicateRegistry,
        *,
        exact: bool,
        perceptual: bool,
        threshold: int,
        sample_video: bool,
        destination_registry: DuplicateRegistry | None,
        cancel_token: CancellationToken | None,
    ) -> DuplicateMatch:
        self._check_cancelled(cancel_token)
        # 1. Exact SHA-256 (any file type): destination → this run.
        h: str | None = None
        if exact:
            try:
                h = self.compute_hash(file_path, cancel_token=cancel_token)
            except OSError as exc:
                logger.warning("Could not hash file", path=str(file_path), error=str(exc))
                return DuplicateMatch(False)
            if current_version(file_path) != version:
                # Registering this digest would call another file its copy.
                return DuplicateMatch(False)
            if destination_registry is not None:
                already_there = destination_registry.find_exact(h)
                if already_there is not None and not self._still_holds(
                    destination_registry, already_there, h, cancel_token
                ):
                    already_there = None
                made = destination_registry.derived.get(h, [])
                # What the destination itself holds comes before a compared folder.
                if already_there is not None and not (
                    made and destination_registry.in_reference(already_there)
                ):
                    # Carry the digest. It is the source's, and for an exact
                    # match it is also what the destination keeper must still
                    # hash to — which is what `P1-FS-008` re-checks before
                    # skipping the file. Omitting it left that check with
                    # nothing to compare against.
                    return DuplicateMatch(
                        True, "exact", 100, already_there, scope="destination", content_sha256=h
                    )
                for path, keeper_sha256, wanted in made:
                    if not destination_registry.wants(file_path, wanted) or not self._still_holds(
                        destination_registry, path, keeper_sha256, cancel_token
                    ):
                        continue
                    return DuplicateMatch(
                        True,
                        "derived",
                        None,
                        path,
                        scope="destination",
                        content_sha256=h,
                        keeper_sha256=keeper_sha256,
                    )
                if already_there is not None:
                    return DuplicateMatch(
                        True, "exact", 100, already_there, scope="destination", content_sha256=h
                    )
            seen_this_run = registry.find_exact(h)
            # A file is never a duplicate of itself. In an ordinary run the
            # registry only ever holds files seen *before* this one, so the
            # comparison is free — but a run whose registry was seeded with a
            # reviewed keeper does meet that keeper again, and without this it
            # was quarantined as a copy of itself. Every member of the set then
            # became a set-aside copy and nothing reached the keeper location.
            if seen_this_run is not None and seen_this_run != str(file_path):
                return DuplicateMatch(
                    True, "exact", 100, seen_this_run, scope="run", content_sha256=h
                )

        # 2. Perceptual
        #
        # The first file registered for a given content is treated as the kept
        # "original"; later perceptual matches are flagged as duplicates of it.
        # Keeping the *highest-quality* copy is the caller's responsibility:
        # SortingService/PreviewService feed files best-quality-first (see
        # ``quality_key``) so the first file seen in any duplicate group is the
        # one to keep.
        #
        # The exact hash is registered only once the file is confirmed NOT to be
        # a duplicate. A perceptual duplicate is quarantined/deleted by the
        # caller, so registering its hash as a future "original" would point
        # later byte-identical copies at a file that was never kept — instead
        # those copies are mapped straight to the kept original.
        if perceptual:
            self._check_cancelled(cancel_token)
            if self._is_image(file_path):
                image_sig = self.image_signature(file_path, cancel_token=cancel_token)
                if image_sig is None:
                    # P0-3: never a *silent* drop — a HEIC/RAW/odd image that
                    # cannot produce a perceptual signature is still exact-hash
                    # deduped and date-sorted, and the gap is visible in the log.
                    logger.info(
                        "No perceptual signature (exact-hash dedup only for this file)",
                        path=str(file_path),
                    )
                else:
                    match = self._match_and_label(
                        lambda known: self._best_image_match(image_sig, known, threshold),
                        registry,
                        destination_registry,
                        h=h,
                        file_path=file_path,
                    )
                    if match is not None:
                        return match
                    registry.images.append(image_sig)
            elif self._is_video(file_path):
                if not sample_video:
                    if h is not None:
                        registry.exact[h] = str(file_path)
                    return DuplicateMatch(
                        False,
                        evaluation="unknown",
                        unknown_reason="video_perceptual_not_computed",
                        content_sha256=h,
                    )
                video_sig = self.video_signature(file_path, cancel_token=cancel_token)
                if video_sig is not None:
                    match = self._match_and_label(
                        lambda known: self._best_video_match(video_sig, known, threshold),
                        registry,
                        destination_registry,
                        h=h,
                        file_path=file_path,
                    )
                    if match is not None:
                        return match
                    registry.videos.append(video_sig)

        if h is not None:
            registry.exact[h] = str(file_path)
        return DuplicateMatch(False, content_sha256=h)

    def _still_holds(
        self,
        registry: DuplicateRegistry,
        path: str,
        sha256: str,
        cancel_token: CancellationToken | None,
    ) -> bool:
        """Whether a library file still has the bytes the index remembers.

        The index recognises unchanged files by size and date, and it keeps rows
        for folders it could not read. Leaving an original out of the library
        needs more than that.
        """
        try:
            return self.compute_hash(Path(path), cancel_token=cancel_token) == sha256
        except FileNotFoundError:
            return False
        except OSError as exc:
            registry.unread[path] = {
                "path": path,
                "error_class": type(exc).__name__,
                "message": str(exc),
            }
            return False

    def _match_and_label(
        self,
        matcher: Callable[[DuplicateRegistry], DuplicateMatch | None],
        registry: DuplicateRegistry,
        destination_registry: DuplicateRegistry | None,
        *,
        h: str | None,
        file_path: Path,
    ) -> DuplicateMatch | None:
        """Run a perceptual matcher against the destination index, then this run.

        On a match the file's exact hash is registered pointing at the kept
        original, so later byte-identical copies map straight to it (they will
        surface as scope="run" matches whose original lives wherever the kept
        copy does — possibly the destination).
        """
        for scope, known in (("destination", destination_registry), ("run", registry)):
            if known is None:
                continue
            match = matcher(known)
            if match is not None:
                match.scope = scope
                match.content_sha256 = h
                if h is not None:
                    # C-15: map this digest to *this* file, never to the keeper.
                    # The old mapping pointed the hashed file's digest at the
                    # matched original, whose bytes differ whenever the match was
                    # perceptual. That was survivable only while a perceptual
                    # duplicate was quarantined out of the way; under DEC-01 it
                    # stays in place, so a later byte-identical file would have
                    # resolved to a file it is not identical to.
                    registry.exact[h] = str(file_path)
                return match
        return None

    def quality_key(self, path: Path) -> tuple[int, int]:
        """Return a ``(pixels, file_size)`` ranking key for choosing which of
        several duplicates to keep — higher is better.

        For images, resolution (total pixel count) dominates: of two duplicates
        the one with more pixels is the higher-quality copy, read cheaply from the
        header via ``image_dimensions``. File size breaks ties (more bytes ≈ more
        detail at equal resolution) and is the sole signal when dimensions are
        unknown. Videos are ranked by file size only — probing each video's
        resolution would cost an extra ffprobe subprocess per file, and a
        re-encode of the same clip almost always scales bytes with resolution
        anyway — which also keeps the key identical (and cheap: stat-only) on the
        sort and preview paths. Callers sort files by this key (descending) before
        the loop so the best copy of each duplicate group is processed — and kept
        — first.
        """
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        pixels = 0
        if is_image(path):
            dims = image_dimensions(path)
            if dims is not None:
                pixels = dims[0] * dims[1]
        return (pixels, size)

    def similarity_percent(self, h1: Any, h2: Any) -> int:
        """Return integer similarity 0-100. 100 = identical. Uses 256-bit hash."""
        max_distance: int = h1.hash.size  # 256 for hash_size=16
        distance: int = h1 - h2
        return round((1 - distance / max_distance) * 100)

    # ------------------------------------------------------------------ #
    # Signature builders                                                    #
    # ------------------------------------------------------------------ #

    def image_signature(
        self, path: Path, *, cancel_token: CancellationToken | None = None
    ) -> _ImageSig | None:
        """Return phash + mean_rgb + path for an image, or None on failure."""
        try:
            self._check_cancelled(cancel_token)
            import imagehash

            with open_image(path) as img:
                self._check_cancelled(cancel_token)
                if img is None:
                    return None
                ph = imagehash.phash(img, hash_size=_PHASH_SIZE)
                self._check_cancelled(cancel_token)
                mean_color = _mean_rgb_of_image(img)
                return _ImageSig(phash=ph, mean_rgb=mean_color, path=str(path))
        except DuplicateCheckCancelled:
            raise
        except Exception as exc:
            logger.debug("image_signature failed", path=str(path), error=str(exc))
            return None

    def video_signature(
        self, path: Path, *, cancel_token: CancellationToken | None = None
    ) -> _VideoSig | None:
        """Sample frames via ffmpeg; return per-frame (phash, mean_rgb).

        Returns None if the file is unreadable, ffmpeg is unavailable, or no
        frames could be extracted.

        Frame alignment: both the original and a candidate are sampled at the
        same interior fractions of duration, so scaled/re-encoded copies of the
        same footage will produce highly similar hashes.  This is **not** robust
        to large trims or offsets — an accepted limitation.
        """
        self._check_cancelled(cancel_token)
        duration = probe_duration(path)
        if duration is None or duration <= 0:
            return None
        import imagehash

        # A failed extraction stores None (not a skip) so frame i always maps to
        # the same duration fraction across signatures — otherwise one failed
        # frame would shift every later comparison onto the wrong timestamp.
        frames: list[tuple[Any, tuple[float, float, float] | None] | None] = []
        for frac in sample_fractions(VIDEO_SAMPLE_COUNT):
            self._check_cancelled(cancel_token)
            img = extract_frame(path, duration * frac)
            if img is None:
                frames.append(None)
                continue
            try:
                ph = imagehash.phash(img, hash_size=_PHASH_SIZE)
                mean_color = _mean_rgb_of_image(img)
                frames.append((ph, mean_color))
            finally:
                img.close()
        if not any(f is not None for f in frames):
            return None
        return _VideoSig(frames=frames, path=str(path))

    def video_similarity(self, a: _VideoSig, b: _VideoSig) -> int:
        """Return 0-100 perceptual similarity between two video signatures.

        Frames are compared by sample index (both sampled at the same fractions).
        A frame contributes its phash similarity **only** when the two frames'
        mean colours are close; otherwise it contributes 0.  This means solid-red
        vs solid-green clips score ~0, while scaled/re-encoded copies score ~100.
        """
        n = min(len(a.frames), len(b.frames))
        total = 0
        compared = 0
        for i in range(n):
            fa, fb = a.frames[i], b.frames[i]
            # A frame that failed to extract on either side carries no signal —
            # skip the pair rather than penalising (or rewarding) the match.
            if fa is None or fb is None:
                continue
            (pa, ca), (pb, cb) = fa, fb
            compared += 1
            if (
                ca is not None
                and cb is not None
                and _color_distance(ca, cb) > _COLOR_DISTANCE_THRESHOLD
            ):
                total += 0
            else:
                total += self.similarity_percent(pa, pb)
        if compared == 0:
            return 0
        return round(total / compared)

    # ------------------------------------------------------------------ #
    # Internal matching helpers                                             #
    # ------------------------------------------------------------------ #

    def _best_image_match(
        self,
        sig: _ImageSig,
        known: DuplicateRegistry,
        threshold: int,
    ) -> DuplicateMatch | None:
        """Return the best perceptual match for *sig* among *known*, or None.

        A colour pre-check skips stored signatures whose mean colour differs too
        much (two very differently-coloured images cannot be perceptual
        duplicates regardless of phash). The first-registered signature is the
        kept "original"; the returned match points back at it. Keeper selection
        (keep the highest-resolution copy) is handled upstream by processing
        files in descending ``quality_key`` order, so the stored signature is
        already the best copy of its group.
        """
        best_similarity = -1
        best: _ImageSig | None = None
        for position in known.image_candidates(sig.phash, self.threshold_radius(threshold)):
            stored = known.images[position]
            if (
                sig.mean_rgb is not None
                and stored.mean_rgb is not None
                and _color_distance(sig.mean_rgb, stored.mean_rgb) > _COLOR_DISTANCE_THRESHOLD
            ):
                continue
            sim = self.similarity_percent(sig.phash, stored.phash)
            if sim >= threshold and sim > best_similarity:
                best_similarity = sim
                best = stored

        if best is None:
            return None
        return DuplicateMatch(True, "perceptual", best_similarity, best.path)

    def _best_video_match(
        self,
        sig: _VideoSig,
        known: DuplicateRegistry,
        threshold: int,
    ) -> DuplicateMatch | None:
        """Return the best perceptual match for *sig* among *known*, or None.

        Mirrors ``_best_image_match`` using frame-wise video similarity.
        """
        best_similarity = -1
        best: _VideoSig | None = None
        for position in known.video_candidates(sig.frames, self.threshold_radius(threshold)):
            stored = known.videos[position]
            sim = self.video_similarity(sig, stored)
            if sim >= threshold and sim > best_similarity:
                best_similarity = sim
                best = stored

        if best is None:
            return None
        return DuplicateMatch(True, "perceptual", best_similarity, best.path)

    @staticmethod
    @lru_cache(maxsize=128)
    def threshold_radius(threshold: int) -> int:
        """Largest Hamming distance that can round to the configured similarity."""
        return max(
            distance
            for distance in range(_PHASH_SIZE * _PHASH_SIZE + 1)
            if round((1 - distance / (_PHASH_SIZE * _PHASH_SIZE)) * 100) >= threshold
        )

    # ------------------------------------------------------------------ #
    # Static helpers                                                        #
    # ------------------------------------------------------------------ #

    @staticmethod
    def compute_hash(
        file_path: Path,
        algorithm: str = "sha256",
        *,
        cancel_token: CancellationToken | None = None,
    ) -> str:
        """Compute a hex digest of *file_path* using the given algorithm."""
        h = hashlib.new(algorithm)
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                DuplicateService._check_cancelled(cancel_token)
                h.update(chunk)
        return h.hexdigest()

    @staticmethod
    def _is_image(file_path: Path) -> bool:
        return is_image(file_path)

    @staticmethod
    def _is_video(file_path: Path) -> bool:
        return is_video(file_path)

    def _sha256(self, path: Path) -> str:
        return self.compute_hash(path, "sha256")

    @staticmethod
    def _check_cancelled(cancel_token: CancellationToken | None) -> None:
        if cancel_token is not None and cancel_token.is_set():
            raise DuplicateCheckCancelled


def quality_processing_order(
    files: list[Path],
    config: Config,
    duplicates: DuplicateService | None,
    cancel_event: asyncio.Event | CancellationToken | None = None,
    task: Task | None = None,
) -> list[int]:
    """Return indices into *files* in the order to process them.

    Shared by SortingService and PreviewService so keeper selection cannot
    drift between the sort and its preview. When perceptual de-dup is active,
    the order is by descending ``quality_key`` (pixels, then size) so the best
    copy of every duplicate group is seen — and therefore kept — first. The
    sort is stable, so equal-quality files (including byte-identical exact
    duplicates) keep their first-seen order. Otherwise the original order is
    preserved, and no per-file dimension probing is done.

    This reads image headers, so it must run off the event loop (dispatched
    via ``asyncio.to_thread``); it honours *cancel_event* by bailing to the
    identity order so the caller's loop can stop promptly. When a ``task`` is
    supplied, reports incremental "ranking" progress so this header-reading
    pre-pass doesn't sit at a frozen 0%.
    """
    if (
        duplicates is None
        or not config.remove_duplicates
        or not config.duplicate_perceptual_enabled
    ):
        return list(range(len(files)))
    total = len(files)
    if task is not None:
        task.transition("ranking", total=total)
    keys: list[tuple[int, int]] = []
    for i, f in enumerate(files):
        if cancel_event is not None and cancel_event.is_set():
            return list(range(len(files)))
        keys.append(duplicates.quality_key(f))
        if task is not None:
            task.update_progress(i + 1)
    return sorted(range(len(files)), key=lambda i: keys[i], reverse=True)


def destination_keeper_still_holds(keeper: Path, expected_sha256: str | None) -> bool:
    """Whether the indexed destination keeper still has the bytes it was indexed with.

    Returns `False` for every uncertainty — missing, unreadable, a symlink, or
    no recorded digest to compare against. The consequence of a wrong `False` is
    that a file gets sorted normally, which is the outcome the user asked for
    anyway. The consequence of a wrong `True` is a file that never arrives and a
    report saying it was already there.
    """
    if not expected_sha256:
        return False
    try:
        if keeper.is_symlink() or not keeper.is_file():
            return False
        version = source_fingerprint(keeper)
        digest, _size = stream_sha256(keeper)
        return bool(digest == expected_sha256) and version == source_fingerprint(keeper)
    except OSError:
        return False
