"""One resident, isolated preparation worker with bounded shutdown ownership."""
from __future__ import annotations

import asyncio
import inspect
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from uuid import uuid4


FUNCTIONS = {
    "write_pack": "karoki.lyric_pack",
    "prepare_loudness": "karoki.loudness",
    "rerank_results": "karoki.search_ranking",
    "render_styled_subtitles": "karoki.subtitle_render",
}


class PreparationProcessError(RuntimeError):
    def __init__(self, message, *, error_type="WorkerError"):
        super().__init__(message)
        self.error_type = error_type


def _process_snapshot():
    """Only collect identity and ancestry; command arguments can contain secrets."""
    try:
        with subprocess.Popen(
            ["/bin/ps", "-axo", "pid=,ppid=,pgid=,stat=,lstart="],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as process:
            try:
                output, _ = process.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                return {}
            if process.returncode:
                return {}
            helper_pid = process.pid
    except (OSError, subprocess.SubprocessError):
        return {}
    processes = {}
    for line in output.splitlines():
        fields = line.split(None, 4)
        if len(fields) == 5:
            try:
                pid, parent, group = map(int, fields[:3])
                if pid != helper_pid:
                    processes[pid] = (parent, group, fields[3], fields[4])
            except ValueError:
                continue
    return processes


class ProcessFamily:
    """Remember descendants across reparenting and separate child sessions."""
    def __init__(self, pid):
        self.pid = pid
        self.members = {}
        self._lock = threading.RLock()

    def refresh(self):
        snapshot = _process_snapshot()
        with self._lock:
            alive = {pid for pid, previous in self.members.items()
                     if pid in snapshot and snapshot[pid][3] == previous[3]}
            if self.pid in snapshot and (self.pid not in self.members or self.pid in alive):
                alive.add(self.pid)
            # Our dedicated session also identifies children if its leader exited.
            groups = {self.pid}
            groups.update(pid for pid in alive if snapshot[pid][1] == pid)
            while True:
                found = {pid for pid, info in snapshot.items()
                         if info[0] in alive or info[1] in groups}
                expanded = alive | found
                if expanded == alive:
                    break
                alive = expanded
                groups.update(pid for pid in alive if snapshot[pid][1] == pid)
            previous_root = self.members.get(self.pid)
            self.members = {pid: snapshot[pid] for pid in alive}
            if previous_root is not None:
                self.members.setdefault(self.pid, previous_root)
            return {pid: snapshot[pid] for pid in alive if not snapshot[pid][2].startswith("Z")}

    def stop(self, *, include_root=True):
        """Terminate and observe exit, including descendants that called setsid()."""
        started = time.monotonic()
        while True:
            alive = self.refresh()
            if not include_root:
                alive.pop(self.pid, None)
            if not alive:
                return
            requested = signal.SIGTERM if time.monotonic() - started < .3 else signal.SIGKILL
            # Children first, so the worker may still reap its own direct children.
            for pid in sorted(alive, key=lambda pid: pid == self.pid):
                try:
                    os.kill(pid, requested)
                except ProcessLookupError:
                    pass
            if time.monotonic() - started > 8:
                raise RuntimeError("Preparation processes did not exit after termination")
            time.sleep(.05)


async def _drain(task):
    """A second cancellation must not abandon an already-started cleanup."""
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


class ResidentPreparationProcess:
    def __init__(self, root, *, command=None):
        self.root = Path(root).resolve()
        self.command = list(command) if command is not None else [
            sys.executable, "-u", "-m", "karoki.preparation_worker",
            "--root", str(self.root), "--parent-pid", str(os.getpid()),
        ]
        self._lock = asyncio.Lock()
        self._process = None
        self._family = None
        self._monitor = None
        self._starting = None
        self._stopping = None
        self._closed = False
        self._request_started = asyncio.Event()
        self.log_path = None

    @property
    def pid(self):
        return self._process.pid if self._process is not None else None

    async def _spawn(self):
        directory = self.root / "data/controller/logs"
        directory.mkdir(parents=True, exist_ok=True)
        self.log_path = directory / ("preparation-" + uuid4().hex + ".log")
        environment = os.environ.copy()
        source = str(Path(__file__).resolve().parents[1])
        environment["PYTHONPATH"] = source + os.pathsep + environment.get("PYTHONPATH", "")
        with self.log_path.open("xb") as log:
            if os.name != "nt":
                os.fchmod(log.fileno(), 0o600)
            self._process = await asyncio.create_subprocess_exec(
                *self.command, cwd=self.root, env=environment,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=log, start_new_session=True, limit=16 * 1024 * 1024,
            )
        if os.name == "nt":
            from karoki.windows_runtime import ProcessJob
            try:
                self._family = await ProcessJob.attach(self._process)
            except Exception:
                self._process = None
                self._starting = None
                raise
            return
        self._family = ProcessFamily(self._process.pid)
        await asyncio.to_thread(self._family.refresh)
        self._monitor = asyncio.create_task(self._watch(self._process, self._family))

    async def _watch(self, process, family):
        exited = asyncio.ensure_future(process.wait())
        try:
            while process.returncode is None:
                await asyncio.to_thread(family.refresh)
                if self._lock.locked():
                    await asyncio.wait({exited}, timeout=.5)
                    continue
                # Descendants exist only while a request runs; an idle worker needs only occasional checks.
                self._request_started.clear()
                started = asyncio.ensure_future(self._request_started.wait())
                if not self._lock.locked():
                    await asyncio.wait({exited, started}, timeout=10, return_when=asyncio.FIRST_COMPLETED)
                started.cancel()
        finally:
            exited.cancel()
        # A crashed worker's descendants may still hold its stdout pipe open.
        # Reap them independently of the request reader waiting for EOF.
        await asyncio.to_thread(family.stop)

    async def _ensure_worker(self):
        if self._stopping is not None:
            await _drain(self._stopping)
        if self._process is not None and self._process.returncode is not None:
            await self._stop_worker()
        if self._closed:
            raise RuntimeError("The preparation worker is closed")
        if self._process is None:
            self._starting = asyncio.create_task(self._spawn())
            await asyncio.shield(self._starting)
            self._starting = None
        if self._closed:
            raise RuntimeError("The preparation worker is closed")

    async def _shutdown(self):
        if self._starting is not None:
            try:
                await self._starting
            except (OSError, RuntimeError):
                pass
            self._starting = None
        process, family = self._process, self._family
        self._process = self._family = None
        if self._monitor is not None:
            self._monitor.cancel()
            await asyncio.gather(self._monitor, return_exceptions=True)
            self._monitor = None
        if process is None:
            return
        if process.stdin is not None:
            process.stdin.close()
        await asyncio.to_thread(family.stop)
        await process.wait()

    async def _stop_worker(self):
        if self._stopping is None or self._stopping.done():
            self._stopping = asyncio.create_task(self._shutdown())
        await _drain(self._stopping)

    async def call(self, function_name, *args, progress=None, on_ready=None, timeout=1800, **kwargs):
        if function_name not in FUNCTIONS:
            raise ValueError("Unknown preparation function")
        if timeout <= 0:
            raise ValueError("Preparation timeout must be positive")
        message = {"request_id": uuid4().hex, "function": function_name,
                   "args": args, "kwargs": kwargs}
        encoded = (json.dumps(message, ensure_ascii=False, allow_nan=False,
                              default=lambda value: os.fspath(value)) + "\n").encode()
        async with self._lock:
            self._request_started.set()
            try:
                async with asyncio.timeout(timeout):
                    await self._ensure_worker()
                    process = self._process
                    process.stdin.write(encoded)
                    await process.stdin.drain()
                    while True:
                        line = await process.stdout.readline()
                        if not line:
                            raise PreparationProcessError("The preparation worker closed its output")
                        event = json.loads(line)
                        if event.get("request_id") != message["request_id"]:
                            raise PreparationProcessError("The preparation worker returned a stale response")
                        kind, value = event.get("type"), event.get("value")
                        if kind == "result":
                            if event.get("retire_worker") is True:
                                await self._stop_worker()
                            return value
                        if kind == "error":
                            raise PreparationProcessError(
                                str(value.get("message", "Preparation failed")),
                                error_type=value.get("error_type", "WorkerError"),
                            )
                        if kind not in ("progress", "ready"):
                            raise PreparationProcessError("The preparation worker returned an invalid event")
                        callback = progress if kind == "progress" else on_ready
                        if callback is not None:
                            result = callback(value)
                            if inspect.isawaitable(result):
                                await result
            except BaseException:
                await self._stop_worker()
                raise

    async def close(self):
        self._closed = True
        await self._stop_worker()
