"""Private configuration for the native player's controller surface."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit, urlunsplit


MODES = {"separate", "split"}


class PlayerPresentation:
    def __init__(self, socket_path: Path, *, headless: bool):
        self.command_path = socket_path.with_suffix(".presentation.json")
        self.status_path = socket_path.with_suffix(".presentation-status.json")
        self.headless = headless
        self.mode = "separate"
        self.controller_url = None

    def configure_controller(self, base_url: str) -> None:
        parsed = urlsplit(base_url)
        if (parsed.scheme != "http" or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or any(ord(char) < 32 for char in base_url)):
            raise ValueError("Native controls require the local controller address")
        # The embedded account controls must arrive from the loopback peer.
        # Keep the LAN base URL for phone clients in Pipeline.join_url.
        authority = "127.0.0.1" + (f":{parsed.port}" if parsed.port is not None else "")
        self.controller_url = urlunsplit((parsed.scheme, authority, "/", "native=1", ""))

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError("Unknown player presentation mode")
        self.mode = mode
        if not self.headless and self.controller_url:
            self._write_command()

    def _write_command(self) -> None:
        self.command_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=self.command_path.parent,
                                         prefix=".presentation-", delete=False) as output:
            temporary = Path(output.name)
            if os.name != "nt":
                os.fchmod(output.fileno(), 0o600)
            json.dump({"mode": self.mode}, output)
            output.write("\n")
        try:
            temporary.replace(self.command_path)
        finally:
            temporary.unlink(missing_ok=True)

    def environment(self) -> dict[str, str]:
        if self.headless or not self.controller_url:
            return {}
        self._write_command()
        return {"KH_CONTROLLER_URL": self.controller_url,
                "KH_PRESENTATION_FILE": str(self.command_path),
                "KH_PRESENTATION_STATUS_FILE": str(self.status_path)}

    def normal_content_size(self) -> tuple[int, int] | None:
        if self.headless or self.mode != "split":
            return None
        try:
            state = json.loads(self.status_path.read_text())
            if state.get("mode") != self.mode or state.get("fullscreen") or state.get("zoomed"):
                return None
            width, height = state["content_width"], state["content_height"]
            if (type(width) not in (int, float) or type(height) not in (int, float)
                    or not math.isfinite(width + height) or not 160 <= width <= 16000 or not 90 <= height <= 16000):
                return None
            return round(width), round(height)
        except (OSError, ValueError, KeyError, TypeError):
            return None
