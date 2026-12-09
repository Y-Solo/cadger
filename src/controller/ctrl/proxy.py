"""Relay to the LLM engine, streaming.

The controller sits between the LAN and the engine, so the engine's answer must
reach the client as it is produced: an SSE stream that only appeared once the
whole reply had been buffered would defeat the point. We therefore re-frame the
upstream body in HTTP/1.1 chunked encoding and flush after every piece. A status
that carries no body at all (204, 304, 1xx) is answered with no body and no
Transfer-Encoding, so we never announce a chunked body that never comes.
"""
import http.client
import logging
import threading
import time
from .state import STATE_BUSY

log = logging.getLogger("ctrl.proxy")

# Hop-by-hop headers are ours to manage: we do our own framing, so the upstream
# transfer encoding and length must not leak through.
DROP = frozenset({"connection", "keep-alive", "proxy-authenticate",
                  "proxy-authorization", "te", "trailers",
                  "transfer-encoding", "upgrade", "content-length"})

_READ_SIZE = 8192
_NO_BODY_STATUS = frozenset({204, 304})


def _has_body(status):
    return status >= 200 and status not in _NO_BODY_STATUS


class Unreachable:
    """Say a failing engine ONCE, count the retries, then say the run up when it ends.

    The engine was down and one client kept retrying: every attempt wrote the SAME
    "LLM unreachable (...): Connection reset by peer" line, about a hundred of them in six
    minutes. The first one is worth reading - it names the client and the error - and the
    ninety-nine that followed said nothing new except that time was passing; what they did
    was bury the first. So the run is kept, not printed: the first failure is logged in
    full, the repeats only raise a count, and ONE summary - how many, from which client,
    over how long - is logged when the engine answers again. Said once per outage, not once
    per attempt, the same shape the watch loop uses to hold a power-off.

    Per client on purpose: the address is the half a reader needs ("why could the NAS not
    reach the PC"), and folding two clients' failures into one count under the first
    client's name would make that line wrong.
    """

    def __init__(self, now=time.monotonic):
        self._now = now
        self._lock = threading.Lock()
        self._runs = {}   # client address -> (count, first monotonic, last monotonic)

    def failed(self, client, host, port, exc):
        """A request did not reach the engine: log the first, count the rest."""
        now = self._now()
        with self._lock:
            count, first, _ = self._runs.get(client, (0, now, now))
            self._runs[client] = (count + 1, first, now)
        if count == 0:   # first of this run: the one full line, client and error in it
            log.warning("LLM unreachable (%s -> %s:%d): %s", client, host, port, exc)

    def succeeded(self):
        """A request reached the engine: the run is over, so write its count and close it."""
        with self._lock:
            runs, self._runs = self._runs, {}
        for client, (count, first, last) in runs.items():
            if count > 1:
                log.warning("LLM reachable again: %d failed requests from %s over %.1fs",
                            count, client, last - first)


def forward(handler, ctx):
    """Relay the in-flight request to the engine.

    handler must expose: command, path, headers, read_body(),
    send_response(), send_header(), end_headers() and wfile. A rejected body
    (read_body returns None) means the idle timer is NOT rearmed.
    """
    body = handler.read_body()
    if body is None:
        return
    if ctx.llm_state() == STATE_BUSY:
        # The engine is STOPPED ON PURPOSE while a human is at the PC. That is a pause, not
        # a failure - and answering it with a doomed connection attempt followed by "LLM
        # unavailable" is how a real client came to report "the PC did not come up" about a
        # machine that was up and deliberately idle. Same status code (503), different
        # truth: the body has to carry it, and this must not look like a problem in the log.
        log.info("a human is at the PC: refusing %s as a PAUSE (engine stopped)",
                 handler.client_address[0])
        _send_paused(handler, ctx)
        return
    ctx.idle.touch()   # an accepted request is what keeps the box alive
    # ...and it is held alive for as long as it is being SERVED: a generation can outlast
    # the idle delay, and the power-off that came with it stopped the engine under the
    # answer. begin()/end() around the whole relay, with end() in the finally so no path
    # out of here leaves a request counted as in flight for ever.
    ctx.idle.begin()

    headers = {k: v for k, v in handler.headers.items() if k.lower() not in DROP}
    if ctx.config.upstream_key:
        headers["Authorization"] = "Bearer " + ctx.config.upstream_key

    conn = None
    try:
        try:
            conn = http.client.HTTPConnection(ctx.config.llm_host, ctx.config.llm_port,
                                              timeout=1800)
            conn.request(handler.command, handler.path, body=body, headers=headers)
            resp = conn.getresponse()
            # It answered: any run of failures is over, and its count is written now -
            # never before, so the summary cannot claim a total the loop is still adding to.
            ctx.unreachable.succeeded()
        except ValueError as exc:
            # http.client refuses to re-emit a header value holding a bare CR (or other
            # illegal bytes). That is the CLIENT's fault, and without this the worker died
            # with no response written at all - a traceback, and a caller left waiting.
            log.warning("refused a malformed header from %s: %s", handler.client_address[0], exc)
            _send_json_error(handler, 400, "malformed header")
            return
        except (OSError, http.client.HTTPException) as exc:
            # The client address belongs in this line: it is read when someone asks "why
            # could the NAS not reach the PC", and without it the log cannot say who asked.
            # It is said once per outage, not once per retry - see Unreachable: the client
            # that kept retrying against a down engine wrote a hundred identical lines in
            # six minutes, and the first one is the only one that carried new information.
            ctx.unreachable.failed(handler.client_address[0], ctx.config.llm_host,
                                   ctx.config.llm_port, exc)
            _send_unavailable(handler, ctx)
            return
        _relay(handler, ctx, resp)
    finally:
        if conn is not None:
            conn.close()
        ctx.idle.end()


def _relay(handler, ctx, resp):
    status = resp.status
    handler.send_response(status)
    handler.send_header("X-LLM-State", ctx.llm_state())
    for key, value in resp.getheaders():
        if key.lower() in DROP:
            continue
        handler.send_header(key, value)
    if _has_body(status):
        handler.send_header("Transfer-Encoding", "chunked")
    handler.end_headers()
    if not _has_body(status):
        return
    # read1() hands back each piece as it arrives; read(n) would block until it
    # had buffered all n bytes, which silently defeats streaming on a chunked
    # (SSE) upstream. Fall back to read() only on an exotic response object.
    read = getattr(resp, "read1", resp.read)
    try:
        while True:
            chunk = read(_READ_SIZE)
            if not chunk:
                break
            handler.wfile.write(b"%x\r\n" % len(chunk))
            handler.wfile.write(chunk)
            handler.wfile.write(b"\r\n")
            handler.wfile.flush()   # the whole point: tokens leave as they arrive
        handler.wfile.write(b"0\r\n\r\n")
        handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError):
        pass   # the client hung up; nothing left to say


def _send_paused(handler, ctx):
    """503 for the deliberate case: a human holds the GPU.

    The distinction is the whole point. A client that cannot tell "someone is using this
    machine" from "this machine failed to start" reports the first as the second, and the
    human then gets a bug report about their own presence at the keyboard.
    """
    _send_json_error(handler, 503, {
        "detail": "PAUSE - this is NOT an error: a human is using this PC, so the engine is "
                  "stopped to give them the GPU. Stop retrying; it resumes by itself once "
                  "nobody is at the keyboard.",
        "retryable": False,
        "state": "busy",
    })


def _send_unavailable(handler, ctx):
    """503 for the other case: nothing holds the GPU and the engine does not answer.

    That one IS a problem - still starting, or failed - and it is logged as one.
    """
    _send_json_error(handler, 503, {
        "detail": "the engine is not answering: it may still be starting up (a cold start "
                  "takes minutes), or it failed to start. Look at the engine logs on the PC "
                  "if this persists.",
        "retryable": True,
        "state": ctx.llm_state(),
    })


def _send_json_error(handler, status, payload):
    """Every JSON answer is framed in ONE place.

    This repeated the four headers the handler's own writer already sets, byte for byte.
    Nothing was missing at the time - but a rule written twice is how the two come to
    disagree, and the header that would go missing first is X-LLM-State, the one that tells a
    client whether the box is free.
    """
    handler._json(status, payload)
