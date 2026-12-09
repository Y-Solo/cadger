"""The stop / try flags: the controller's only lever on the LLM.

The cut is a plain file in the shared control directory - the smallest possible
surface, and one a shell can read too. /ctrl/stop means "a human is at the
keyboard, give the GPU back"; /ctrl/try means "a 'cadger try' instance holds the
GPU". Either flag makes the X-LLM-State header report "busy"; otherwise it is
"free".
"""
import os
import time

STATE_BUSY = "busy"
STATE_FREE = "free"


def _create(path):
    # 0664 so the human group can read and remove it without root. os.open's
    # mode is masked by the process umask, so chmod explicitly to guarantee the
    # group-write bit regardless of how the container was started.
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o664)
    os.close(fd)
    os.chmod(path, 0o664)


class State:
    def __init__(self, stop_path, try_path):
        self._stop = stop_path
        self._try = try_path

    def llm_state(self):
        if os.path.exists(self._stop) or os.path.exists(self._try):
            return STATE_BUSY
        return STATE_FREE

    def request_restart(self):
        """Ask the supervisor to restart the engine, through a file it already watches.

        A caller who edits the engine's flags expects them to take effect; they live in the
        engine's own run config, which the ENGINE rewrites at every setup, so that file
        cannot be watched for a restart - it would restart for ever. This marker is
        cadger's own, its content changes on every request, and conf_snapshot() includes it.
        Returns False when it could not be written, so the caller can say so.
        """
        path = os.path.join(os.path.dirname(self._stop), "restart")
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("%d\n" % time.time_ns())
        except OSError:
            return False
        try:
            os.chmod(path, 0o664)   # the human group reads it, like the other flags
        except OSError:
            pass
        return True

    def ensure_stop(self):
        """Create the stop flag. Returns True only when it was created now."""
        if os.path.exists(self._stop):
            return False
        _create(self._stop)
        return True

    def clear_stop(self):
        """Remove the stop flag. Returns True only when one was removed."""
        try:
            os.remove(self._stop)
            return True
        except FileNotFoundError:
            return False

    def clear_all(self):
        """Clear both flags at boot: a stale /ctrl/try would hold the GPU forever."""
        for path in (self._stop, self._try):
            try:
                os.remove(path)
            except OSError:
                pass
