"""The bundle of collaborators the handler and the watch loop share.

Passing one object keeps the request handler free of globals, which is what lets
the tests mount the real server against a temporary control directory and a fake
upstream without patching module attributes. It also holds the idle clock: only
an accepted request calls touch(), so a rejected one (401/403/413) cannot keep
the box alive.
"""
import threading
import time

from .logging import get_logger
from .models import Models
from .settings import Settings
from .state import State


class IdleClock:
    def __init__(self, now=time.monotonic):
        self._now = now
        self._last = now()
        self._lock = threading.Lock()

    def touch(self):
        with self._lock:
            self._last = self._now()

    def idle_seconds(self):
        with self._lock:
            return self._now() - self._last


class Context:
    def __init__(self, config):
        self.config = config
        self.settings = Settings(config.settings_path)
        self.state = State(config.stop_path, config.try_path)
        self.models = Models(config.models_path, config.known_path)
        self.idle = IdleClock()
        self.log = get_logger("ctrl")

    def allowed_clients(self):
        """settings.conf may override the allowlist without a restart."""
        raw = (self.settings.get("ALLOWED_CLIENTS") or "").strip()
        if raw:
            return {c.strip() for c in raw.split(",") if c.strip()}
        return set(self.config.allowed_clients)

    def idle_limit(self):
        """Seconds of inactivity before power-off; 0 disables it."""
        raw = self.settings.get("IDLE_TIMEOUT")
        if raw is not None:
            try:
                return int(raw)
            except ValueError:
                self.log.warning("IDLE_TIMEOUT=%r in settings.conf is not an "
                                 "integer, using the environment default", raw)
        return self.config.idle_timeout

    def proxy_port(self):
        raw = self.settings.get("PROXY_PORT")
        if raw is not None:
            try:
                return int(raw)
            except ValueError:
                pass
        return self.config.proxy_port

    def engine(self):
        return self.settings.get("ENGINE", "strata")

    def llm_state(self):
        return self.state.llm_state()
