"""Which configured roots a file action may touch.

A reference folder is read-only by contract. Every ad-hoc manifest (library-audit
corrections, destination reconciliation) is checked here twice: when it is
planned and again directly before its first action runs, because the configured
roots can change in between.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from app.core.config import Config
from app.core.integrity import MutationManifest
from app.utils.path_utils import canonicalize_target, path_relationship


class ProtectedRootError(ValueError):
    """An action would write into, or remove something from, a protected root."""


def protected_roots(config: Config) -> tuple[Path, ...]:
    """Every configured reference, including one that is currently offline."""
    profile = config.library_profile
    if profile is None:
        return ()
    return tuple(canonicalize_target(root.path) for root in profile.references)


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
