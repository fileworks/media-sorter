"""Catalog indexing uses the same canonical roots as preview and execution."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.core.library_profiles import LibraryProfile, LibraryRoot
from app.core.library_validation import validate_library_profile
from app.services import catalog_indexing, discovery
from app.services.catalog import bounded_sample_sha256
from app.services.catalog_indexing import index_library_roots
from app.services.catalog_location import open_catalog


def test_index_records_canonical_root_when_configured_path_is_an_alias(tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    (media / "photo.jpg").write_bytes(b"not-an-image-but-still-indexable")
    alias = tmp_path / "media-alias"
    try:
        alias.symlink_to(media, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"directory symlinks are unavailable: {error}")

    profile = LibraryProfile(roots=[LibraryRoot(root_id="input", role="input", path=str(alias))])
    library = validate_library_profile(profile, require_destination=False)

    assert index_library_roots(library, data_dir=tmp_path / "state") == {"input": 1}
    with open_catalog(profile.catalog, data_dir=tmp_path / "state") as catalog:
        assert catalog.root_path("input") == media.resolve()
        assert [record.relative_path for record in catalog.iter_files("input")] == ["photo.jpg"]


def test_a_hidden_edit_is_found_without_a_change_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """exFAT and some network drives do not say when a file last changed."""
    monkeypatch.setattr(
        discovery, "change_evidence", lambda path: (None, bounded_sample_sha256(path))
    )
    root = tmp_path / "input"
    root.mkdir()
    for name in ("a.jpg", "b.jpg"):
        (root / name).write_bytes(b"x" * 30_000)
        os.utime(root / name, (1_700_000_000, 1_700_000_000))
    profile = LibraryProfile(roots=[LibraryRoot(root_id="input", role="input", path=str(root))])
    library = validate_library_profile(profile, require_destination=False)

    def digests() -> set[str | None]:
        index_library_roots(library, data_dir=tmp_path / "state")
        with open_catalog(profile.catalog, data_dir=tmp_path / "state") as catalog:
            return {catalog.hash_for(record) for record in catalog.iter_files("input")}

    assert len(digests()) == 1
    with (root / "b.jpg").open("r+b") as stream:
        stream.seek(15_000)
        stream.write(b"y")
    os.utime(root / "b.jpg", (1_700_000_000, 1_700_000_000))
    assert len(digests()) == 2

    # What cannot be read again is not vouched for by what was read before.
    def locked(path: Path) -> str:
        raise PermissionError(path)

    monkeypatch.setattr(catalog_indexing, "_sha256_of", locked)
    assert digests() == {None}
