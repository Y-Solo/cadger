"""The bundle of collaborators the handler, the controller and the watch loop share.

Passing one object keeps the request handler free of globals, which is what lets
the tests mount the real server against a temporary directory and a fake host
without patching module attributes. It also holds the idle clock: only an
accepted request calls touch(), so a rejected one (400/401/411/413) cannot keep
the PC alive.
"""
import queue
import threading
import time

from .config import DEFAULT_ENGINE
from .logging import get_logger
from .models import Models
from .proxy import Unreachable
from .settings import Settings
from .state import BootState


class IdleClock:
    """How long since this PC was last ASKED to do something.

    Two facts, and both are needed: WHEN activity last happened, and whether a request is
    being SERVED right now. Without the second, a generation longer than the idle delay
    looks exactly like an idle machine. So a request marks itself in flight for as long as
    it is being served, and the timer is rearmed when it FINISHES. An idle delay therefore
    means "this long with nothing asked and nothing being served".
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
        """A request is being served from now on: nothing may power this PC off."""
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


class EventBus:
    """In-process publish/subscribe for GET /api/v1/events (SSE).

    A slow client never blocks a publisher or a state transition: its queue is
    bounded and a new event is dropped when the queue is full (the client then
    re-reads GET /state).
    """

    def __init__(self, history=5):
        self._lock = threading.Lock()
        self._subs = set()
        self._seq = 0
        self._history = []
        self._history_len = history

    def subscribe(self):
        q = queue.Queue(maxsize=32)
        with self._lock:
            self._subs.add(q)
            latest = list(self._history)
        for item in latest:
            try:
                q.put_nowait(item)
            except queue.Full:
                break
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subs.discard(q)

    def publish(self, kind, payload):
        with self._lock:
            self._seq += 1
            item = (self._seq, kind, payload)
            self._history.append(item)
            self._history = self._history[-self._history_len:]
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(item)
            except queue.Full:
                pass


class Context:
    def __init__(self, config, host=None, power=None):
        self.config = config
        self.settings = Settings(config.settings_path)
        self.boot = BootState(config.boot_state_path, config.boot_id_file,
                              reader=(host.boot_id if host is not None else None))
        self.models = Models(config.models_path, config.known_path)
        self.idle = IdleClock()
        # The engine's outages, so a retrying client writes one line and not a hundred:
        # this lives with the other shared collaborators because it must outlast a request.
        self.unreachable = Unreachable()
        self.events = EventBus()
        self.log = get_logger("ctrl")
        self.host = host
        self.power = power
        self.controller = None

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
        """The port the API listens on (fixed at install: CADGER_PROXY_PORT)."""
        return self.config.proxy_port

    def engine(self):
        return self.settings.get("ENGINE", DEFAULT_ENGINE)

    def llm_state(self):
        if self.controller is not None:
            return self.controller.llm_state()
        return "free"

    def phase(self):
        if self.controller is not None:
            return self.controller.phase
        return "booting"
