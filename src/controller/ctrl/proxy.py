"""Relay to the LLM engine, streaming - and the honest 503 when there is nothing to relay.

The controller is the only door to the engine: the OpenAI-compatible surface (/v1,
/v1/*, /props, /metrics) is answered by the engine only while cadger is SERVING.
In every other phase the same path answers 503 with the phase, whether retrying
makes sense, and a retry_after delay - never a generic failure.

The engine's answer must reach the client as it is produced: an SSE stream that
only appeared once the whole reply had been buffered would defeat the point. We
therefore re-frame the upstream body in HTTP/1.1 chunked encoding and flush
after every piece. A status that carries no body at all (204, 304, 1xx) is
answered with no body and no Transfer-Encoding.
"""
import http.client
import logging
import threading
import time

log = logging.getLogger("ctrl.proxy")

# Hop-by-hop headers are ours to manage: we do our own framing, so the upstream
# transfer encoding and length must not leak through.
DROP = frozenset({"connection", "keep-alive", "proxy-authenticate",
                  "proxy-authorization", "te", "trailers",
                  "transfer-encoding", "upgrade", "content-length"})

_READ_SIZE = 8192
_NO_BODY_STATUS = frozenset({204, 304})

# Phases in which waiting and retrying makes sense, and the hint we give.
_RETRY_AFTER = {"booting": 3, "idle": 5, "starting": 5, "draining": 5,
                "benchmarking": 30, "serving": 5}

_MESSAGES = {
    "human_present": "PAUSE - a human is using this PC gaming: the engine is stopped "
                     "to give them the GPU. Do not retry; cadger resumes on its own "
                     "only after a full power-off and a Wake-on-LAN.",
    "retired": "cadger is retired for this boot: a human used this PC gaming since it "
               "booted. It serves again only after a full power-off and a Wake-on-LAN.",
    "engine_not_ready": "the engine is not ready yet (phase: %s). Retry after the "
                        "indicated delay.",
    "benchmarking": "the engine is being benchmarked (phase: benchmarking). Retry "
                    "after the indicated delay.",
    "powering_off": "this PC gaming is powering off (phase: powering_off).",
    "engine_unreachable": "cadger is serving but the engine did not answer: it may be "
                          "starting up or have failed. See GET /api/v1/engine/logs.",
}


def _has_body(status):
    return status >= 200 and status not in _NO_BODY_STATUS


class Unreachable:
    """Say a failing engine ONCE, count the retries, then say the run up when it ends.

    The first failure is logged in full, the repeats only raise a count, and ONE
    summary - how many, from which client, over how long - is logged when the engine
    answers again. Per client on purpose: the address is the half a reader needs.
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
        if count == 0:
            log.warning("LLM unreachable (%s -> %s:%d): %s", client, host, port, exc)

    def succeeded(self):
        """A request reached the engine: the run is over, so write its count and close it."""
        with self._lock:
            runs, self._runs = self._runs, {}
        for client, (count, first, last) in runs.items():
            if count > 1:
                log.warning("LLM reachable again: %d failed requests from %s over %.1fs",
                            count, client, last - first)


def unavailable_payload(phase, code=None, message=None):
    """The 503 body for a phase in which the engine cannot answer."""
    if code is None:
        if phase == "human":
            code = "human_present"
        elif phase == "off":
            code = "retired"
        elif phase == "benchmarking":
            code = "benchmarking"
        elif phase == "powering_off":
            code = "powering_off"
        elif phase == "serving":
            code = "engine_unreachable"
        else:
            code = "engine_not_ready"
    retryable = phase in _RETRY_AFTER
    retry_after = _RETRY_AFTER.get(phase)
    text = message or (_MESSAGES.get(code) or "")
    if "%s" in text:
        text = text % phase
    error = {"code": code, "message": text, "details": {"phase": phase}}
    return {"error": error, "phase": phase, "retry_after": retry_after,
            "retryable": retryable}


def forward(handler, ctx):
    """Relay the in-flight request to the engine, or answer 503 with the phase.

    handler must expose: command, path, headers, read_body(), client_address,
    _json(), send_response(), send_header(), end_headers() and wfile. A rejected
    body (read_body returns None) means the idle timer is NOT rearmed.
    """
    body = handler.read_body()
    if body is None:
        return
    phase = ctx.phase()
    if phase != "serving":
        if phase == "human":
            log.info("a human is at the PC gaming: refusing %s as a PAUSE",
                     handler.client_address[0])
        handler._json(503, unavailable_payload(phase))
        return
    ctx.idle.touch()   # an accepted request is what keeps the PC alive
    # ...and it is held alive for as long as it is being SERVED: a generation can outlast
    # the idle delay. begin()/end() around the whole relay, end() in the finally.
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
            # It answered: any run of failures is over, and its count is written now.
            ctx.unreachable.succeeded()
        except ValueError as exc:
            # http.client refuses to re-emit a header value holding a bare CR.
            log.warning("refused a malformed header from %s: %s", handler.client_address[0], exc)
            _send_json_error(handler, 400, "malformed_header", "malformed header")
            return
        except (OSError, http.client.HTTPException) as exc:
            ctx.unreachable.failed(handler.client_address[0], ctx.config.llm_host,
                                   ctx.config.llm_port, exc)
            handler._json(503, unavailable_payload("serving", code="engine_unreachable"))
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


def _send_json_error(handler, status, code, message):
    handler._json(status, {"error": {"code": code, "message": message, "details": {}}})
