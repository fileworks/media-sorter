from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from app.core.config import Config
from app.core.library_profiles import LibraryProfile, LibraryRoot
from app.services.library_audit import AuditScope, LibraryAuditService
from app.services.manifest_execution import execute_manifest


def _jpeg(path: Path, color: tuple[int, int, int] = (20, 40, 60)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (24, 24), color).save(path, format="JPEG")


def test_first_audit_establishes_baseline_and_second_detects_new_divergence(
    tmp_path: Path,
) -> None:
    root = tmp_path / "library"
    file = root / "2024" / "01" / "photo.jpg"
    _jpeg(file)
    service = LibraryAuditService(tmp_path / "state" / "audit.sqlite3")
    before = file.stat()

    first = service.run(root)
    second = service.run(root)
    _jpeg(file, (200, 10, 10))
    third = service.run(root)

    assert first.coverage == "full"
    assert first.baseline_established == 1
    assert not first.findings
    assert second.baseline_established == 0
    assert not second.findings
    divergence = next(item for item in third.findings if item.category == "checksum_divergence")
    assert divergence.newly_appeared
    assert "differs from the recorded audit baseline" in divergence.evidence
    assert before.st_mode == file.stat().st_mode


def test_audit_classifies_structure_extension_and_missing_companion(tmp_path: Path) -> None:
    root = tmp_path / "library"
    photo = root / "photo.jpg"
    sidecar = root / "photo.xmp"
    _jpeg(photo)
    sidecar.write_text("<xmp />")
    invalid = root / "broken.jpg"
    invalid.write_bytes(b"not an image")
    mismatch = root / "wrong.jpg"
    Image.new("RGB", (8, 8)).save(mismatch, format="PNG")
    service = LibraryAuditService(tmp_path / "state" / "audit.sqlite3")

    first = service.run(root)
    sidecar.unlink()
    second = service.run(root)
    categories = {item.category for item in first.findings}

    assert "structurally_invalid" in categories
    assert "content_extension_mismatch" in categories
    assert any(item.category == "missing_companion" for item in second.findings)


def test_a_multi_picture_jpeg_is_not_a_mismatch(tmp_path: Path) -> None:
    """Phones store portrait and HDR photos as MPO data under a `.jpg` name."""
    root = tmp_path / "library"
    root.mkdir()
    frames = [Image.new("RGB", (16, 16), color) for color in ("red", "blue")]
    for name in ("phone.jpg", "phone.jpeg", "wrong.png"):
        frames[0].save(root / name, format="MPO", save_all=True, append_images=frames[1:])
    with Image.open(root / "phone.jpg") as image:
        assert image.format == "MPO"

    report = LibraryAuditService(tmp_path / "state" / "audit.sqlite3").run(root)

    mismatches = [i for i in report.findings if i.category == "content_extension_mismatch"]
    assert [(item.relative_path, item.suggested_path) for item in mismatches] == [
        ("wrong.png", "wrong.jpg")
    ]


def test_sample_scope_is_deterministic_and_never_claims_full_coverage(tmp_path: Path) -> None:
    root = tmp_path / "library"
    for index in range(40):
        _jpeg(root / f"{index:03d}.jpg", (index, index, index))
    service = LibraryAuditService(tmp_path / "state" / "audit.sqlite3")
    scope = AuditScope(sample_proportion=0.25, sample_seed="fixture")

    first = service.run(root, scope=scope)
    second = service.run(root, scope=scope)

    assert first.coverage == second.coverage == "sample"
    assert first.scanned_files == second.scanned_files
    assert 0 < first.scanned_files < 40
    assert "sha256" in first.selection_method


def test_cancellation_retains_partial_report(tmp_path: Path) -> None:
    root = tmp_path / "library"
    for index in range(6):
        _jpeg(root / f"{index}.jpg")
    service = LibraryAuditService(tmp_path / "state" / "audit.sqlite3")
    calls = 0

    def cancel() -> bool:
        nonlocal calls
        calls += 1
        return calls > 4

    report = service.run(root, cancel=cancel)

    assert report.cancelled
    assert report.coverage == "partial"
    assert service.get(report.audit_id) == report


def test_audit_fixture_matrix_classifies_unreadable_and_misplaced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "library"
    current_year = str(datetime.now().year)
    unreadable = root / "unreadable.jpg"
    misplaced = root / "wrong-year" / "misplaced.jpg"
    intact = root / current_year / "intact.jpg"
    _jpeg(unreadable)
    _jpeg(misplaced)
    _jpeg(intact)
    original_hash = __import__(
        "app.services.library_audit",
        fromlist=["stream_sha256"],
    ).stream_sha256

    def guarded_hash(path: Path) -> str:
        if path == unreadable:
            raise PermissionError("fixture permission refusal")
        return original_hash(path)  # type: ignore[no-any-return]  # the wrapped original is untyped

    monkeypatch.setattr("app.services.library_audit.stream_sha256", guarded_hash)
    config = Config(
        source_directory=str(tmp_path / "input"),
        target_directory=str(root),
        sort_criteria=["year"],
    )
    report = LibraryAuditService(tmp_path / "state" / "audit.sqlite3").run(
        root,
        config=config,
    )

    by_path = {(item.relative_path, item.category) for item in report.findings}
    assert ("unreadable.jpg", "unreadable") in by_path
    assert ("wrong-year/misplaced.jpg", "placement_inconsistency") in by_path
    assert not any(item.relative_path == f"{current_year}/intact.jpg" for item in report.findings)


def test_selected_audit_finding_uses_manifest_and_verified_transfer(
    tmp_path: Path,
) -> None:
    root = tmp_path / "library"
    current_year = str(datetime.now().year)
    misplaced = root / "old-layout" / "photo.jpg"
    _jpeg(misplaced)
    config = Config(
        source_directory=str(tmp_path / "input"),
        target_directory=str(root),
        sort_criteria=["year"],
    )
    service = LibraryAuditService(tmp_path / "state" / "audit.sqlite3")
    report = service.run(root, config=config)
    finding = next(item for item in report.findings if item.category == "placement_inconsistency")

    manifest = service.plan(report, (finding.finding_id,), config=config)
    results = execute_manifest(
        manifest, state_root=tmp_path / "execution-state", protected_roots=()
    )

    corrected = root / current_year / "photo.jpg"
    assert len(results) == 1
    assert manifest.actions[0].effects.source == "remove_after_verification"
    assert results[0].destination_path == corrected
    assert corrected.exists()
    assert not misplaced.exists()


def _library_with_reference(tmp_path: Path, reference: Path) -> Config:
    source = tmp_path / "input"
    destination = tmp_path / "destination"
    for folder in (source, destination, reference):
        folder.mkdir(parents=True, exist_ok=True)
    return Config(
        source_directory=str(source),
        target_directory=str(destination),
        sort_criteria=["year"],
        library_profile=LibraryProfile(
            roots=[
                LibraryRoot(root_id="input-1", role="input", path=str(source)),
                LibraryRoot(root_id="ref-1", role="reference", path=str(reference)),
                LibraryRoot(root_id="destination", role="destination", path=str(destination)),
            ]
        ),
    )


@pytest.mark.parametrize("audited", ["reference", "reference/album", "."])
def test_audit_correction_never_touches_a_protected_reference(tmp_path: Path, audited: str) -> None:
    reference = tmp_path / "reference"
    photo = reference / "album" / "wrong" / "photo.jpg"
    _jpeg(photo)
    config = _library_with_reference(tmp_path, reference)
    service = LibraryAuditService(tmp_path / "state" / "audit.sqlite3")
    report = service.run((tmp_path / audited).resolve(), config=config)
    finding = next(item for item in report.findings if item.category == "placement_inconsistency")

    with pytest.raises(ValueError, match="protected reference"):
        service.plan(report, (finding.finding_id,), config=config)

    assert photo.exists()


def test_executor_refuses_a_root_that_became_a_reference_after_planning(tmp_path: Path) -> None:
    root = tmp_path / "library"
    photo = root / "wrong" / "photo.jpg"
    _jpeg(photo)
    config = Config(
        source_directory=str(tmp_path / "input"),
        target_directory=str(root),
        sort_criteria=["year"],
    )
    service = LibraryAuditService(tmp_path / "state" / "audit.sqlite3")
    report = service.run(root, config=config)
    finding = next(item for item in report.findings if item.category == "placement_inconsistency")
    manifest = service.plan(report, (finding.finding_id,), config=config)

    with pytest.raises(ValueError, match="protected reference"):
        execute_manifest(manifest, state_root=tmp_path / "execution", protected_roots=(root,))

    assert photo.exists()
    assert not (tmp_path / "execution").exists()


def _misplaced_unit(tmp_path: Path) -> tuple[Path, Config, LibraryAuditService]:
    root = tmp_path / "library"
    _jpeg(root / "wrong" / "photo.jpg")
    (root / "wrong" / "photo.xmp").write_text("edits")
    (root / "wrong" / "photo.jpg.xmp").write_text("other edits")
    (root / "wrong" / "photo.mov").write_bytes(b"motion part")
    config = Config(
        source_directory=str(tmp_path / "input"),
        target_directory=str(root),
        sort_criteria=["year"],
    )
    return root, config, LibraryAuditService(tmp_path / "state" / "audit.sqlite3")


def test_audit_correction_moves_the_whole_media_unit(tmp_path: Path) -> None:
    root, config, service = _misplaced_unit(tmp_path)
    year = str(datetime.now().year)

    report = service.run(root, config=config)
    placements = [item for item in report.findings if item.category == "placement_inconsistency"]
    # The motion part follows its photo and is not offered as its own correction.
    assert [item.relative_path for item in placements] == ["wrong/photo.jpg"]
    manifest = service.plan(report, (placements[0].finding_id,), config=config)
    execute_manifest(manifest, state_root=tmp_path / "execution", protected_roots=())

    assert manifest.actions[0].companion_role is None
    assert sorted(path.name for path in (root / year).iterdir()) == [
        "photo.jpg",
        "photo.jpg.xmp",
        "photo.mov",
        "photo.xmp",
    ]
    assert not list((root / "wrong").iterdir())


def test_audit_correction_is_refused_when_a_companion_name_is_taken(tmp_path: Path) -> None:
    root, config, service = _misplaced_unit(tmp_path)
    year = str(datetime.now().year)
    (root / year).mkdir()
    (root / year / "photo.xmp").write_text("someone else's edits")
    report = service.run(root, config=config)
    finding = next(item for item in report.findings if item.category == "placement_inconsistency")

    with pytest.raises(ValueError, match="already exists"):
        service.plan(report, (finding.finding_id,), config=config)


def test_audit_correction_respects_leave_in_place(tmp_path: Path) -> None:
    root, config, service = _misplaced_unit(tmp_path)
    config.companion_handling = "leave_in_place"
    report = service.run(root, config=config)
    finding = next(item for item in report.findings if item.relative_path == "wrong/photo.jpg")

    manifest = service.plan(report, (finding.finding_id,), config=config)

    assert [action.source.relative_path for action in manifest.actions] == ["wrong/photo.jpg"]
