"""What an ordinary run would leave out of one configured folder.

Reconciliation walks folders on its own, one directory at a time. It must not
offer to copy something the user excluded, so it asks the same questions here,
while walking and again for every file it plans.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from app.core.config import Config
from app.core.library_profiles import LibraryProfile, LibraryRoot
from app.utils.media_utils import is_size_included
from app.utils.path_utils import (
    canonicalize_target,
    is_directory_link,
    is_excluded_by_pattern,
    is_windows_system_directory,
    path_relationship,
)


@dataclass(frozen=True)
class DiscoveryScope:
    root: Path
    exclusions: tuple[Path, ...] = ()
    #: The scan settings of an input. The destination has none: whatever is in
    #: the library counts, except what is excluded by name or not the user's.
    config: Config | None = None

    @classmethod
    def of(cls, root: Path, config: Config, *, scanned: bool) -> DiscoveryScope:
        canonical = canonicalize_target(str(root))
        exclusions = tuple(
            (canonical / excluded).resolve(strict=False)
            for item in configured_library(config).roots
            if item.exclusions and _same_folder(item, canonical)
            for excluded in item.exclusions
        )
        return cls(canonical, exclusions, config if scanned else None)

    def leaves_out(self, path: Path, *, is_directory: bool) -> bool:
        """Whether a run skips this entry, given that it reached its folder."""
        if any(
            path_relationship(excluded, path) in {"equal", "left_contains_right"}
            for excluded in self.exclusions
        ):
            return True
        if is_directory and (is_windows_system_directory(path) or is_directory_link(path)):
            return True
        if self.config is None:
            return False
        if is_excluded_by_pattern(path, self.root, self.config.exclude_patterns or []):
            return True
        if not is_directory:
            return not is_size_included(
                path.stat().st_size, self.config.min_file_size_kb, self.config.max_file_size_mb
            )
        limit = self.config.max_recursion_depth
        return (
            path.name.startswith(".")
            or not self.config.recursive_scan
            or (limit is not None and len(path.relative_to(self.root).parts) > limit)
        )

    def leaves_out_planned(self, path: Path) -> bool:
        """The same for a file named by a report instead of found by walking."""
        return any(
            self.leaves_out(step, is_directory=step != path) for step in self._steps_to(path)
        )

    def _steps_to(self, path: Path) -> Iterator[Path]:
        step = self.root
        for part in path.relative_to(self.root).parts:
            step /= part
            yield step


def configured_library(config: Config) -> LibraryProfile:
    return config.library_profile or LibraryProfile.from_legacy(
        source_directory=config.source_directory,
        target_directory=config.target_directory,
        copy_instead_of_move=config.copy_instead_of_move,
    )


def _same_folder(item: LibraryRoot, canonical: Path) -> bool:
    return path_relationship(canonicalize_target(item.path), canonical) == "equal"
