"""Bounded, synchronous cleanup of disposable project-local asset groups."""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import stat


DEFAULT_MAX_BYTES = 20 * 1024 ** 3


class CacheManager:
    """Manage generated directories; models, recordings and run records are excluded.

    Callers supply active-path protection and serialize mutations with their
    application jobs. Public counters contain no file paths; ``_entries`` is
    internal inventory evidence and must be omitted from controller responses.
    """

    def __init__(self, project_root: str | Path):
        self._input_root = Path(project_root).absolute()
        self.project_root = self._input_root.resolve()
        self.data = self.project_root / "data"

    @staticmethod
    def _directory(path: Path) -> bool:
        try:
            return stat.S_ISDIR(path.lstat().st_mode) and not path.is_junction()
        except OSError:
            return False

    @classmethod
    def _children(cls, path: Path) -> list[Path]:
        if not cls._directory(path):
            return []
        try:
            return [child for child in path.iterdir() if cls._directory(child)]
        except OSError:
            return []

    @staticmethod
    def _controller_group(kind: str, name: str) -> bool:
        # Queue items own numbered directories; idle previews style their
        # cached lyrics under idle-<asset key>.
        return name.isdecimal() or kind == "subtitles" and name.startswith("idle-")

    def _groups(self) -> list[Path]:
        if not self._directory(self.data):
            return []
        groups = self._children(self.data / "media")
        for kind in self._children(self.data / "assets"):
            groups.extend(self._children(kind))
        controller = self.data / "controller"
        if self._directory(controller):
            for name in ("comparison-audio", "subtitles"):
                groups.extend(group for group in self._children(controller / name)
                              if self._controller_group(name, group.name))
        return groups

    @classmethod
    def _bytes(cls, path: Path) -> int:
        """Count regular file lengths without opening content or following links."""
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                return info.st_size
            if not stat.S_ISDIR(info.st_mode) or path.is_junction():
                return 0
            with os.scandir(path) as children:
                return sum(cls._bytes(Path(child.path)) for child in children)
        except OSError:
            return 0

    def _paths(self, paths) -> list[Path]:
        if isinstance(paths, (str, os.PathLike)):
            paths = (paths,)
        normalized = []
        for value in paths:
            try:
                path = Path(value)
                if not path.is_absolute():
                    path = self._input_root / path
                path = Path(os.path.abspath(path))
                if path.is_relative_to(self._input_root):
                    path = self.project_root / path.relative_to(self._input_root)
                if not path.is_relative_to(self.project_root):
                    continue
                # Resolve only the trusted project root, never supplied child
                # links. Existing symlink components make a path ineligible.
                ancestor, linked = self.project_root, False
                for component in path.relative_to(self.project_root).parts:
                    ancestor /= component
                    if ancestor.is_symlink() or ancestor.is_junction():
                        linked = True
                        break
                if not linked:
                    normalized.append(path)
            except (OSError, TypeError, ValueError):
                continue
        return normalized

    def inventory(self, protected_paths=()) -> dict:
        protected = set(self._paths(protected_paths))
        protected_ancestors = {ancestor for path in protected for ancestor in (path, *path.parents)}
        entries = []
        for group in self._groups():
            try:
                used = group.lstat().st_mtime_ns
            except OSError:
                continue
            entries.append({"path": str(group), "size_bytes": self._bytes(group), "last_used_ns": used,
                            "protected": group in protected_ancestors
                            or any(parent in protected for parent in group.parents)})
        entries.sort(key=lambda entry: (entry["last_used_ns"], entry["path"]))
        used_bytes = sum(entry["size_bytes"] for entry in entries)
        protected_bytes = sum(entry["size_bytes"] for entry in entries if entry["protected"])
        return {"used_bytes": used_bytes, "protected_bytes": protected_bytes,
                "reclaimable_bytes": used_bytes - protected_bytes, "entries": len(entries),
                "model_bytes": self._bytes(self.data / "models") if self._directory(self.data) else 0,
                "recording_bytes": self._bytes(self.data / "recordings") if self._directory(self.data) else 0,
                "research_bytes": self._bytes(self.data / "probes") if self._directory(self.data) else 0,
                "_entries": entries}

    @contextmanager
    def _parent_fd(self, group: Path):
        """Open every managed ancestor without traversing a directory symlink."""
        if os.name == "nt":
            if group.resolve() != group or not group.is_relative_to(self.data) or not self._directory(group):
                raise OSError("Unsafe Windows cache path")
            yield None
            return
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        descriptor = os.open(self.project_root, flags)
        try:
            for component in group.parent.relative_to(self.project_root).parts:
                child = os.open(component, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            yield descriptor
        finally:
            os.close(descriptor)

    @staticmethod
    def _group_at_fd(group: Path, descriptor: int | None) -> bool:
        if descriptor is None:
            return CacheManager._directory(group) and group.resolve() == group
        return stat.S_ISDIR(os.stat(group.name, dir_fd=descriptor, follow_symlinks=False).st_mode)

    def touch(self, paths) -> int:
        supplied = self._paths(paths)
        groups = set()
        for path in supplied:
            try:
                parts = path.relative_to(self.data).parts
            except ValueError:
                continue
            if len(parts) >= 2 and parts[0] == "media":
                groups.add(self.data.joinpath(*parts[:2]))
            elif len(parts) >= 3 and parts[0] == "assets":
                groups.add(self.data.joinpath(*parts[:3]))
            elif (len(parts) >= 3 and parts[0] == "controller"
                  and parts[1] in ("comparison-audio", "subtitles") and self._controller_group(parts[1], parts[2])):
                groups.add(self.data.joinpath(*parts[:3]))
        touched = 0
        for group in groups:
            try:
                with self._parent_fd(group) as descriptor:
                    if self._group_at_fd(group, descriptor):
                        if descriptor is None:
                            # Windows has already checked the absolute directory and its ancestors.
                            os.utime(group)
                        else:
                            os.utime(group.name, dir_fd=descriptor, follow_symlinks=False)
                        touched += 1
            except OSError:
                continue
        return touched

    def cleanup(self, protected_paths=(), max_bytes: int = DEFAULT_MAX_BYTES, clear: bool = False) -> dict:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 0:
            raise ValueError("Cache byte limit must be a nonnegative integer")
        if not isinstance(clear, bool):
            raise ValueError("Cache clear must be an explicit boolean")
        # Keep repeated inventories stable even when a caller supplies a generator.
        protected_paths = self._paths(protected_paths)
        before = self.inventory(protected_paths)
        remaining, removed, freed = before["used_bytes"], 0, 0
        needs_refresh = False
        for entry in before["_entries"]:
            if not clear and remaining <= max_bytes:
                break
            if entry["protected"]:
                continue
            group = Path(entry["path"])
            needs_refresh = True
            attempted = False
            try:
                with self._parent_fd(group) as descriptor:
                    if not self._group_at_fd(group, descriptor):
                        remaining = self.inventory(protected_paths)["used_bytes"]
                        continue
                    # CPython's fd implementation unlinks internal symlinks
                    # and rejects a replaced group rather than following it.
                    if descriptor is not None and not shutil.rmtree.avoids_symlink_attacks:
                        raise OSError("Safe directory cleanup is unavailable")
                    attempted = True
                    shutil.rmtree(group if descriptor is None else group.name, dir_fd=descriptor)
                removed += 1
            except OSError:
                pass
            if attempted and self._paths([group]):
                reduction = max(0, entry["size_bytes"] - self._bytes(group))
                freed += reduction
                remaining -= reduction
            else:
                remaining = self.inventory(protected_paths)["used_bytes"]
        after = self.inventory(protected_paths) if needs_refresh else before
        return after | {"freed_bytes": freed,
                        "removed_groups": removed, "over_limit": after["used_bytes"] > max_bytes,
                        "_deletion_attempted": needs_refresh}
