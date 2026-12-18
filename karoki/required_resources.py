"""Desktop setup state and cleanup of resources from older installations."""
import json
import os
from pathlib import Path
import platform
import sys

# Only remove files recorded by a previous installation.
_OWNED_RECORD = "data/tools/required-resources.json"
_DERIVED_SUFFIXES = (".karoki.safetensors", ".karoki.json")


class RequiredResources:
    """The client needs no processing models."""

    def __init__(self, root: Path):
        self.root = root.resolve()

    def snapshot(self):
        return {"status": "ready", "total_bytes": 0, "downloaded_bytes": 0, "fraction": 1.0, "error": None}

    def remove_unlisted(self) -> list[str]:
        """Delete files an earlier version downloaded that the current list no longer names."""
        record = self.root / _OWNED_RECORD
        models = (self.root / "data/models").resolve()
        if models != self.root.resolve() / "data/models":
            return []  # models reached through a link belong to another installation: none is deleted
        try:
            owned = json.loads(record.read_text())["paths"]
            if not isinstance(owned, list) or not all(isinstance(path, str) for path in owned):
                raise ValueError("Malformed resource record")
        except FileNotFoundError:
            return []
        except (ValueError, KeyError, TypeError):
            owned = []  # A damaged record deletes nothing and is rewritten from the current list.
        removed, kept = [], set()
        for path in sorted(set(owned)):
            # Resolve the folder only, so a link is deleted itself and never followed.
            try:
                target = (self.root / path).parent.resolve() / Path(path).name
            except (OSError, RuntimeError):
                continue
            if models not in target.parents:
                continue  # Only files under data/models are ever deleted.
            # Conversion caches written beside a checkpoint go with it.
            derived = [target.with_suffix(suffix) for suffix in _DERIVED_SUFFIXES] if target.suffix == ".ckpt" else []
            try:
                for file in (*derived, target):
                    file.unlink(missing_ok=True)
            except OSError:
                kept.add(path)  # Retried at the next start.
                continue
            # Drop the folders the file leaves empty, up to data/models.
            for folder in target.parents:
                if folder == models:
                    break
                try:
                    folder.rmdir()
                except OSError:
                    break
            removed.append(path)
        record.parent.mkdir(parents=True, exist_ok=True)
        temporary = record.with_name(f"{record.name}.{os.getpid()}.part")
        try:
            temporary.write_text(json.dumps({"paths": sorted(kept)}, indent=1) + "\n")
            temporary.replace(record)
        finally:
            temporary.unlink(missing_ok=True)
        return removed


def setup_ready(root: Path) -> bool:
    try:
        state = json.loads((root / "data/tools/setup-state.json").read_text(encoding="utf-8"))
        machine = platform.machine()
        return (state.get("schema_version") == 1 and state.get("setup_version") == 2
                and state.get("architecture", machine) == machine == os.environ.get("KARAHIME_MAC_ARCH", machine)
                and state.get("status") == "ready"
                and all(isinstance(state["resources"][name], str)
                        and bool(state["resources"][name])
                        and Path(state["resources"][name]).is_file()
                        and Path(state["resources"][name]).stat().st_size > 0
                        for name in ("chromium", "player"))
                and RequiredResources(root).snapshot()["status"] == "ready")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def setup_kind(root: Path) -> str:
    for name in ("setup-state.json", "setup-state.previous.json"):
        try:
            if json.loads((root / "data/tools" / name).read_text(encoding="utf-8")).get("status") == "ready":
                return "update"
        except (OSError, ValueError, AttributeError):
            continue
    return "first"


def finish_setup(root: Path, chromium: Path, player: Path, microphone: str) -> None:
    """Mark either desktop installation ready only after checking its local resources."""
    resources = {"chromium": str(chromium), "player": str(player)}
    if not all(Path(path).is_file() and Path(path).stat().st_size for path in resources.values()):
        raise RuntimeError("Application resource setup is incomplete")
    if RequiredResources(root).snapshot()["status"] != "ready":
        raise RuntimeError("Processing resource setup is incomplete")
    state = {"schema_version": 1, "setup_version": 2, "status": "ready", "python_version": platform.python_version(),
             "architecture": platform.machine(), "resources": resources, "microphone_helper": microphone,
             "models": "ready"}
    temporary = root / "data/tools/setup-state.partial.json"
    temporary.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    temporary.replace(root / "data/tools/setup-state.json")


def clean_retired(resources: RequiredResources) -> None:
    """Housekeeping is best effort at installation and on every desktop startup."""
    try:
        resources.remove_unlisted()
    except OSError as error:
        print(f"[Setup] Retired resource cleanup failed: {error!r}", file=sys.stderr, flush=True)



if __name__ == "__main__":
    clean_retired(RequiredResources(Path.cwd()))
