"""Groups come from the catalog, carry their evidence, and admit what is unknown."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from random import Random
from typing import Any

import pytest

from app.services.catalog import MediaCatalog, ObservedFile
from app.services.catalog_duplicates import CatalogDuplicateIndex, SignaturePool
from app.services.duplicate_grouping import burst_groups, exact_groups, similar_groups


@pytest.fixture()
def catalog(tmp_path: Path) -> Iterator[MediaCatalog]:
    with MediaCatalog(tmp_path / "catalog.db") as opened:
        opened.register_root("input", tmp_path / "input", role="input")
        opened.register_root("dest", tmp_path / "dest", role="destination")
        opened.register_root("ref", tmp_path / "library", role="reference")
        yield opened


def add(
    catalog: MediaCatalog,
    root_id: str,
    name: str,
    *,
    sha256: str | None = None,
    signature: str | None = None,
    size: int = 100,
    facts: dict[str, Any] | None = None,
) -> Any:
    generation = catalog.begin_generation(root_id)
    [record] = catalog.observe(
        root_id,
        generation,
        [ObservedFile(name, size, 1_000, file_identity=f"{root_id}:{name}")],
    )
    catalog.finish_generation(generation, "partial")
    if sha256:
        catalog.store_hash(record, sha256)
    if signature:
        catalog.store_signature(record, kind="phash", value=signature)
    if facts:
        catalog.store_media_facts(record, **facts)
    return record


class TestExactGroups:
    def test_identical_content_across_roots_forms_one_group(self, catalog: MediaCatalog) -> None:
        add(catalog, "input", "a.jpg", sha256="a" * 64)
        add(catalog, "dest", "a.jpg", sha256="a" * 64)
        add(catalog, "ref", "a.jpg", sha256="a" * 64)

        groups = list(exact_groups(catalog, CatalogDuplicateIndex(catalog)))

        assert len(groups) == 1
        assert {member.role for member in groups[0].members} == {
            "input",
            "destination",
            "reference",
        }

    def test_every_member_carries_high_confidence_hash_evidence(
        self, catalog: MediaCatalog
    ) -> None:
        add(catalog, "input", "a.jpg", sha256="b" * 64)
        add(catalog, "input", "b.jpg", sha256="b" * 64)

        [group] = list(exact_groups(catalog, CatalogDuplicateIndex(catalog)))

        assert all(member.evidence.confidence == "high" for member in group.members)
        assert all(member.evidence.sha256 == "b" * 64 for member in group.members)
        assert "identical content" in group.evidence_summary

    def test_reference_members_are_protected(self, catalog: MediaCatalog) -> None:
        add(catalog, "input", "a.jpg", sha256="c" * 64)
        add(catalog, "ref", "a.jpg", sha256="c" * 64)

        [group] = list(exact_groups(catalog, CatalogDuplicateIndex(catalog)))

        assert group.has_protected_member is True
        assert len(group.mutable_members) == 1

    def test_group_ids_are_stable_across_runs(self, catalog: MediaCatalog) -> None:
        add(catalog, "input", "a.jpg", sha256="d" * 64)
        add(catalog, "input", "b.jpg", sha256="d" * 64)
        index = CatalogDuplicateIndex(catalog)

        first = [group.group_id for group in exact_groups(catalog, index)]
        second = [group.group_id for group in exact_groups(catalog, index)]

        assert first == second

    def test_a_limit_stops_producing_early(self, catalog: MediaCatalog) -> None:
        for digest in ("e", "f"):
            add(catalog, "input", f"{digest}1.jpg", sha256=digest * 64)
            add(catalog, "input", f"{digest}2.jpg", sha256=digest * 64)

        assert len(list(exact_groups(catalog, CatalogDuplicateIndex(catalog), limit=1))) == 1

    def test_unextracted_facts_are_marked_unknown_not_zero(self, catalog: MediaCatalog) -> None:
        add(catalog, "input", "a.jpg", sha256="1" * 64)
        add(catalog, "input", "b.jpg", sha256="1" * 64)

        [group] = list(exact_groups(catalog, CatalogDuplicateIndex(catalog)))

        member = group.members[0]
        assert member.facts.width.known is False
        assert member.facts.width.issue is not None
        assert member.facts.pixels is None

    def test_stored_facts_are_carried_into_the_group(self, catalog: MediaCatalog) -> None:
        add(
            catalog,
            "input",
            "a.jpg",
            sha256="2" * 64,
            facts={"kind": "image", "width": 4000, "height": 3000},
        )
        add(catalog, "input", "b.jpg", sha256="2" * 64)

        [group] = list(exact_groups(catalog, CatalogDuplicateIndex(catalog)))

        measured = next(m for m in group.members if m.relative_path == "a.jpg")
        assert measured.facts.pixels == 12_000_000
        assert measured.facts.media_kind == "image"


class TestSimilarGroups:
    def test_near_matches_form_a_group_with_distance_evidence(self, catalog: MediaCatalog) -> None:
        base = "ffffffffffffffff"
        add(catalog, "input", "a.jpg", signature=base)
        add(catalog, "input", "b.jpg", signature=f"{int(base, 16) ^ 0b11:016x}")

        groups = list(
            similar_groups(
                catalog, CatalogDuplicateIndex(catalog), max_distance=3, roles=("input",)
            )
        )

        assert len(groups) == 1
        distances = {member.evidence.distance for member in groups[0].members}
        assert distances == {0, 2}

    def test_a_lone_file_is_not_a_group(self, catalog: MediaCatalog) -> None:
        add(catalog, "input", "a.jpg", signature="ffffffffffffffff")

        assert (
            list(
                similar_groups(
                    catalog, CatalogDuplicateIndex(catalog), max_distance=3, roles=("input",)
                )
            )
            == []
        )

    def test_many_identical_files_are_compared_once(
        self, catalog: MediaCatalog, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for number in range(50):
            add(catalog, "input", f"{number}.jpg", sha256="1" * 64, signature="f" * 16)
        add(catalog, "input", "other.jpg", sha256="2" * 64, signature="0" * 16)
        asked: list[int] = []
        within = SignaturePool.within

        def counted(self: SignaturePool, position: int, distance: int) -> list[tuple[int, int]]:
            asked.append(position)
            return within(self, position, distance)

        monkeypatch.setattr(SignaturePool, "within", counted)
        index = CatalogDuplicateIndex(catalog)

        assert list(similar_groups(catalog, index, max_distance=3, roles=("input",))) == []
        assert len(asked) == 2

    def test_a_file_is_only_used_as_a_seed_once(self, catalog: MediaCatalog) -> None:
        base = int("ffffffffffffffff", 16)
        for index in range(4):
            add(catalog, "input", f"{index}.jpg", signature=f"{base ^ index:016x}")

        groups = list(
            similar_groups(
                catalog, CatalogDuplicateIndex(catalog), max_distance=3, roles=("input",)
            )
        )

        assert len(groups) == 1
        assert groups[0].member_count == 4

    def test_byte_identical_members_belong_to_the_exact_group_instead(
        self, catalog: MediaCatalog
    ) -> None:
        signature = "ffffffffffffffff"
        add(catalog, "input", "a.jpg", sha256="3" * 64, signature=signature)
        add(catalog, "input", "b.jpg", sha256="3" * 64, signature=signature)

        groups = list(
            similar_groups(
                catalog, CatalogDuplicateIndex(catalog), max_distance=0, roles=("input",)
            )
        )

        assert groups == []

    def test_confidence_falls_off_with_distance(self, catalog: MediaCatalog) -> None:
        base = int("ffffffffffffffff", 16)
        add(catalog, "input", "a.jpg", signature=f"{base:016x}")
        add(catalog, "input", "b.jpg", signature=f"{base ^ 0b111:016x}")

        [group] = list(
            similar_groups(
                catalog, CatalogDuplicateIndex(catalog), max_distance=3, roles=("input",)
            )
        )

        by_distance = {
            member.evidence.distance: member.evidence.confidence for member in group.members
        }
        assert by_distance[0] == "high"
        assert by_distance[3] == "low"

    def test_the_anchor_is_a_member_of_its_own_group(self, catalog: MediaCatalog) -> None:
        base = int("ffffffffffffffff", 16)
        add(catalog, "input", "a.jpg", signature=f"{base:016x}")
        add(catalog, "input", "b.jpg", signature=f"{base ^ 1:016x}")

        [group] = list(
            similar_groups(
                catalog, CatalogDuplicateIndex(catalog), max_distance=2, roles=("input",)
            )
        )

        assert group.anchor_member_id is not None
        assert any(member.member_id == group.anchor_member_id for member in group.members)

    def test_a_large_stack_is_complete(self, catalog: MediaCatalog) -> None:
        generation = catalog.begin_generation("input")
        records = catalog.observe(
            "input",
            generation,
            [ObservedFile(f"{n}.jpg", 1, 1_000, file_identity=str(n)) for n in range(520)],
        )
        for number, record in enumerate(records):
            catalog.store_hash(record, f"{number:064x}")
            catalog.store_signature(record, kind="phash", value="f" * 16)

        [group] = similar_groups(
            catalog, CatalogDuplicateIndex(catalog), max_distance=2, roles=("input",)
        )

        assert group.member_count == 520


class TestGroupingALibrary:
    """7,500 photos took twelve minutes: every one read the whole signature table."""

    @pytest.mark.parametrize(("digits", "max_distance"), [(64, 2), (320, 96), (66, 3)])
    def test_the_pool_agrees_with_the_database(
        self, catalog: MediaCatalog, digits: int, max_distance: int
    ) -> None:
        random = Random(5)
        for number in range(12):
            base = random.getrandbits(digits * 4)
            for copy in range(3):
                flips = sum(1 << bit for bit in random.sample(range(digits * 4), copy * 2))
                add(catalog, "input", f"{number}-{copy}", signature=f"{base ^ flips:0{digits}x}")
        index = CatalogDuplicateIndex(catalog)
        pool = index.signature_pool("phash", ("input",))
        matches = 0

        for position, entry in enumerate(pool.entries):
            found = {
                (pool.entries[other].file_id, distance)
                for other, distance in pool.within(position, max_distance)
            }
            stored = index.perceptual_candidates(
                entry.value, max_distance=max_distance, roles=("input",)
            )
            assert found == {(item.record.file_id, item.distance) for item in stored}
            matches += len(found) - 1
        assert matches > 0

    def test_files_without_a_match_cost_no_query_of_their_own(self, catalog: MediaCatalog) -> None:
        for number in range(40):
            add(catalog, "input", f"{number}", signature=f"{Random(number).getrandbits(256):064x}")
        index = CatalogDuplicateIndex(catalog)
        statements: list[str] = []
        catalog._connection.set_trace_callback(statements.append)  # noqa: SLF001
        assert list(similar_groups(catalog, index, max_distance=2)) == []
        assert len(statements) == 1

    def test_one_lookup_starts_from_its_few_candidates(self, catalog: MediaCatalog) -> None:
        add(catalog, "input", "a", signature="f" * 64)
        index = CatalogDuplicateIndex(catalog)
        statements: list[str] = []
        catalog._connection.set_trace_callback(statements.append)  # noqa: SLF001
        index.perceptual_candidates("f" * 64, max_distance=2)
        catalog._connection.set_trace_callback(None)  # noqa: SLF001
        plan = catalog._connection.execute(f"EXPLAIN QUERY PLAN {statements[-1]}")  # noqa: SLF001
        steps = [str(row["detail"]) for row in plan]
        assert any("signatures_1 (file_id=? AND kind=?)" in step for step in steps), steps


class TestBurstGroups:
    """A burst is a third kind of stack, in the same shape as the other two."""

    @staticmethod
    def _frame(
        catalog: MediaCatalog,
        name: str,
        *,
        second: int,
        signature: str,
        camera: str = "Pixel 9 Pro",
        sha256: str | None = None,
    ) -> Any:
        return add(
            catalog,
            "input",
            name,
            sha256=sha256 or f"{name:0<64}"[:64],
            signature=signature,
            facts={
                "kind": "image",
                "captured_at": f"2025-07-14T18:32:{second:02d}",
                "camera_model": camera,
                "width": 4032,
                "height": 3024,
                "duration_seconds": None,
            },
        )

    def _burst(self, catalog: MediaCatalog, **overrides: Any) -> list[Any]:
        options = {
            "time_window_seconds": 3.0,
            "max_perceptual_distance": 4,
            **overrides,
        }
        return list(burst_groups(catalog, CatalogDuplicateIndex(catalog), **options))

    def test_frames_seconds_apart_from_one_camera_form_one_stack(
        self, catalog: MediaCatalog
    ) -> None:
        self._frame(catalog, "a.jpg", second=0, signature="ff00ff00ff00ff00")
        self._frame(catalog, "b.jpg", second=1, signature="ff00ff00ff00ff01")
        self._frame(catalog, "c.jpg", second=2, signature="ff00ff00ff00ff03")

        [group] = self._burst(catalog)

        assert group.kind == "burst"
        assert group.member_count == 3
        assert group.anchor_member_id is not None
        assert "3 frames within 3s" in group.evidence_summary
        assert "Pixel 9 Pro" in group.evidence_summary

    def test_it_is_the_same_shape_as_an_exact_group(self, catalog: MediaCatalog) -> None:
        self._frame(catalog, "a.jpg", second=0, signature="ff00ff00ff00ff00")
        self._frame(catalog, "b.jpg", second=1, signature="ff00ff00ff00ff01")

        [group] = self._burst(catalog)
        payload = group.model_dump(mode="json")

        # The Review surface renders stacks by `kind` alone, so anything a
        # burst omits here is a field its stack header would render blank.
        assert set(payload) >= {
            "group_id",
            "kind",
            "member_count",
            "total_bytes",
            "members",
            "evidence_summary",
        }
        assert all(member["member_id"] for member in payload["members"])

    def test_a_gap_wider_than_the_window_ends_the_burst(self, catalog: MediaCatalog) -> None:
        self._frame(catalog, "a.jpg", second=0, signature="ff00ff00ff00ff00")
        self._frame(catalog, "b.jpg", second=1, signature="ff00ff00ff00ff01")
        self._frame(catalog, "c.jpg", second=40, signature="ff00ff00ff00ff01")

        [group] = self._burst(catalog)

        assert group.member_count == 2

    def test_a_different_camera_ends_the_burst(self, catalog: MediaCatalog) -> None:
        self._frame(catalog, "a.jpg", second=0, signature="ff00ff00ff00ff00")
        self._frame(catalog, "b.jpg", second=1, signature="ff00ff00ff00ff01", camera="Canon R6")

        assert self._burst(catalog) == []

    def test_frames_that_do_not_look_alike_are_not_a_burst(self, catalog: MediaCatalog) -> None:
        self._frame(catalog, "a.jpg", second=0, signature="0000000000000000")
        self._frame(catalog, "b.jpg", second=1, signature="ffffffffffffffff")

        assert self._burst(catalog) == []

    def test_byte_identical_frames_belong_to_the_exact_group_instead(
        self, catalog: MediaCatalog
    ) -> None:
        shared = "d" * 64
        self._frame(catalog, "a.jpg", second=0, signature="ff00ff00ff00ff00", sha256=shared)
        self._frame(catalog, "b.jpg", second=1, signature="ff00ff00ff00ff00", sha256=shared)

        assert self._burst(catalog) == []
        assert len(list(exact_groups(catalog, CatalogDuplicateIndex(catalog)))) == 1

    def test_a_file_with_no_capture_time_cannot_be_in_a_burst(self, catalog: MediaCatalog) -> None:
        add(catalog, "input", "a.jpg", sha256="e" * 64, signature="ff00ff00ff00ff00")
        self._frame(catalog, "b.jpg", second=1, signature="ff00ff00ff00ff01")

        assert self._burst(catalog) == []

    def test_camera_identity_can_be_waived(self, catalog: MediaCatalog) -> None:
        self._frame(catalog, "a.jpg", second=0, signature="ff00ff00ff00ff00", camera="")
        self._frame(catalog, "b.jpg", second=1, signature="ff00ff00ff00ff01", camera="")

        assert self._burst(catalog, require_camera_identity=True) == []
        assert self._burst(catalog, require_camera_identity=False)[0].member_count == 2

    def test_a_limit_stops_producing_early(self, catalog: MediaCatalog) -> None:
        # Three pairs, a minute apart, so the runs cannot merge into one.
        for pair in range(3):
            self._frame(catalog, f"{pair}a.jpg", second=pair * 20, signature="ff00ff00ff00ff00")
            self._frame(catalog, f"{pair}b.jpg", second=pair * 20 + 1, signature="ff00ff00ff00ff01")

        assert len(self._burst(catalog)) == 3
        assert len(self._burst(catalog, limit=2)) == 2
