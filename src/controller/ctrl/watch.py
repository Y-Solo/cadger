"""The watch loop: hand the GPU back to a human, let the LLM serve again when
they leave, and power the host off once it has been idle and empty long enough.

The loop is deliberately tiny and never lets a failure escape: the only thing
worse than a missed transition would be a dead thread that stops watching.
"""
import logging
import time
import urllib.error
import urllib.request

from .sessions import human_session_present

log = logging.getLogger("ctrl.watch")

# How long the engine gets to exit before the power goes away, and how often we look.
# 25 s is generous for a server that just has to notice a file and shut down, and short
# enough that an idle power-off is still prompt.
PARK_TIMEOUT = 25.0
PARK_POLL = 0.5



def watch_loop(ctx, power, stop_event):
    no_human = 0
    said_busy = False
    while not stop_event.is_set():
        try:
            no_human, said_busy = _tick(ctx, power, no_human, said_busy)
        except Exception as exc:  # noqa: BLE001 - keep watching through anything
            log.warning("watch loop: %s", exc)
        stop_event.wait(ctx.config.poll_secs)


def _tick(ctx, power, no_human, said_busy=False):
    """One pass. Returns (no_human, said_busy) so the caller keeps both counters."""
    if human_session_present(ctx.config):
        if ctx.state.ensure_stop():
            log.info("unlocked human session detected -> wrote %s: cutting the LLM",
                     ctx.config.stop_path)
        return 0, False

    # Nobody at the keyboard: let the LLM serve again, but only after a couple
    # of polls so a fast logout/login does not flap the GPU.
    no_human += 1
    if no_human >= ctx.config.human_clear_polls and ctx.state.clear_stop():
        log.info("no human session -> cleared %s: the LLM may serve again",
                 ctx.config.stop_path)

    idle = ctx.idle.idle_seconds()
    limit = ctx.idle_limit()
    if limit <= 0 or idle <= limit or not power.due():
        return no_human, said_busy

    # The delay has run out and nobody is at the keyboard. One thing still holds the
    # power-off: a request being SERVED right now. Its answer can outlast the delay, and
    # cutting this short is not "the machine went to sleep between two requests" - the park
    # that comes first stops the engine under the answer, and takes the rest of whatever
    # the caller was sending with it. Said once per wait, not once per poll.
    inflight = ctx.idle.inflight()
    if inflight > 0:
        if not said_busy:
            log.info("power-off is due, held: %d request(s) being served", inflight)
            said_busy = True
        return no_human, said_busy

    log.info("nobody logged in and idle for %.0fs -> power off", idle)
    park_engine(ctx)
    power.perform()
    return no_human, False


def park_engine(ctx, timeout=PARK_TIMEOUT, sleep=time.sleep, listening=None):
    """Stop the engine and let it EXIT before the power goes away.

    PolyStrata keeps state on disk and rebuilds it at startup when it was not shut
    down cleanly - it says so itself: "Last time, PolyStrata did not end normally ...
    restart. That is normal: please wait". Cutting the power under a loaded engine is
    therefore what makes the NEXT wake slow, and the next wake is exactly when a remote
    client is waiting on us: the caller's own log showed that failure five times.

    The stop flag is the lever the supervisor already watches, so this reuses it rather
    than inventing a second channel - then waits for the engine's port to close. The
    wait is BOUNDED: saving power must not be held hostage by an engine that will not
    die, so a timeout powers off anyway, with a line saying so.
    """
    if listening is None:
        listening = engine_listening
    if ctx.state.ensure_stop():
        log.info("parked the engine first: wrote %s", ctx.config.stop_path)
    waited = 0.0
    while waited < timeout and listening(ctx.config):
        sleep(PARK_POLL)
        waited += PARK_POLL
    if listening(ctx.config):
        log.warning("engine still listening after %.0fs; powering off anyway", waited)
    else:
        log.info("engine stopped after %.1fs; powering off", waited)


def engine_listening(config, opener=None):
    """True while the ENGINE answers - not while its port is open.

    These are two different questions, and the difference cost a real machine 25
    pointless seconds on every power-off: the container PUBLISHES the engine's port, so
    the forwarder keeps accepting connections after the engine inside it is dead. A TCP
    connect therefore reported "still here" for a server that had stopped two seconds
    earlier, and the log said "engine still listening after 25s; powering off anyway"
    about a shutdown that had already gone perfectly.

    So ask for an ANSWER, not for a handshake: any HTTP status means the engine is up
    (503 while it is still loading is an answer), and refused / reset / silent means it
    is gone.
    """
    if opener is None:
        opener = _http_answer
    try:
        return opener("http://%s:%d/v1/models" % (config.llm_host, config.llm_port), 1.5)
    except OSError:
        return False


def _http_answer(url, timeout):
    try:
        with urllib.request.urlopen(url, timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True      # an HTTP error is still an answer: the server is there
    except (urllib.error.URLError, OSError):
        return False
