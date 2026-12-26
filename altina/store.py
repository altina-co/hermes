"""What the plugin keeps on disk, in a folder and files only the owner can read.

key.json   the key of the connection Altina has confirmed, whose account it is, and a task that came with it
task.json  the task in hand: its id, then its run, then the report waiting to be sent
done.json  the ids of the latest finished tasks
lock       held by the one process that polls
changing   held for the moment in which key.json is replaced or removed

Only the process with `lock` touches task.json and done.json. Any process may replace key.json, because the
person can type /altina in a chat that another Hermes process runs.
"""

import contextlib
import fcntl
import json
import os
from pathlib import Path


class Store:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        os.chmod(self.folder, 0o700)
        self._lock = None

    def read(self, name):
        try:
            return json.loads((self.folder / f"{name}.json").read_text())
        except (FileNotFoundError, ValueError):
            return None

    def write(self, name, value):
        """Replace the file in one step, so a crash leaves the old one or the new one."""
        draft = self.folder / f"{name}.new"
        draft.unlink(missing_ok=True)
        fd = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as file:
            json.dump(value, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(draft, self.folder / f"{name}.json")
        self._sync()

    def delete(self, name):
        (self.folder / f"{name}.json").unlink(missing_ok=True)
        self._sync()

    def key(self):
        """The key of the confirmed connection, or None."""
        return (self.read("key") or {}).get("key")

    def replace_key(self, record, expected=None):
        """Put `record` (None: nothing) in place of the connection, and give back the key that was there.

        With `expected`, only while that is still the key: whoever acts on an answer to an old key must
        not remove a newer one. Returns False if it wasn't.
        """
        with self._changing():
            before = self.key()
            if expected is not None and before != expected:
                return False
            if record is None:
                self.delete("key")
            else:
                self.write("key", record)
            return before

    @contextlib.contextmanager
    def _changing(self):
        fd = os.open(self.folder / "changing", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def lock(self):
        """True if this process is the one that polls. The lock goes when the process does."""
        if self._lock is None:
            fd = os.open(self.folder / "lock", os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                return False
            self._lock = fd
        return True

    def unlock(self):
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None

    def _sync(self):
        fd = os.open(self.folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
