"""Entry point: python3 -m ctrl (the systemd service cadger-controller.service).

Loads and validates the configuration, builds the host/power/controller
collaborators, starts the watch loop and serves the API until SIGTERM or SIGINT.
The signal handler only sets an event and asks the server to stop; the actual
serve_forever() loop unwinds in the main thread.
"""
import signal
import sys
import threading

from . import config as config_mod
from .api import make_server
from .context import Context
from .controller import Controller
from .host import SystemHost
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

    host = SystemHost(cfg)
    power = PowerManager(cfg.poweroff_backend)
    ctx = Context(cfg, host=host, power=power)
    controller = Controller(ctx, host, power)
    log.info("starting: port=%d llm=%s:%d idle=%ds backend=%s auth=bearer from LAN "
             "(loopback trusted)", ctx.proxy_port(), cfg.llm_host, cfg.llm_port,
             ctx.idle_limit(), cfg.poweroff_backend)

    stop_event = threading.Event()
    watcher = threading.Thread(target=watch_loop, args=(ctx, controller, stop_event),
                               name="cadger-watch", daemon=True)
    server = make_server(ctx)

    def _shutdown(signum, _frame):
        log.info("signal %d received, shutting down", signum)
        server.stopping = True
        stop_event.set()
        # shutdown() must not run in the thread that owns serve_forever().
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    watcher.start()
    try:
        server.serve_forever()
    finally:
        server.stopping = True
        server.server_close()
        stop_event.set()
        try:
            power.keep_awake(False)
        except Exception:  # noqa: BLE001
            pass
        log.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
