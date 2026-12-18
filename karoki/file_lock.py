"""Exclusive locks held until the caller closes its lock file."""

import os


def lock_exclusive(file, *, blocking=True):
    if os.name != "nt":
        import fcntl

        fcntl.flock(file, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        return

    import msvcrt
    import pywintypes
    import win32con
    import win32file
    import winerror

    # Always lock byte zero, independent of the append handle's file position.
    flags = win32con.LOCKFILE_EXCLUSIVE_LOCK
    if not blocking:
        flags |= win32con.LOCKFILE_FAIL_IMMEDIATELY
    try:
        win32file.LockFileEx(msvcrt.get_osfhandle(file.fileno()), flags, 0, 1, pywintypes.OVERLAPPED())
    except pywintypes.error as error:
        if error.winerror == winerror.ERROR_LOCK_VIOLATION:
            raise BlockingIOError("Lock is busy") from error
        raise
