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


def forward(handler, ctx):
    """Relay the in-flight request to the engine.

    handler must expose: command, path, headers, read_body(), check_client(),
    send_response(), send_header(), end_headers() and wfile. A rejected body
    (read_body returns None) means the idle timer is NOT rearmed.
    """
    if not handler.check_client():
        return
    body = handler.read_body()
    if body is None:
        return
    ctx.idle.touch()   # an accepted request is what keeps the box alive

    headers = {k: v for k, v in handler.headers.items() if k.lower() not in DROP}
    if ctx.config.upstream_key:
        headers["Authorization"] = "Bearer " + ctx.config.upstream_key

    conn = None
    try:
        conn = http.client.HTTPConnection(ctx.config.llm_host, ctx.config.llm_port,
                                          timeout=1800)
        conn.request(handler.command, handler.path, body=body, headers=headers)
        resp = conn.getresponse()
    except (OSError, http.client.HTTPException) as exc:
        log.warning("LLM unreachable: %s", exc)
        if conn is not None:
            conn.close()
        _send_unavailable(handler, ctx)
        return
    try:
        _relay(handler, ctx, resp)
    finally:
        conn.close()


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


def _send_unavailable(handler, ctx):
    body = b"LLM unavailable"
    handler.send_response(503)
    handler.send_header("X-LLM-State", ctx.llm_state())
    handler.send_header("Content-Type", "text/plain; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)
