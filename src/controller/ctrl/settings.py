"""settings.conf: hot-reloadable runtime settings.

The file lives in the state directory owned by the cadger service account; it is
changed through the API (PUT /api/v1/settings) or by root. We re-read it only
when its mtime changes: the watch loop asks for the idle limit every few
seconds, and re-parsing an unchanged file each time would be pointless work
guarding nothing.
"""
import os
import threading

# parse comes from models.py, where the writer that produces the same shape lives.
from .models import parse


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
        key = (st.st_mtime_ns, st.st_size, getattr(st, "st_ino", 0))
        with self._lock:
            if key != self._mtime:
                try:
                    with open(self._path, "r", encoding="utf-8") as fh:
                        data = parse(fh.read())
                except OSError:
                    # Keep serving the last good snapshot rather than flapping
                    # to empty on a transient read error (e.g. mid-rename).
                    return dict(self._data)
                self._mtime = key
                self._data = data
            return dict(self._data)

    def get(self, key, default=None):
        return self.all().get(key, default)


def auto_enabled(settings_path, key):
    """True only when a settings.conf switch explicitly says on/1/yes/true.

    Automatic updates are opt-in: missing or anything else means disabled.
    """
    raw = str(Settings(settings_path).get(key, "off") or "").strip().lower()
    return raw in ("1", "on", "yes", "true")
