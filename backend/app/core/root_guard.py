"""Which configured roots a file action may touch.

A reference folder is read-only by contract. Every ad-hoc manifest (library-audit
corrections, destination reconciliation) is checked here twice: when it is
planned and again directly before its first action runs, because the configured
roots can change in between.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from app.core.config import Config
from app.core.exceptions import SourceUnavailableError
from app.core.integrity import MutationManifest
from app.core.library_profiles import LibraryProfile
from app.utils.path_utils import canonicalize_target, path_relationship


class ProtectedRootError(ValueError):
    """An action would write into, or remove something from, a protected root."""


def protected_roots(config: Config) -> tuple[Path, ...]:
    """Every configured reference, including one that is currently offline."""
    profile = config.library_profile
    if profile is None:
        return ()
    return tuple(_canonical(root.path) for root in profile.references)


def configured_roots(config: Config) -> tuple[Path, ...]:
    """Every folder of the saved library, whatever its role.

    Taken from the saved configuration, not from one run's scope: a folder that
    is skipped for a run is out of the comparison, and nothing else changes.
    """
    profile = config.library_profile or LibraryProfile.from_legacy(
        source_directory=config.source_directory,
        target_directory=config.target_directory,
        copy_instead_of_move=config.copy_instead_of_move,
    )
    return tuple(_canonical(root.path) for root in profile.roots if root.path.strip())


def _canonical(path: str) -> Path:
    try:
        return canonicalize_target(path)
    except SourceUnavailableError:
        # A drive that cannot be inspected keeps its configured name; leaving
        # it out would drop its protection instead.
        return Path(os.path.abspath(Path(path).expanduser()))


def leads_into(link: Path, roots: Sequence[Path]) -> bool:
    """Whether following ``link`` would reach one of ``roots``."""
    target = link.resolve(strict=False)
    return any(is_within(root, target) or is_within(target, root) for root in roots)


def is_within(root: Path, path: Path) -> bool:
    """Whether ``path`` is ``root`` or lies below it, by name or by file identity."""
    canonical = path.resolve(strict=False)
    if path_relationship(root, canonical) in {"equal", "left_contains_right"}:
        return True
    # A second drive letter or share name for the same folder has different
    # path parts but the same identity.
    return root.exists() and any(
        path_relationship(root, parent) == "equal" for parent in canonical.parents
    )


def refuse_protected_overlap(root: Path, protected: Sequence[Path]) -> None:
    """Refuse a working root that is, contains, or lies inside a protected one."""
    for reference in protected:
        if is_within(reference, root) or is_within(root, reference):
            raise ProtectedRootError(
                f"this folder overlaps the protected reference {reference}; nothing was planned"
            )


def refuse_protected_actions(manifest: MutationManifest, protected: Sequence[Path]) -> None:
    """Refuse the whole manifest if any one action would change a protected root."""
    for action in manifest.actions:
        endpoints = [Path(action.destination_path)]
        if action.effects.source != "retained":
            endpoints.append(Path(action.source.observed_path))
        for reference in protected:
            if any(is_within(reference, endpoint) for endpoint in endpoints):
                raise ProtectedRootError(
                    f"an action would change the protected reference {reference}; nothing was run"
                )
