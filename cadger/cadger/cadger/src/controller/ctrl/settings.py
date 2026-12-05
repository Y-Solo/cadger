"""settings.conf: hot-reloadable runtime settings.

The file lives in the group-writable control directory, so a member of the
cadger group can change the idle timeout or the allowlist with no root and no
restart. We re-read it only when its mtime changes: the watch loop asks for the
idle limit every few seconds, and re-parsing an unchanged file each time would
be pointless work guarding nothing.
"""
import os
import threading


def parse(text):
    """KEY=VALUE lines. Comments and blanks are skipped, last value wins.

    Last-wins matches fs.sh's kv_get (tail -1), so a file edited by hand with a
    duplicate line behaves the same everywhere it is read.
    """
    data = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key.strip()] = value.strip()
    return data


class Settings:
    def __init__(self, path):
        self._path = path
        self._lock = threading.Lock()
        self._mtime = None
        self._data = {}

    def all(self):
        try:
            st = os.stat(self._path)
        except OSError:
            return {}
        with self._lock:
            if st.st_mtime_ns != self._mtime:
                try:
                    with open(self._path, "r", encoding="utf-8") as fh:
                        data = parse(fh.read())
                except OSError:
                    # Keep serving the last good snapshot rather than flapping
                    # to empty on a transient read error (e.g. mid-rename).
                    return dict(self._data)
                self._mtime = st.st_mtime_ns
                self._data = data
            return dict(self._data)

    def get(self, key, default=None):
        return self.all().get(key, default)
