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
            # Existing installs written before walkthrough tracking skip auto-launch.
            walkthrough_complete = (value["walkthrough_complete"]
                                    if type(value.get("walkthrough_complete")) is bool
                                    else value["onboarding_complete"])
            preferences = {
                "language": value["language"],
                "onboarding_complete": value["onboarding_complete"],
                "walkthrough_complete": walkthrough_complete,
            }
            if value.get("use_china_mirror") is True:
                preferences["use_china_mirror"] = True
            return preferences
    except (OSError, ValueError):
        pass
    return {"language": system_language(), "onboarding_complete": False, "walkthrough_complete": False}


def write_preferences(project: Path, language: str, *, onboarding_complete: bool,
                      walkthrough_complete: bool | None = None,
                      use_china_mirror: bool | None = None) -> dict:
    """Save preferences; omitted optional flags keep their saved values."""
    if language not in {"zh", "en"} or type(onboarding_complete) is not bool:
        raise ValueError("Choose a supported interface language")
    previous = read_preferences(project) if (walkthrough_complete is None or use_china_mirror is None) else None
    if walkthrough_complete is None:
        walkthrough_complete = previous["walkthrough_complete"]
    if type(walkthrough_complete) is not bool:
        raise ValueError("Invalid walkthrough completion state")
    value = {
        "language": language,
        "onboarding_complete": onboarding_complete,
        "walkthrough_complete": walkthrough_complete,
    }
    if use_china_mirror is None:
        use_china_mirror = previous.get("use_china_mirror", False)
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
