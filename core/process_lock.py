"""Detect a second process using the same data directory.

The memory and knowledge stores keep their state in memory and rewrite
whole JSON files, so two processes on one data/ (several API workers, or
main.py next to the API) silently lose each other's writes. The API takes
this lock at startup and logs a warning when another process holds it.

It is an operating-system file lock, released automatically when the
process ends, so a crash never leaves a stale lock behind.
"""

import os

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class DataDirLock:
    def __init__(self, path):
        self.path = path
        self._file = None

    def acquire(self) -> bool:
        """Take the lock without waiting. False if another holder has it."""
        if self._file is not None:
            return True
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        file = open(self.path, "a+b")
        try:
            file.seek(0)
            if os.name == "nt":
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            file.close()
            return False
        self._file = file
        return True

    def release(self) -> None:
        if self._file is None:
            return
        try:
            self._file.seek(0)
            if os.name == "nt":
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            self._file.close()
            self._file = None
