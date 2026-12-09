"""The bundle of collaborators the handler and the watch loop share.

Passing one object keeps the request handler free of globals, which is what lets
the tests mount the real server against a temporary control directory and a fake
upstream without patching module attributes. It also holds the idle clock: only
an accepted request calls touch(), so a rejected one (400/411/413) cannot keep
the box alive.
"""
import threading
import time

from .logging import get_logger
from .models import Models
from .proxy import Unreachable
from .settings import Settings
from .state import State


class IdleClock:
    """How long since this machine was last ASKED to do something.

    Two facts, and both are needed: WHEN activity last happened, and whether a request is
    being SERVED right now. Without the second, a generation longer than the idle delay
    looks exactly like an idle machine - the timer was rearmed when the request arrived and
    never after, so a ten-minute answer against a five-minute delay powered the host off in
    the middle of it, and the park that comes first stops the engine: that is a caller's
    queue being cut, not a slow reply.

    So a request marks itself in flight for as long as it is being served, and the timer is
    rearmed when it FINISHES. An idle delay therefore means "this long with nothing asked
    and nothing being served", which is what the machine's owner understands it to mean.
    """

    def __init__(self, now=time.monotonic):
        self._now = now
        self._last = now()
        self._lock = threading.Lock()
        self._inflight = 0

    def touch(self):
        with self._lock:
            self._last = self._now()

    def idle_seconds(self):
        with self._lock:
            return self._now() - self._last

    def begin(self):
        """A request is being served from now on: nothing may power this off."""
        with self._lock:
            self._inflight += 1

    def end(self):
        """It is done. The wait starts from HERE, not from when it arrived."""
        with self._lock:
            self._inflight = max(0, self._inflight - 1)
            self._last = self._now()

    def inflight(self):
        with self._lock:
            return self._inflight


class Context:
    def __init__(self, config):
        self.config = config
        self.settings = Settings(config.settings_path)
        self.state = State(config.stop_path, config.try_path)
        self.models = Models(config.models_path, config.known_path)
        self.idle = IdleClock()
        # The engine's outages, so a retrying client writes one line and not a hundred:
        # this lives with the other shared collaborators because it must outlast a request.
        self.unreachable = Unreachable()
        self.log = get_logger("ctrl")

    def idle_limit(self):
        """Seconds of inactivity before power-off; 0 disables it."""
        raw = self.settings.get("IDLE_TIMEOUT")
        if raw is not None:
            try:
                return int(raw)
            except ValueError:
                self.log.warning("IDLE_TIMEOUT=%r in settings.conf is not an "
                                 "integer, using the built-in default", raw)
        return self.config.idle_timeout

    def proxy_port(self):
        """The port the API listens on: settings.conf, then the built-in default."""
        raw = self.settings.get("PROXY_PORT")
        if raw is not None:
            try:
                port = int(raw)
            except ValueError:
                port = None
            if port is not None and 1 <= port <= 65535:
                return port
            self.log.warning("PROXY_PORT=%r in settings.conf is not a usable port, "
                             "using the built-in default %d", raw, self.config.proxy_port)
        return self.config.proxy_port

    def engine(self):
        return self.settings.get("ENGINE", "llamacpp")

    def llm_state(self):
        return self.state.llm_state()
