"""The watch loop: one controller.tick() per poll, never lets an exception escape.

The loop is deliberately tiny: the only thing worse than a missed transition
would be a dead thread that stops watching. Everything it decides is in
controller.py.
"""
import logging

from .controller import engine_listening  # noqa: F401  (re-exported for tests)

log = logging.getLogger("ctrl.watch")


def watch_loop(ctx, controller, stop_event):
    while not stop_event.is_set():
        try:
            controller.tick()
        except Exception as exc:  # noqa: BLE001 - keep watching through anything
            log.warning("watch loop: %s", exc)
        stop_event.wait(ctx.config.poll_secs)
