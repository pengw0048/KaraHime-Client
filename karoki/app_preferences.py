"""Share the chosen interface language and first-run completion with the launcher."""

import json
import os
from pathlib import Path
import subprocess
import tempfile


def system_language() -> str:
    """The Mac's first preferred language as zh or en, for the time before the user chooses one."""
    if os.name == "nt":
        import ctypes
        return "zh" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3ff == 4 else "en"
    try:
        listed = subprocess.run(["/usr/bin/defaults", "read", "-g", "AppleLanguages"], capture_output=True,
                                text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return "en"
    first = next((line.strip().strip('",') for line in listed.splitlines() if line.strip() not in ("(", ")", "")), "")
    if not first:
        return "en"
    return "zh" if first.lower().startswith("zh") else "en"


def read_preferences(project: Path) -> dict:
    try:
        value = json.loads((project / "data/app-preferences.json").read_text(encoding="utf-8"))
        if (isinstance(value, dict) and value.get("language") in ("zh", "en")
                and type(value.get("onboarding_complete")) is bool):
            preferences = {"language": value["language"], "onboarding_complete": value["onboarding_complete"]}
            if value.get("use_china_mirror") is True:
                preferences["use_china_mirror"] = True
            return preferences
    except (OSError, ValueError):
        pass
    return {"language": system_language(), "onboarding_complete": False}


def write_preferences(project: Path, language: str, *, onboarding_complete: bool,
                      use_china_mirror: bool | None = None) -> dict:
    """Save preferences; `use_china_mirror=None` keeps the saved mirror choice."""
    if language not in {"zh", "en"} or type(onboarding_complete) is not bool:
        raise ValueError("Choose a supported interface language")
    value = {"language": language, "onboarding_complete": onboarding_complete}
    if use_china_mirror is None:
        use_china_mirror = read_preferences(project).get("use_china_mirror", False)
    if use_china_mirror:
        value["use_china_mirror"] = True
    path = project / "data/app-preferences.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".app-preferences-", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return value
