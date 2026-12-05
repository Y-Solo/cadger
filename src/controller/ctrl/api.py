"""HTTP entry point: allowlist, optional bearer token, the control API, and a
streaming relay to the engine for everything else.

It binds 0.0.0.0 because the container runs with Network=host and must see the
client's real address; the allowlist, not the bind address, is what keeps it
private. Every response - including the framework's own parse errors - carries
X-LLM-State, so a client can always tell busy from free.
"""
import hmac
import json
import os
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .config import client_allowed

from . import proxy
from .models import valid_name

log = logging.getLogger("ctrl.api")

_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    # Bound a stalled socket: BaseHTTPRequestHandler turns this into a clean
    # connection close instead of a worker thread held open indefinitely.
    timeout = 300

    def log_message(self, fmt, *args):
        pass   # we log deliberately, not for every byte

    @property
    def ctx(self):
        return self.server.ctx

    # --- error path ---------------------------------------------------------
    def send_error(self, code, message=None, explain=None):
        # Overridden so even a framework parse error carries X-LLM-State.
        try:
            short = self.responses[code][0]
        except (KeyError, TypeError):
            short = "error"
        text = message or short
        body = ("%d %s\n" % (code, text)).encode("utf-8", "replace")
        self.send_response(code, text)
        self.send_header("X-LLM-State", self.ctx.llm_state())
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if code != 304 and not (100 <= code < 200):
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    # --- client checks ------------------------------------------------------
    def check_client(self):
        """Reject off-allowlist hosts and, when configured, a missing token.

        Applied to every route, including the relay: the LAN-facing socket must
        never forward an unauthenticated request to the engine.
        """
        ip = self.client_address[0]
        if not client_allowed(ip, self.ctx.allowed_clients()):
            log.warning("rejected IP %s", ip)
            self.send_error(403, "forbidden")
            return False
        key = self.ctx.config.client_key
        if key:
            # Compare as BYTES. The header arrives latin-1 decoded, and
            # compare_digest() raises TypeError on a non-ASCII str - one crafted
            # header would otherwise crash the handler.
            given = (self.headers.get("Authorization") or "").encode("latin-1", "ignore")
            if not hmac.compare_digest(given, b"Bearer " + key.encode("utf-8")):
                log.warning("rejected %s: bad token", ip)
                self.send_error(401, "unauthorized")
                return False
        return True

    def read_body(self):
        """Read the request body, refusing malformed or oversized ones.

        Returns the bytes, b"" when there is none, or None when the request was
        already rejected (the error response has been sent). The size check runs
        BEFORE any read, so an oversized body is never buffered.
        """
        raw = self.headers.get("Content-Length")
        if raw is None:
            if self.command in _BODY_METHODS:
                self.send_error(411, "length required")
                return None
            return b""
        try:
            length = int(raw)
        except ValueError:
            self.send_error(400, "bad Content-Length")
            return None
        if length < 0:
            self.send_error(400, "bad Content-Length")
            return None
        if length > self.ctx.config.max_body:
            log.warning("refused a %s-byte body from %s", raw, self.client_address[0])
            self.send_error(413, "request body too large")
            return None
        return self.rfile.read(length) if length else b""

    # --- responses ----------------------------------------------------------
    def _json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("X-LLM-State", self.ctx.llm_state())
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # --- routes -------------------------------------------------------------
    def _health(self):
        # Liveness probe: the IP allowlist still applies, but no token is
        # required and it does NOT rearm the idle timer - a ping must never look
        # like "use".
        if not client_allowed(self.client_address[0], self.ctx.allowed_clients()):
            log.warning("rejected IP %s (/health)", self.client_address[0])
            self.send_error(403, "forbidden")
            return
        self.send_response(200)
        self.send_header("X-LLM-State", self.ctx.llm_state())
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def _config(self):
        if not self.check_client():
            return
        self._json(200, {
            "idle_timeout": self.ctx.idle_limit(),
            "proxy_port": self.ctx.proxy_port(),
            "allowed_clients": sorted(self.ctx.allowed_clients()),
            "auth": "token" if self.ctx.config.client_key else "allowlist-only",
        })

    def _models(self):
        if not self.check_client():
            return
        cfg = self.ctx.models.read()
        self._json(200, {
            "object": "list",
            "engine": self.ctx.engine(),
            "active": {"family": cfg.get("FAMILY", ""), "model": cfg.get("MODEL", "")},
            "known": self.ctx.models.known(),
            "state": self.ctx.llm_state(),
        })

    def _select_model(self):
        if not self.check_client():
            return
        raw = self.read_body()
        if raw is None:
            return
        try:
            data = json.loads(raw or b"{}")
        except (ValueError, TypeError):
            self.send_error(400, "bad json")
            return
        if not isinstance(data, dict):
            self.send_error(400, "bad json")
            return
        family = str(data.get("family", "")).strip()
        model = str(data.get("model", "")).strip()
        if not valid_name(family) or not valid_name(model):
            self.send_error(400, "family and model must start with a letter or "
                                 "digit and use only A-Za-z0-9._+/:- (max 128)")
            return
        # A 'file' model is a .gguf in the shared folder: refuse the switch when it is
        # not there. The engine would restart and fail, and the caller would have to
        # read container logs to learn why.
        if family == "file" and not os.path.exists(self.ctx.models.gguf_path(model)):
            log.warning("selected file model is absent: %s", model)
            self.send_error(404, "no such file in the shared folder: %s" % model)
            return
        try:
            self.ctx.models.select(family, model)
        except OSError as exc:
            log.warning("cannot write models.conf: %s", exc)
            self.send_error(500, "cannot write models.conf")
            return
        self.ctx.idle.touch()   # an accepted request rearms the timer
        log.info("model selected -> %s/%s", family, model)
        self._json(200, {"ok": True, "family": family, "model": model})

    # --- dispatch -----------------------------------------------------------
    def _dispatch(self, method):
        path = urlsplit(self.path).path
        normalized = path.rstrip("/") or "/"
        if method == "GET" and (path == "/health" or path.startswith("/health/")):
            return self._health()
        if method == "GET" and normalized == "/models":
            return self._models()
        if method == "GET" and normalized == "/config":
            return self._config()
        if method == "POST" and normalized == "/models/select":
            return self._select_model()
        return proxy.forward(self, self.ctx)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_OPTIONS(self):
        self._dispatch("OPTIONS")


class Controller(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    ctx = None   # set by make_server(); the handler reaches it via self.server


def make_server(ctx, host="0.0.0.0", port=None):
    """Build the HTTP server, binding port 0 in tests for an ephemeral port."""
    if port is None:
        port = ctx.config.proxy_port
    server = Controller((host, port), Handler)
    server.ctx = ctx
    return server
