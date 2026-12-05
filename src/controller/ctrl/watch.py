"""The watch loop: hand the GPU back to a human, let the LLM serve again when
they leave, and power the host off once it has been idle and empty long enough.

The loop is deliberately tiny and never lets a failure escape: the only thing
worse than a missed transition would be a dead thread that stops watching.
"""
import logging

from .sessions import human_session_present

log = logging.getLogger("ctrl.watch")


def watch_loop(ctx, power, stop_event):
    no_human = 0
    while not stop_event.is_set():
        try:
            no_human = _tick(ctx, power, no_human)
        except Exception as exc:  # noqa: BLE001 - keep watching through anything
            log.warning("watch loop: %s", exc)
        stop_event.wait(ctx.config.poll_secs)


def _tick(ctx, power, no_human):
    if human_session_present(ctx.config):
        if ctx.state.ensure_stop():
            log.info("human session detected -> wrote %s: cutting the LLM",
                     ctx.config.stop_path)
        return 0

    # Nobody at the keyboard: let the LLM serve again, but only after a couple
    # of polls so a fast logout/login does not flap the GPU.
    no_human += 1
    if no_human >= ctx.config.human_clear_polls and ctx.state.clear_stop():
        log.info("no human session -> cleared %s: the LLM may serve again",
                 ctx.config.stop_path)

    idle = ctx.idle.idle_seconds()
    limit = ctx.idle_limit()
    if limit > 0 and idle > limit and power.due():
        log.info("nobody logged in and idle for %.0fs -> power off", idle)
        power.perform()
    return no_human
