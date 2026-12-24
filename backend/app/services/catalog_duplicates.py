"""Duplicate lookup that lives on disk instead of in the process.

An in-memory registry is fine until the destination has two million files, at
which point it is the reason the app dies. Everything here answers the same
questions from the persistent catalog, in bounded pages, using indexes.

The perceptual side uses the pigeonhole principle rather than a heuristic: two
signatures within Hamming distance *d* must agree exactly on at least one of
*k* bands whenever *k > d*, so querying the bands finds every true match. When a
threshold is loose enough to break that guarantee, the query says so — it
reports degraded selectivity and scans, instead of quietly missing pairs.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from app.core.catalog_schema import FINGERPRINT_VERSION, HASH_EXTRACTOR_VERSION
from app.core.logging_config import get_logger
from app.services.catalog import (
    FileRecord,
    MediaCatalog,
    _to_record,
)

if TYPE_CHECKING:
    from app.services.duplicate_service import DuplicateRegistry

logger = get_logger(__name__)

RootRole = Literal["input", "reference", "destination"]

#: Bands the signature is split into. Four bands make exact-band lookup exact
#: for distances up to three, which covers every threshold the UI offers.
SIGNATURE_BANDS = 4

#: Videos are stored under their own signature kind, never mixed with images.
#: The two carry different widths (a video's is the concatenation of five frame
#: hashes) and, more importantly, need different distance thresholds — so
#: keeping them apart means a video's looser threshold can never loosen an
#: image lookup.
VIDEO_SIGNATURE_KIND = "vphash"
IMAGE_SIGNATURE_KIND = "phash"

#: Bit distance below which two videos are the same footage. Measured on
#: ffmpeg-generated clips of 1,280-bit signatures (five 256-bit frame hashes):
#:
#:     0   remux / stream copy
#:    10   same size, heavy re-compression (crf 35)
#:    18   half resolution
#:    44   half resolution and a different frame rate
#:   635   unrelated (solid colour)
#:   678   unrelated (test pattern)
#:
#: Unrelated pairs sit near 640, which is exactly what half of 1,280 random bits
#: should be. 96 leaves better than twice the headroom over the worst duplicate
#: measured and stays far below anything unrelated. It is deliberately not the
#: image threshold: frame sampling introduces timing jitter that pixel noise in
#: a re-saved photograph does not.
VIDEO_MAX_DISTANCE = 96

DEFAULT_PAGE_SIZE = 500

#: Indexes the duplicate queries need. Created on first use rather than in the
#: base schema so an existing catalog gains them without a migration step.
#: These cover 4-character bands, i.e. a 16-character signature; wider ones get
#: their indexes from `_ensure_band_width` when a query first asks for them,
#: because an expression index is only used when it matches the query's
#: expression exactly.
_BAND_INDEXES = tuple(
    f"CREATE INDEX IF NOT EXISTS idx_signatures_band{band} "
    f"ON signatures(kind, substr(value, {band * 4 + 1}, 4))"
    for band in range(SIGNATURE_BANDS)
)


def _index_name(statement: str) -> str:
    return statement.removeprefix("CREATE INDEX IF NOT EXISTS ").split(" ", 1)[0]


def _band_index_statements(width: int) -> tuple[str, ...]:
    if width == 4:
        return _BAND_INDEXES
    return tuple(
        f"CREATE INDEX IF NOT EXISTS idx_signatures_w{width}_band{band} "
        f"ON signatures(kind, substr(value, {band * width + 1}, {width}))"
        for band in range(SIGNATURE_BANDS)
    )


@dataclass(frozen=True)
class DuplicateCandidate:
    """One catalogued file offered as a possible match, with its evidence."""

    record: FileRecord
    role: RootRole
    sha256: str | None = None
    signature: str | None = None
    distance: int | None = None

    @property
    def is_reference(self) -> bool:
        return self.role == "reference"


@dataclass
class LookupTelemetry:
    """What the query had to do, so a slow library can explain itself.

    ``degraded`` and ``signature_malformed`` are deliberately separate, because
    the two conditions that disable the band fast path are not the same kind of
    problem and must not have the same consequence:

    * A **loose threshold** (``max_distance >= SIGNATURE_BANDS``) costs a full
      scan. Every signature is examined and every distance is still computed
      exactly, so recall is *complete* — this is the most trustworthy answer the
      index can give, merely the slowest. It must not lower anyone's confidence.
    * A **malformed signature** (the wrong number of bands) means the anchor is
      not the shape the comparison assumes, so the distances themselves cannot
      be trusted. That is a correctness problem, and it is the only one that
      should reduce confidence.

    Collapsing these into one flag reads "we scanned everything" as "we do not
    know how good this is" — exactly backwards for the exhaustive case.
    """

    buckets_queried: int = 0
    candidates_examined: int = 0
    candidates_returned: int = 0
    #: The band fast path was unavailable and a full scan ran. A cost signal.
    degraded: bool = False
    degraded_reason: str | None = None
    #: The anchor signature is not the expected width, so distances computed
    #: against it are not trustworthy. A correctness signal.
    signature_malformed: bool = False
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SignatureEntry:
    """One file's signature, and its content hash while that is still current."""

    file_id: int
    value: str
    sha256: str | None


class SignaturePool:
    """Every signature of one kind in memory, to compare all of them with each other.

    One database query per file is fine for a question about one file. Grouping a
    library asks it for every file, and a loose threshold makes each of those
    queries read the whole table. A signature takes a few dozen bytes, so 100,000
    of them are a small price.
    """

    def __init__(self, entries: Iterable[SignatureEntry]) -> None:
        self.entries = list(entries)
        self._bits: dict[int, int] = {}
        self._bands: dict[tuple[int, str], list[int]] = {}
        self._by_width: dict[int, list[int]] = {}
        self._packed: dict[int, Any] = {}
        for position, entry in enumerate(self.entries):
            try:
                self._bits[position] = int(entry.value, 16)
            except ValueError:
                continue
            self._by_width.setdefault(len(entry.value), []).append(position)
            for band in enumerate(_bands(entry.value)):
                self._bands.setdefault(band, []).append(position)

    def within(self, position: int, max_distance: int) -> list[tuple[int, int]]:
        """(position, distance) of every entry this close, oldest file first."""
        bits = self._bits.get(position)
        if bits is None:
            return []
        value = self.entries[position].value
        bands = _bands(value)
        if bands and max_distance < SIGNATURE_BANDS:
            possible = {other for band in enumerate(bands) for other in self._bands[band]}
            distances = (
                (other, (bits ^ self._bits[other]).bit_count())
                for other in sorted(possible)
                if len(self.entries[other].value) == len(value)
            )
            return [item for item in distances if item[1] <= max_distance]
        return self._compare_all(bits, len(value), max_distance)

    def _compare_all(self, bits: int, width: int, max_distance: int) -> list[tuple[int, int]]:
        import numpy as np

        size = (width + 1) // 2
        positions = self._by_width[width]
        packed = self._packed.get(width)
        if packed is None:
            joined = b"".join(self._bits[position].to_bytes(size) for position in positions)
            packed = np.frombuffer(joined, dtype=np.uint8).reshape(len(positions), size)
            self._packed[width] = packed
        anchor = np.frombuffer(bits.to_bytes(size), dtype=np.uint8)
        distances = np.bitwise_count(packed ^ anchor).sum(axis=1, dtype=np.int64)
        return [
            (positions[found], int(distances[found]))
            for found in np.flatnonzero(distances <= max_distance)
        ]


class CatalogDuplicateIndex:
    """Exact and perceptual lookup over the persistent catalog."""

    def __init__(self, catalog: MediaCatalog, *, page_size: int = DEFAULT_PAGE_SIZE) -> None:
        self.catalog = catalog
        self.page_size = page_size
        #: Band widths this instance has created indexes for. 4 comes free with
        #: the static set below.
        self._indexed_widths: set[int] = set()
        self._ensure_indexes()

    def _create_missing(self, statements: Sequence[str]) -> None:
        """Create the indexes that do not exist yet.

        Looking first matters: a page of groups is a read, and taking the write
        lock for it made it wait for, or fail against, a running scan.
        """
        present = {
            str(row[0])
            for row in self.catalog._connection.execute(  # noqa: SLF001 - same package boundary
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
        missing = [text for text in statements if _index_name(text) not in present]
        if not missing:
            return
        with self.catalog.transaction() as connection:
            for statement in missing:
                connection.execute(statement)

    def _ensure_indexes(self) -> None:
        self._create_missing(
            [
                *_BAND_INDEXES,
                "CREATE INDEX IF NOT EXISTS idx_signatures_kind ON signatures(kind, file_id)",
            ]
        )
        self._indexed_widths.add(4)

    def _ensure_band_width(self, width: int) -> None:
        """Index this band width, so the lookup below is a seek and not a scan."""
        if width in self._indexed_widths:
            return
        self._create_missing(_band_index_statements(width))
        self._indexed_widths.add(width)

    # ------------------------------------------------------------------ #
    # Exact                                                               #
    # ------------------------------------------------------------------ #

    def exact_matches(
        self,
        sha256: str,
        *,
        roles: Sequence[RootRole] = ("destination", "reference"),
        limit: int | None = None,
    ) -> list[DuplicateCandidate]:
        """Every present file with this content, in the roles asked for.

        The hash is compared against the fingerprint it was computed from, so a
        file that changed since it was hashed simply does not match — a stale
        row can never make two different files look identical.
        """
        placeholders = ",".join("?" for _ in roles) or "''"
        rows = self.catalog._connection.execute(  # noqa: SLF001 - same package boundary
            f"""
            SELECT f.*, r.role, h.sha256
              FROM files f
              JOIN file_hashes h ON h.file_id = f.file_id
              JOIN roots r ON r.root_id = f.root_id
             WHERE h.sha256 = ?
               AND h.fingerprint = f.fingerprint
               AND f.fingerprint_version = ?
               AND f.missing_since_generation IS NULL
               AND (f.unit_id IS NULL OR f.unit_primary = 1)
               AND r.role IN ({placeholders})
             ORDER BY f.file_id
             LIMIT ?
            """,
            (sha256, FINGERPRINT_VERSION, *roles, limit or self.page_size),
        ).fetchall()
        return [_candidate(row) for row in rows]

    def has_exact_match(self, sha256: str, *, roles: Sequence[RootRole] = ("destination",)) -> bool:
        return bool(self.exact_matches(sha256, roles=roles, limit=1))

    def iter_exact_groups(
        self,
        *,
        roles: Sequence[RootRole] = ("input", "destination", "reference"),
        minimum_size: int = 2,
    ) -> Iterator[tuple[str, list[DuplicateCandidate]]]:
        """Walk content-identical groups without materializing the library.

        Groups are produced one at a time by an indexed scan of the hash table;
        only the members of the current group are ever resident.
        """
        placeholders = ",".join("?" for _ in roles) or "''"
        cursor = self.catalog._connection.execute(  # noqa: SLF001
            f"""
            SELECT f.*, r.role, h.sha256
              FROM file_hashes h
              JOIN files f ON f.file_id = h.file_id
              JOIN roots r ON r.root_id = f.root_id
             WHERE h.fingerprint = f.fingerprint
               AND f.fingerprint_version = ?
               AND f.missing_since_generation IS NULL
               AND (f.unit_id IS NULL OR f.unit_primary = 1)
               AND r.role IN ({placeholders})
             ORDER BY h.sha256, f.file_id
            """,
            (FINGERPRINT_VERSION, *roles),
        )
        current_hash: str | None = None
        members: list[DuplicateCandidate] = []
        for row in cursor:
            row_hash = str(row["sha256"])
            if row_hash != current_hash:
                if current_hash is not None and len(members) >= minimum_size:
                    yield current_hash, members
                current_hash, members = row_hash, []
            members.append(_candidate(row))
        if current_hash is not None and len(members) >= minimum_size:
            yield current_hash, members

    # ------------------------------------------------------------------ #
    # Perceptual                                                          #
    # ------------------------------------------------------------------ #

    def perceptual_candidates(
        self,
        signature: str,
        *,
        max_distance: int,
        kind: str = "phash",
        roles: Sequence[RootRole] = ("destination", "reference"),
        limit: int | None = None,
        telemetry: LookupTelemetry | None = None,
    ) -> list[DuplicateCandidate]:
        """Signatures within *max_distance*, found by band lookup where possible.

        Every returned candidate has had its full distance recomputed, so the
        band query only ever decides what to *examine* — never what matches.
        """
        telemetry = telemetry or LookupTelemetry()
        limit = limit or self.page_size
        bands = _bands(signature)
        malformed = len(bands) != SIGNATURE_BANDS
        if malformed or max_distance >= SIGNATURE_BANDS:
            # Beyond this the pigeonhole guarantee no longer holds, so the only
            # honest options are a full scan or a wrong answer.
            telemetry.degraded = True
            # Two different causes land here and the cure differs: one is a
            # caller's threshold, the other is the width of every signature the
            # producer writes. Naming the wrong one sends a profiler after the
            # wrong knob — and only the second is a reason to distrust a result.
            telemetry.signature_malformed = malformed
            telemetry.degraded_reason = (
                f"signature of {len(signature)} characters does not divide into "
                f"{SIGNATURE_BANDS} bands; every signature was examined"
                if malformed
                else "threshold too loose for band lookup; every signature was examined"
            )
            rows = self._scan_signatures(kind, roles)
        else:
            telemetry.buckets_queried = SIGNATURE_BANDS
            self._ensure_band_width(len(bands[0]))
            rows = self._band_rows(bands, kind, roles)

        results: list[DuplicateCandidate] = []
        seen: set[int] = set()
        for row in rows:
            telemetry.candidates_examined += 1
            candidate_signature = str(row["value"])
            distance = hamming(signature, candidate_signature)
            if distance is None or distance > max_distance:
                continue
            record = _to_record(row)
            if record.file_id in seen:
                continue
            seen.add(record.file_id)
            results.append(
                DuplicateCandidate(
                    record=record,
                    role=str(row["role"]),  # type: ignore[arg-type]
                    signature=candidate_signature,
                    distance=distance,
                )
            )
            if len(results) >= limit:
                telemetry.notes.append("result page was filled before the scan finished")
                break
        results.sort(key=lambda item: (item.distance or 0, item.record.file_id))
        telemetry.candidates_returned = len(results)
        return results

    def signature_pool(self, kind: str, roles: Sequence[RootRole]) -> SignaturePool:
        """Every current signature at once, for a caller that compares all of them."""
        placeholders = ",".join("?" for _ in roles) or "''"
        rows = self.catalog._connection.execute(  # noqa: SLF001
            f"""
            SELECT f.file_id, s.value, h.sha256
              FROM signatures s
              JOIN files f ON f.file_id = s.file_id
              JOIN roots r ON r.root_id = f.root_id
              LEFT JOIN file_hashes h ON h.file_id = f.file_id
                   AND h.fingerprint = f.fingerprint AND h.extractor_version = ?
             WHERE s.kind = ?
               AND s.fingerprint = f.fingerprint
               AND f.fingerprint_version = ?
               AND f.missing_since_generation IS NULL
               AND (f.unit_id IS NULL OR f.unit_primary = 1)
               AND r.role IN ({placeholders})
             ORDER BY f.file_id
            """,
            (HASH_EXTRACTOR_VERSION, kind, FINGERPRINT_VERSION, *roles),
        )
        return SignaturePool(
            SignatureEntry(int(row["file_id"]), str(row["value"]), row["sha256"]) for row in rows
        )

    def candidate(self, entry: SignatureEntry, distance: int) -> DuplicateCandidate:
        """The full record behind one entry of a signature pool."""
        row = self.catalog._connection.execute(  # noqa: SLF001
            "SELECT f.*, r.role FROM files f JOIN roots r ON r.root_id = f.root_id "
            "WHERE f.file_id = ?",
            (entry.file_id,),
        ).fetchone()
        return DuplicateCandidate(
            record=_to_record(row),
            role=str(row["role"]),  # type: ignore[arg-type]
            signature=entry.value,
            distance=distance,
        )

    def _band_rows(
        self,
        bands: Sequence[str],
        kind: str,
        roles: Sequence[RootRole],
    ) -> sqlite3.Cursor:
        placeholders = ",".join("?" for _ in roles) or "''"
        width = len(bands[0])
        branches: list[str] = []
        parameters: list[object] = []
        for index, band in enumerate(bands):
            branches.append(
                f"""
                SELECT s.file_id
                  FROM signatures s
                  JOIN files f ON f.file_id = s.file_id
                  JOIN roots r ON r.root_id = f.root_id
                 WHERE s.kind = ?
                   AND substr(s.value, {index * width + 1}, {width}) = ?
                   AND s.fingerprint = f.fingerprint
                   AND f.fingerprint_version = ?
                   AND f.missing_since_generation IS NULL
                   AND (f.unit_id IS NULL OR f.unit_primary = 1)
                   AND r.role IN ({placeholders})
                """
            )
            parameters.extend((kind, band, FINGERPRINT_VERSION, *roles))
        # UNION (not UNION ALL) makes SQLite deduplicate the four band hits
        # before any file row becomes a Python object.
        candidate_query = " UNION ".join(branches)
        return self.catalog._connection.execute(  # noqa: SLF001
            f"""
            WITH candidates(file_id) AS ({candidate_query})
            SELECT f.*, r.role, s.value
              FROM candidates c
              -- CROSS JOIN keeps this order. Left to itself SQLite reads every
              -- signature and looks each one up among the few candidates.
              CROSS JOIN signatures s ON s.file_id = c.file_id AND s.kind = ?
              JOIN files f ON f.file_id = c.file_id
              JOIN roots r ON r.root_id = f.root_id
             ORDER BY f.file_id
            """,
            (*parameters, kind),
        )

    def _scan_signatures(self, kind: str, roles: Sequence[RootRole]) -> sqlite3.Cursor:
        placeholders = ",".join("?" for _ in roles) or "''"
        return self.catalog._connection.execute(  # noqa: SLF001
            f"""
            SELECT f.*, r.role, s.value
              FROM signatures s
              JOIN files f ON f.file_id = s.file_id
              JOIN roots r ON r.root_id = f.root_id
             WHERE s.kind = ?
               AND s.fingerprint = f.fingerprint
               AND f.fingerprint_version = ?
               AND f.missing_since_generation IS NULL
               AND (f.unit_id IS NULL OR f.unit_primary = 1)
               AND r.role IN ({placeholders})
             ORDER BY f.file_id
            """,
            (kind, FINGERPRINT_VERSION, *roles),
        )


# ---------------------------------------------------------------------- #
# Helpers                                                                 #
# ---------------------------------------------------------------------- #


def _candidate(row: sqlite3.Row) -> DuplicateCandidate:
    keys = row.keys()
    return DuplicateCandidate(
        record=_to_record(row),
        role=str(row["role"]),  # type: ignore[arg-type]
        sha256=str(row["sha256"]) if "sha256" in keys else None,
    )


def _bands(signature: str) -> tuple[str, ...]:
    """Split a signature into four equal bands, whatever its width.

    The pigeonhole guarantee is about the *number* of bands, not their size: if
    two signatures differ by fewer bits than there are bands, at least one band
    must be identical, so an equality lookup on that band cannot miss a match.
    That holds for a 64-bit signature in 4-character bands and for the 256-bit
    one the image extractor produces in 16-character bands alike.
    """
    width, remainder = divmod(len(signature), SIGNATURE_BANDS)
    if width == 0 or remainder:
        return ()
    return tuple(signature[index * width : (index + 1) * width] for index in range(SIGNATURE_BANDS))


def hamming(left: str, right: str) -> int | None:
    """Bit distance between two hex signatures, or ``None`` if incomparable."""
    if len(left) != len(right):
        return None
    try:
        return bin(int(left, 16) ^ int(right, 16)).count("1")
    except ValueError:
        return None


def catalog_backed_registry(
    index: CatalogDuplicateIndex,
    *,
    roles: Sequence[RootRole] = ("destination", "reference"),
) -> DuplicateRegistry:
    """A destination registry that answers from disk instead of from memory.

    The returned registry is API-compatible with the materialized one, so the
    duplicate service does not know or care which it was handed — but this one
    never loads a two-million-row index into the process to answer one question.
    """
    from app.services.duplicate_service import DuplicateRegistry

    def lookup(sha256: str) -> str | None:
        matches = index.exact_matches(sha256, roles=roles, limit=1)
        if not matches:
            return None
        record = matches[0].record
        return f"{record.root_id}/{record.relative_path}"

    return DuplicateRegistry(exact_lookup=lookup)
