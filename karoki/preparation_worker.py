"""Resident preparation interpreter; stdout is a request-scoped event channel."""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import importlib
import json
import os
from pathlib import Path
import queue
import signal
import sys
import threading
import traceback

from karoki.preparation_process import FUNCTIONS, ProcessFamily


def execute(function_name, args, kwargs, *, progress, on_ready):
    """Import models only when first requested, preserving module caches thereafter."""
    function = getattr(importlib.import_module(FUNCTIONS[function_name]), function_name)
    return function(*args, **kwargs)


def serve(input_stream, output_stream, *, executor=execute, activity=None):
    def send(request_id, kind, value, **fields):
        output_stream.write(json.dumps({"request_id": request_id, "type": kind, "value": value, **fields},
                                      ensure_ascii=False, allow_nan=False, default=os.fspath) + "\n")
        output_stream.flush()

    with redirect_stdout(sys.stderr):
        for line in input_stream:
            request_id = None
            try:
                if activity is not None:
                    activity.set()
                request = json.loads(line)
                request_id = request.get("request_id")
                if not isinstance(request_id, str) or not request_id:
                    raise ValueError("Preparation requests need a request identifier")
                name, args, kwargs = request["function"], request["args"], request["kwargs"]
                if name not in FUNCTIONS or not isinstance(args, list) or not isinstance(kwargs, dict):
                    raise ValueError("Invalid preparation request")
                result = executor(name, args, kwargs,
                                  progress=lambda value, identifier=request_id: send(identifier, "progress", value),
                                  on_ready=lambda value, identifier=request_id: send(identifier, "ready", value))
                send(request_id, "result", result)
            except BaseException as error:
                traceback.print_exc(file=sys.stderr)
                send(request_id, "error", {"error_type": type(error).__name__, "message": str(error)})
                # A failed task may leave model/library globals unsafe to reuse.
                return 1
            finally:
                if activity is not None:
                    activity.clear()
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--parent-pid", type=int, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    # Preserve one private protocol FD. Native prints and every child process
    # inherit stderr as stdout, so library output cannot corrupt JSON messages.
    output = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    if os.name == "nt":
        # The controller's job object owns this process and its descendants.
        os._exit(serve(sys.stdin, output))
    family = ProcessFamily(os.getpid())
    disconnected, stopping, activity = (threading.Event() for _ in range(3))
    finishing = threading.Lock()
    requests = queue.Queue()

    def read_requests():
        try:
            for line in sys.stdin:
                requests.put(line)
        finally:
            disconnected.set()
            requests.put(None)

    def stop(_number=None, _frame=None):
        stopping.set()

    def finish(code):
        with finishing:
            try:
                family.stop(include_root=False)
            finally:
                os._exit(code)

    def watch_parent():
        idle_checks = 0
        while not stopping.wait(.5):
            # The parent check is free; the ps-based family scan runs every 0.5 s only while a request runs.
            idle_checks = 0 if activity.is_set() else idle_checks + 1
            if idle_checks % 20 == 0:
                family.refresh()
            if os.getppid() != args.parent_pid or disconnected.is_set() and activity.is_set():
                break
        finish(1)

    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, stop)
    threading.Thread(target=read_requests, daemon=True).start()
    threading.Thread(target=watch_parent, daemon=True).start()
    code = 1
    try:
        if os.getppid() == args.parent_pid:
            code = serve(iter(requests.get, None), output, activity=activity)
    finally:
        finish(code)


if __name__ == "__main__":
    main()
