"""The host the controller drives: systemd and the kernel's boot id.

Everything the controller does outside its own files goes through this small
interface (systemctl start/stop/is-active/show, boot id). Tests substitute a
fake host, so the whole state machine is exercised without systemd or root.
"""
import logging
import subprocess

from . import state as state_mod

log = logging.getLogger("ctrl.host")


class SystemHost:
    def __init__(self, config, runner=subprocess.run):
        self._config = config
        self._runner = runner

    def boot_id(self):
        return state_mod.read_boot_id(self._config.boot_id_file)

    def _systemctl(self, *args, timeout=30):
        cmd = [self._config.systemctl_bin, *args]
        try:
            return self._runner(cmd, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("%s failed: %s", " ".join(cmd), exc)
            return None

    def unit_active(self, unit):
        # "activating" / "deactivating" / "reloading" all count as "the unit is in
        # transition, not at rest": `systemctl start --no-block` returns before the job
        # is done, and a unit that is still DEACTIVATING must not be reported stopped -
        # otherwise the controller starts it again while its stop job is running.
        result = self._systemctl("is-active", unit, timeout=10)
        if result is None:
            return False
        return result.stdout.strip() in ("active", "activating", "reloading", "deactivating")

    def unit_loaded(self, unit):
        result = self._systemctl("show", "-p", "LoadState", "--value", unit, timeout=10)
        if result is None or result.returncode != 0:
            return False
        return result.stdout.strip() == "loaded"

    def start_unit(self, unit):
        result = self._systemctl("start", "--no-block", unit, timeout=30)
        if result is None or result.returncode != 0:
            detail = "" if result is None else (result.stderr or result.stdout or "").strip()
            log.warning("cannot start %s: %s", unit, detail or "systemctl failed")
            return False
        return True

    def start_unit_wait(self, unit, timeout=30):
        """Start a oneshot unit and wait for it to finish (bounded by timeout)."""
        result = self._systemctl("start", unit, timeout=timeout)
        if result is None or result.returncode != 0:
            detail = "" if result is None else (result.stderr or result.stdout or "").strip()
            log.warning("cannot run %s: %s", unit, detail or "systemctl failed")
            return False
        return True

    def stop_unit(self, unit):
        result = self._systemctl("stop", "--no-block", unit, timeout=30)
        if result is None or result.returncode != 0:
            detail = "" if result is None else (result.stderr or result.stdout or "").strip()
            log.warning("cannot stop %s: %s", unit, detail or "systemctl failed")
            return False
        return True
