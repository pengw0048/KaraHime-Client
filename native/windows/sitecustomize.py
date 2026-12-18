"""Embedded interpreter only. Resolve the installed app independent of its working directory."""
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(sys.executable).resolve().parents[2]))
# A GUI parent has no console. Keep CLI helpers such as ffmpeg from spawning visible ones.
class HiddenProcess(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        if args and isinstance(args[0], (list, tuple)) and args[0] and args[0][0] == sys.executable:
            args = ([sys.executable, "-X", "utf8", *args[0][1:]], *args[1:])
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
        super().__init__(*args, **kwargs)


subprocess.Popen = HiddenProcess
