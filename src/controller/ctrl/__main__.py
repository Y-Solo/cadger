"""Entry point: python3 -m ctrl.

Loads and validates the configuration, clears any stale flags, starts the watch
loop and serves the API until SIGTERM or SIGINT. The shutdown is deliberate:
the signal handler only sets an event and asks the server to stop - the actual
serve_forever() loop unwinds in the main thread and we close the socket before
exiting, so no half-open listener is left behind.
"""
import signal
import sys
import threading

from . import config as config_mod
from .api import make_server
from .context import Context
from .logging import get_logger, setup
from .power import PowerManager
from .watch import watch_loop


def main(argv=None):
    setup()
    log = get_logger("ctrl")
    try:
        cfg = config_mod.Config.load()
    except config_mod.ConfigError as exc:
        log.error("invalid configuration: %s", exc)
        return 2

    ctx = Context(cfg)
    # Fresh boot: a stale /ctrl/try (crashed 'cadger try') would hold the GPU
    # forever. Both flags start cleared.
    ctx.state.clear_all()

    power = PowerManager(cfg.poweroff_backend)
    # These are the EFFECTIVE values - settings.conf first, then the built-in default -
    # because this line is what a log reader trusts. Printing the environment copy sent
    # people chasing a bug that was not there. GET /config reports the same pair.
    log.info("starting: port=%d llm=%s:%d idle=%ds backend=%s auth=none (trusted LAN: "
             "any host that can reach this port is served - never expose it)",
             ctx.proxy_port(), cfg.llm_host, cfg.llm_port, ctx.idle_limit(),
             cfg.poweroff_backend)

    stop_event = threading.Event()
    watcher = threading.Thread(target=watch_loop, args=(ctx, power, stop_event),
                               name="cadger-watch", daemon=True)
    watcher.start()

    server = make_server(ctx)

    def _shutdown(signum, _frame):
        log.info("signal %d received, shutting down", signum)
        stop_event.set()
        # shutdown() must not run in the thread that owns serve_forever().
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    try:
        server.serve_forever()
    finally:
        server.server_close()
        stop_event.set()
        log.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
