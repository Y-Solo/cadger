"""Powering the host off, one attempt at a time.

A failing shut-down must never become a tight retry loop: we count failures,
log the first one, and space further attempts with a bounded exponential
backoff (5s, 10s, 30s, then 60s). The backend is selectable so a test or a
sandbox can use 'log' - which only records the intent and executes nothing -
and a machine can disable automatic power-off entirely with 'none'.
"""
import logging
import subprocess
import time

from . import config as _config

log = logging.getLogger("ctrl.power")

# Seconds to wait before the nth consecutive attempt (the last value repeats).
_BACKOFF = (5, 10, 30, 60)

# loginctl no longer has a poweroff verb (systemd >= 25x); the D-Bus action,
# covered by our single polkit rule, is the real path. systemctl is the fallback.
_BUSCTL = ["busctl", "call", "org.freedesktop.login1",
           "/org/freedesktop/login1", "org.freedesktop.login1.Manager",
           "PowerOff", "b", "false"]
_SYSTEMCTL = ["systemctl", "poweroff"]


class PowerManager:
    def __init__(self, backend, now=time.monotonic, runner=subprocess.run):
        if backend not in _config.POWEROFF_BACKENDS:
            raise ValueError("unknown power backend %r" % backend)
        self.backend = backend
        self._now = now
        self._runner = runner
        self._failures = 0
        self._next = 0.0
        self.enabled = backend != "none"

    def due(self):
        """True when an attempt is allowed right now (never spins on failure)."""
        return self.enabled and self._now() >= self._next

    def perform(self):
        """Attempt a power-off, honouring the backoff. True on success."""
        if not self.due():
            return False
        try:
            ok = self._run()
        except Exception as exc:  # noqa: BLE001 - the watch loop must never die
            log.warning("power-off backend %s raised: %s", self.backend, exc)
            ok = False
        if ok:
            self._failures = 0
            self._next = float("inf")   # nothing left to retry
            log.info("power-off requested (backend=%s)", self.backend)
        else:
            self._failures += 1
            delay = _BACKOFF[min(self._failures - 1, len(_BACKOFF) - 1)]
            self._next = self._now() + delay
            log.warning("power-off attempt failed (backend=%s, failure %d), "
                        "next attempt in %ds", self.backend, self._failures, delay)
        return ok

    def _run(self):
        if self.backend == "log":
            log.info("power-off backend 'log': would power the host off "
                     "(nothing is executed)")
            return True
        if self.backend == "busctl":
            return self._exec(_BUSCTL)
        if self.backend == "systemctl":
            return self._exec(_SYSTEMCTL)
        return self._exec(_BUSCTL) or self._exec(_SYSTEMCTL)   # auto

    def _exec(self, cmd):
        try:
            result = self._runner(cmd, capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("%s failed: %s", cmd[0], exc)
            return False
        if result.returncode == 0:
            return True
        log.warning("%s rc=%s: %s", " ".join(cmd), result.returncode,
                    (result.stderr or "").strip())
        return False
