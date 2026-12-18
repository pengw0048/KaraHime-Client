"""Process ownership and the line-oriented mpv pipe for the Windows desktop."""

import json
import time
from uuid import uuid4

import pywintypes
import win32api
import win32con
import win32file
import win32job
import win32pipe


class ProcessJob:
    """Children inherit the job. Closing its last handle reaps even detached descendants."""

    def __init__(self, pid):
        self.handle = win32job.CreateJobObject(None, "KaraHime-" + uuid4().hex)
        info = win32job.QueryInformationJobObject(self.handle, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.handle, win32job.JobObjectExtendedLimitInformation, info)
        process = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid)
        try:
            win32job.AssignProcessToJobObject(self.handle, process)
        finally:
            process.Close()

    @classmethod
    async def attach(cls, process):
        try:
            return cls(process.pid)
        except Exception:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.communicate()
            raise

    def release(self):
        """Let a cleanly stopped job leader exit with its normal status."""
        info = win32job.QueryInformationJobObject(self.handle, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] &= ~win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.handle, win32job.JobObjectExtendedLimitInformation, info)
        self.stop()

    def stop(self):
        if self.handle is not None:
            self.handle.Close()
            self.handle = None


def pipe_reply(name, command):
    deadline = time.monotonic() + 5
    try:
        pipe = win32file.CreateFile(name, win32con.GENERIC_READ | win32con.GENERIC_WRITE, 0,
                                    None, win32con.OPEN_EXISTING, 0, None)
        try:
            payload = json.dumps({"command": list(command), "request_id": 1}) + "\n"
            win32file.WriteFile(pipe, payload.encode())
            pending = bytearray()
            while time.monotonic() < deadline:
                available = win32pipe.PeekNamedPipe(pipe, 0)[1]
                if not available:
                    time.sleep(.002)
                    continue
                pending.extend(win32file.ReadFile(pipe, min(available, 65536))[1])
                while b"\n" in pending:
                    line, _, pending = pending.partition(b"\n")
                    response = json.loads(line)
                    if response.get("request_id") == 1:
                        return response
            raise TimeoutError("Player IPC timeout")
        finally:
            pipe.Close()
    except pywintypes.error as error:
        raise OSError("Player pipe unavailable") from error
