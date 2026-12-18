"""Project-local service lifecycle for the macOS app; no auto browser."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request
import webbrowser

from karoki.file_lock import lock_exclusive
from karoki.required_resources import RequiredResources, clean_retired, setup_ready, setup_kind
from karoki.version import APP_VERSION
from scripts.setup_player import is_current_player

ROOT = Path(__file__).resolve().parents[1]


class ServiceManager:
    def __init__(self, root=ROOT, port=8080, *, headless=False):
        self.root = Path(root).resolve()
        self.port = port
        self.headless = headless
        self.directory = self.root / "data/controller"
        self.record_path = self.directory / "service.json"
        self.log_path = self.directory / "server.log"
        self.setup_path = self.root / "data/tools/setup-state.json"

    def installed(self):
        return ((self.root / ".venv/bin/python").is_file() and setup_ready(self.root)
                and is_current_player(self.root / "data/tools/mpv/mpv.app"))

    def setup_needed(self):
        """What installing will do: a first install, or an update that adds components and missing downloads."""
        kind = setup_kind(self.root)
        try:
            missing = RequiredResources(self.root).snapshot()["total_bytes"]
        except (OSError, ValueError, KeyError):
            missing = None
        return {"kind": kind, "download_bytes": missing}

    def _base(self, status, **fields):
        return {"status": status, "installed": bool(self.installed()), "port": self.port,
                "project_path": str(self.root), "log_path": str(self.log_path),
                "setup_log_path": str(self.directory / "setup.log"), **fields}

    def _read_record(self):
        try:
            value = json.loads(self.record_path.read_text())
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, record):
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = self.record_path.with_suffix(".partial.json")
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
            json.dump(record, file)
        temporary.replace(self.record_path)

    @contextmanager
    def _lock(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / "launcher.lock").open("a") as lock:
            lock_exclusive(lock)
            yield

    def _identity(self, pid):
        if type(pid) is not int or pid <= 1:
            return None
        try:
            birth = subprocess.check_output(["/bin/ps", "-p", str(pid), "-o", "lstart="],
                                           text=True, stderr=subprocess.DEVNULL).strip()
            args = subprocess.check_output(["/bin/ps", "-p", str(pid), "-o", "args="],
                                          text=True, stderr=subprocess.DEVNULL).strip()
            cwd = subprocess.check_output(["/usr/sbin/lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
                                         text=True, stderr=subprocess.DEVNULL)
            actual = next((line[1:] for line in cwd.splitlines() if line.startswith("n")), None)
            if (not birth or not re.search(r"(?:^|\s)-m\s+karoki\.controller(?:\s|$)", args)
                    or not actual or Path(actual).resolve() != self.root):
                return None
            return {"pid": pid, "birth": birth, "root": str(self.root), "port": self.port}
        except (OSError, subprocess.SubprocessError):
            return None

    def _same_process(self, record):
        return bool(record.get("birth") and self._identity(record.get("pid")) ==
                    {name: record.get(name) for name in ("pid", "birth", "root", "port")})

    def _listener(self):
        try:
            result = subprocess.run(["/usr/sbin/lsof", "-nP", f"-iTCP:{self.port}", "-sTCP:LISTEN", "-t"],
                                    capture_output=True, text=True, timeout=3)
            values = set(result.stdout.split())
            return int(next(iter(values))) if len(values) == 1 else None
        except (OSError, ValueError, subprocess.SubprocessError):
            return None

    def _port_busy(self):
        with socket.socket() as connection:
            connection.settimeout(.3)
            return connection.connect_ex(("127.0.0.1", self.port)) == 0

    def _health(self, expected_pid):
        # Verify process identity before trusting a listener on this port.
        if self._listener() != expected_pid:
            return None
        try:
            request = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/health")
            with urllib.request.urlopen(request, timeout=2) as response:
                document = json.load(response)
            return document if isinstance(document, dict) and document.get("status") == "ready" else None
        except (OSError, ValueError, urllib.error.URLError):
            return None

    def _healthy(self, expected_pid):
        return self._health(expected_pid) is not None

    def _running(self, pid, health):
        # A service from another version (one that kept running across an app update) is replaced, not adopted:
        # its Python would serve this version's pages. Versions before 1.7.1 report none.
        if health.get("version") != APP_VERSION:
            # A missing component still shows the install prompt first; start then replaces the old service.
            if not self.installed():
                return self._base("not_installed", setup=self.setup_needed(), outdated_pid=pid)
            return self._base("stopped", outdated_pid=pid)
        return self._base("running", pid=pid)

    def status(self):
        record = self._read_record()
        if self._same_process(record):
            if record.get("status") == "stopping":
                return self._base("stopping", pid=record["pid"])
            health = self._health(record["pid"])
            return self._running(record["pid"], health) if health else self._base("starting", pid=record["pid"])
        pid = self._listener()
        health = self._health(pid) if pid and self._identity(pid) else None
        if health:
            return self._running(pid, health)
        if self._port_busy():
            return self._base("error", error="port_in_use", message=f"Port {self.port} is occupied by another or unverified service.")
        return self._base("stopped") if self.installed() else self._base("not_installed", setup=self.setup_needed())

    def _spawn(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            # Keep one previous log; the server log otherwise grows across every session.
            if self.log_path.stat().st_size > 10 * 1024 * 1024:
                self.log_path.replace(self.log_path.with_suffix(".log.1"))
        except OSError:
            pass
        descriptor = os.open(self.log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        os.chmod(self.log_path, 0o600)
        environment = os.environ.copy()
        environment["PATH"] = str(self.root / "data/tools/runtime/bin") + os.pathsep + environment.get("PATH", "")
        environment["PLAYWRIGHT_BROWSERS_PATH"] = str(self.root / "data/browsers")
        with os.fdopen(descriptor, "a") as log:
            return subprocess.Popen([str(self.root / ".venv/bin/python"), "-m", "karoki.controller",
                                     "--port", str(self.port)] + (["--headless"] if self.headless else []), cwd=self.root, env=environment,
                                    stdout=log, stderr=log, start_new_session=True, close_fds=True)

    def start(self):
        with self._lock():
            current = self.status()
            if current.get("outdated_pid"):
                current = self._terminate(current["outdated_pid"])
            if current["status"] in {"running", "starting", "stopping", "error"}:
                return current
            if not self.installed():
                return self._base("not_installed", message="Install the local runtime first.")
            clean_retired(RequiredResources(self.root))
            process = self._spawn()
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                identity = self._identity(process.pid)
                if identity:
                    self._save(identity | {"status": "starting"})
                    break
                if process.poll() is not None:
                    return self._base("error", error="startup_failed", message="Service exited during startup. See the server log.")
                time.sleep(.1)
            else:
                # An unverified process would keep the port; stop it so the next start can bind.
                process.kill()
                process.wait()
                return self._base("error", error="startup_failed", message="Unable to verify the started process. See the server log.")
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    self._save({"status": "stopped"})
                    return self._base("error", error="startup_failed", message="Service exited during startup. See the server log.")
                if self._healthy(process.pid):
                    self._save(identity | {"status": "running"})
                    return self._base("running", pid=process.pid)
                time.sleep(.25)
            return self._base("starting", pid=process.pid, message="Service is still starting. Check status shortly.")

    def stop(self):
        with self._lock():
            current = self.status()
            if current.get("outdated_pid"):
                return self._terminate(current["outdated_pid"])
            if current["status"] in {"stopped", "not_installed"}:
                self._save({"status": "stopped"})
                return self._base("stopped")
            if current["status"] == "error":
                return current
            return self._terminate(current.get("pid"))

    def _terminate(self, pid):
        identity = self._identity(pid)
        if not identity:
            return self._base("error", error="process_changed", message="Service identity changed; no process was stopped.")
        self._save(identity | {"status": "stopping"})
        try:
            os.kill(identity["pid"], signal.SIGTERM)
        except ProcessLookupError:
            pass
        for grace, signal_number in ((30, None), (5, signal.SIGKILL)):
            if signal_number is not None:
                # Quit must finish even when active work ignores the graceful request.
                try:
                    os.kill(identity["pid"], signal_number)
                except ProcessLookupError:
                    pass
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline:
                if not self._same_process(identity):
                    self._save({"status": "stopped"})
                    return self._base("stopped")
                time.sleep(.2)
        return self._base("stopping", pid=identity["pid"], message="Service is closing active work. Check status shortly.")

    def open_controller(self):
        current = self.status()
        if current["status"] != "running":
            return current
        webbrowser.open(f"http://127.0.0.1:{self.port}/")
        return current


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "start", "stop", "open"))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    manager = ServiceManager()
    result = getattr(manager, {"open": "open_controller"}.get(args.action, args.action))()
    if args.json:
        print(json.dumps(result))
    else:
        print("KaraHime: " + result["status"] + (f" (PID {result['pid']})" if result.get("pid") else ""))
        if result.get("message"):
            print(result["message"])
        print("Open KaraHime.app for the controller; closing a window hides it. Use Quit to stop the service.")
    raise SystemExit(1 if result["status"] == "error" else 0)


if __name__ == "__main__":
    main()
