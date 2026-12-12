"""Powering the host off, one attempt at a time - and keeping it awake while it serves.

A failing shut-down must never become a tight retry loop: we count failures,
log the first one, and space further attempts with a bounded exponential
backoff (5s, 10s, 30s, then 60s). The backend is selectable so a test or a
sandbox can use 'log' - which only records the intent and executes nothing -
and a machine can disable automatic power-off entirely with 'none'.

The second half of this module is the opposite request: while the engine serves,
the machine must NOT suspend (SleepInhibitor, below). Both live here because both
are the one thing cadger does to logind, and a file per direction would only make
it easier to read one and miss the other.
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
    def __init__(self, backend, now=time.monotonic, runner=subprocess.run, inhibitor=None):
        if backend not in _config.POWEROFF_BACKENDS:
            raise ValueError("unknown power backend %r" % backend)
        self.backend = backend
        self._now = now
        self._runner = runner
        self._failures = 0
        self._next = 0.0
        self.enabled = backend != "none"
        # The machine's sleep decisions while the engine serves. Built here, not passed in,
        # so a caller cannot forget it; the watch loop asks for it in one line.
        self.inhibitor = SleepInhibitor() if inhibitor is None else inhibitor

    def keep_awake(self, wanted):
        """Hold the machine awake while the engine may serve, release it when it parks.

        Reads as one line at each call site in the watch loop on purpose: WHICH state the
        engine is in is the loop's business, and holding the lock is this module's.
        """
        self.inhibitor.keep_awake(wanted)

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


# ---------------------------------------------------------------------------
# Keeping the machine awake while it serves.
#
# The machine hands its GPU to the LLM with nobody logged in, which means the only thing on
# its display is the LOGIN SCREEN - and the login screen has a power daemon of its own
# (`gsd-power`, inside the gdm session) whose PACKAGED defaults are: suspend after 900 idle
# seconds. A resume brings the display and the engine back together, and that is the moment
# the screen can die. Measured on the machine this was written for: a boot in which the
# greeter suspended 52 times produced 26,445 aborted frames (EGL_BAD_SURFACE, about one a
# second, for ten hours) against 196 memory errors - the login screen never drew again, so
# the screens stayed black - and one of those suspends deadlocked inside nvidia_resume and
# ended in a hard power-off.
#
# cadger cannot fix a driver. What it can do is refuse to let the machine nap while cadger is
# the one holding the GPU. `sleep`, never `shutdown`: the idle power-off above is cadger's
# own decision and must keep working.
#
# The hold is a CHILD PROCESS, not a file: `systemd-inhibit` keeps the logind inhibitor for
# exactly as long as it runs, so killing it releases everything, a controller that dies takes
# it with it (they share one cgroup), and a reboot leaves nothing behind. A tool that is
# missing, or a logind that refuses, is REPORTED rather than retried silently - an inhibitor
# nobody holds is worth saying out loud, because the machine may then suspend under the GPU.
class SleepInhibitor:
    """Holds the machine awake while the engine serves, and lets go when it parks."""

    # The child does nothing but stay alive: it is the lock. A number rather than GNU's
    # "infinity" spelling, so the only thing it depends on is a POSIX sleep.
    _FOREVER = ["sleep", "2147483647"]
    _RELEASE_TIMEOUT = 5.0

    def __init__(self, spawn=None, command=None):
        self._spawn = subprocess.Popen if spawn is None else spawn
        self._command = ["systemd-inhibit", "--what=sleep", "--mode=block",
                         "--who=cadger",
                         "--why=cadger is serving this machine's GPU (it powers off when "
                         "idle, but must not suspend while the engine holds the card)"] \
            + list(self._FOREVER if command is None else command)
        self._child = None
        self._given_up = False       # a refusal or a missing tool: no retry inside this cycle
        self._death_said = None      # the last refusal reported, so a cycle is not a storm

    def held(self):
        """True while the logind lock is actually held by a live child."""
        return self._child is not None and self._child.poll() is None

    def keep_awake(self, wanted):
        """Hold the machine awake while `wanted`, release it otherwise. Idempotent.

        Called on every pass of the watch loop, so the common cases cost one poll() and
        nothing else: already held, or already released. A refusal is NOT retried inside the
        same serving cycle - one attempt per cycle, because a child that cannot be started
        would otherwise be forked every poll.
        """
        if not wanted:
            self.release()
            return
        if self._child is not None:
            if self._child.poll() is None:
                return
            self._child_exited()          # logind refused it, or it died under us
        if self._given_up:
            return
        self._start()

    def release(self):
        """Give the machine back its own sleep decisions. Safe when nothing is held."""
        # A parked engine ends the cycle: the next serving period gets one fresh attempt, so a
        # refusal that was really a hiccup heals at the next request instead of at the next poll.
        self._given_up = False
        child, self._child = self._child, None
        if child is None:
            return
        try:
            child.terminate()
            child.wait(timeout=self._RELEASE_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - the watch loop must never die
            log.warning("could not release the sleep inhibitor: %s", exc)
            return
        log.info("released the machine's own sleep decisions: a human is at the keyboard")

    def _start(self):
        try:
            self._child = self._spawn(self._command, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.PIPE)
        except FileNotFoundError:
            self._given_up = True
            log.warning("cannot hold the machine awake: %s is not in this container - the "
                        "machine may suspend while the engine serves", self._command[0])
        except Exception as exc:  # noqa: BLE001
            self._given_up = True
            log.warning("cannot hold the machine awake: %s", exc)
        else:
            log.info("holding the machine awake while the engine serves (pid %s)",
                     getattr(self._child, "pid", "?"))

    def _child_exited(self):
        """The child is gone: say why, once per distinct answer, and stop trying this cycle."""
        child, self._child = self._child, None
        self._given_up = True
        code = getattr(child, "returncode", None)
        err = ""
        stream = getattr(child, "stderr", None)
        try:
            if stream is not None:
                err = (stream.read() or b"").decode("utf-8", "replace").strip()
        except Exception:  # noqa: BLE001
            err = ""
        said = (code, err)
        if said != self._death_said:
            self._death_said = said
            log.warning("the sleep inhibitor exited (rc=%s)%s - the machine may suspend while "
                        "the engine serves", code, ": " + err if err else "")
