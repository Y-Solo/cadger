"""The per-boot latch: cadger serves only in a boot nobody has used yet.

At a cold boot (power-on, or Wake-on-LAN after a full power-off) no human session
exists yet, so cadger may start the engine on its own. The moment a human session
appears during that boot, cadger is RETIRED for the rest of that boot: the engine
is stopped, its container removed, and it is not started again when the human
logs out or when the machine resumes from suspend. Only a new boot (a new
boot_id) re-arms cadger.

The latch is persisted in state.json together with the boot_id it belongs to, so
a controller crash or restart inside the same boot cannot forget that a human
was seen.
"""
import json
import logging
import os
import time

log = logging.getLogger("ctrl.state")

_UNKNOWN_BOOT = "unknown"


def read_boot_id(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read().strip() or _UNKNOWN_BOOT
    except OSError:
        return _UNKNOWN_BOOT


class BootState:
    """The latch for the current boot: {boot_id, retired}."""

    def __init__(self, path, boot_id_file, reader=None, now=time.time):
        self._path = path
        self._boot_id_file = boot_id_file
        self._reader = reader or (lambda: read_boot_id(boot_id_file))
        self._now = now
        self.boot_id = ""
        self.retired = False
        self._load()

    def _current_boot(self):
        return self._reader()

    def _load(self):
        saved = {}
        try:
            with open(self._path, "r", encoding="utf-8") as fh:
                saved = json.load(fh)
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        current = self._current_boot()
        if saved.get("boot_id") == current and current != _UNKNOWN_BOOT:
            self.boot_id = current
            self.retired = bool(saved.get("retired"))
        else:
            # A new boot: the latch starts armed again.
            self.boot_id = current
            self.retired = False
            self._save()

    def _save(self):
        doc = {"boot_id": self.boot_id, "retired": self.retired,
               "updated": int(self._now())}
        try:
            directory = os.path.dirname(self._path) or "."
            os.makedirs(directory, exist_ok=True)
            tmp = self._path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
                fh.write("\n")
            os.replace(tmp, self._path)
        except OSError as exc:
            log.warning("cannot persist the boot latch in %s: %s", self._path, exc)

    def sync(self):
        """Re-read the boot id. True when this is a new boot (latch cleared)."""
        current = self._current_boot()
        if current == self.boot_id:
            return False
        log.info("new boot detected (%s -> %s): cadger armed again",
                 self.boot_id or "?", current)
        self.boot_id = current
        self.retired = False
        self._save()
        return True

    def retire(self):
        """A human was seen in this boot: retire cadger. True when it changed."""
        if self.retired:
            return False
        self.retired = True
        self._save()
        return True
