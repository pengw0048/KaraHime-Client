"""Application identity shared by the controller and player."""

from pathlib import Path
import tomllib


APP_VERSION = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
APP_TITLE = f"KaraHime v{APP_VERSION}"
