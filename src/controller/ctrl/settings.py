"""settings.conf: hot-reloadable runtime settings.

The file lives in the group-writable control directory, so a member of the
cadger group can change the idle timeout or the engine with no root and no
restart. We re-read it only when its mtime changes: the watch loop asks for the
idle limit every few seconds, and re-parsing an unchanged file each time would
be pointless work guarding nothing.
"""
import os
import threading

# parse comes from models.py, where the writer that produces the same shape lives: the two
# were byte-identical copies, and a rule stated twice is a rule that drifts.
from .models import parse   # noqa: F401  (re-exported: settings.parse is the name callers use)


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
