"""Local service owned by the WebView2 window. stdin EOF ends the session."""
import asyncio
import logging
import msvcrt
import os
from pathlib import Path
import socket
import sys

import pywintypes
import uvicorn
import win32pipe

from karoki.controller import create_app, _lan_address, PollingAccessFilter
from karoki.pipeline import make_pipeline
from karoki.required_resources import RequiredResources, clean_retired
from karoki.windows_runtime import ProcessJob


def watch_launcher(server):
    # A blocking CRT read on stdin can deadlock native module initialization
    # (including NumPy on the first song). The launcher only closes this pipe.
    try:
        win32pipe.PeekNamedPipe(msvcrt.get_osfhandle(sys.stdin.fileno()), 0)
    except pywintypes.error as error:
        if error.winerror != 109:  # ERROR_BROKEN_PIPE
            logging.exception("Launcher pipe check failed")
        server.should_exit = True
    else:
        if not server.should_exit:
            asyncio.get_running_loop().call_later(.25, watch_launcher, server)


async def main():
    job = ProcessJob(os.getpid())
    clean_retired(RequiredResources(Path.cwd()))
    log = Path("data/controller")
    log.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=log / "windows.log", encoding="utf-8", level=logging.INFO)
    logging.getLogger("uvicorn.access").addFilter(PollingAccessFilter())
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(("0.0.0.0", 8080))
        except OSError:
            sock.bind(("0.0.0.0", 0))
        port = sock.getsockname()[1]
        address = _lan_address()
        pipeline = make_pipeline(f"http://{address}:{port}", headless="--headless" in sys.argv)
        app = create_app(pipeline, allowed_hosts=("localhost", "127.0.0.1", address),
                         lan_url=lambda: f"http://{_lan_address()}:{port}")
        server = uvicorn.Server(uvicorn.Config(app, proxy_headers=False, log_config=None))

        watch_launcher(server)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started and not task.done():
            await asyncio.sleep(.05)
        if server.started:
            print(f"READY {port}", flush=True)
        await task
    job.release()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        logging.exception("Desktop startup failed")
        raise
