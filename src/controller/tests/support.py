"""Shared harness: a real controller server on an ephemeral port, in front of a
fake upstream engine, over a temporary control directory.

Nothing here touches /ctrl, a real LLM or the machine: every path comes from
CADGER_CTRL and every port is 0 (chosen by the kernel). The power backend is
forced to 'log' so a test can never shut anything down.
"""
import http.client
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ctrl.api import make_server
from ctrl.config import Config
from ctrl.context import Context


class _Upstream(BaseHTTPRequestHandler):
    """A stand-in for the engine: JSON replies and a slow chunked SSE stream."""
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        # Under /v1/, the one prefix the controller relays: anything else is answered 404
        # by the controller before a relay is ever attempted, so a relay test must live
        # on the relayed surface.
        if self.path.startswith("/v1/stream"):
            self._stream()
        elif self.path.startswith("/v1/nobody"):
            self.send_response(204)
            self.end_headers()
        elif self.path.startswith("/v1/boom"):
            self.close_connection = True
            self.wfile.write(b"")   # drop without a response
        else:
            self._json(200, {"object": "list", "path": self.path,
                             # What the engine RECEIVED, which is the only place a proxy's
                             # forwarding can be observed: its own response says nothing
                             # about it.
                             "headers": dict(self.headers)})

    def do_POST(self):
        self._json(200, {"object": "list", "path": self.path,
                         "headers": dict(self.headers)})

    def _stream(self):
        # Three chunks, spaced out: a client that only sees them at the end is
        # not streaming, so the test can measure the gap.
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for i in range(3):
            data = ("data: chunk-%d\n\n" % i).encode()
            self.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
            self.wfile.flush()
            time.sleep(0.15)
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


class _UpstreamServer:
    def __init__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class _ControllerServer:
    def __init__(self, ctx):
        self.server = make_server(ctx, host="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class ServerTestCase(unittest.TestCase):
    """Base for tests that need the real HTTP server against a fake upstream."""

    def start(self, max_body=None, idle="60", backend="log", extra=None):
        self.tmp = tempfile.mkdtemp(prefix="cadger-ctrl-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ctrl = self.tmp   # the control directory the server uses

        self.upstream = _UpstreamServer().start()
        self.addCleanup(self.upstream.stop)

        # The API token every route now sits behind. A distinct one per test, so a
        # test that forgets the header cannot pass on a stale default.
        self.token = "test-" + os.urandom(12).hex()
        env = {
            "CADGER_CTRL": self.tmp,
            "LLM_HOST": "127.0.0.1",
            "LLM_PORT": str(self.upstream.port),
            "CADGER_POWEROFF_BACKEND": backend,
            "CADGER_API_KEY": self.token,
        }
        if max_body is not None:
            env["CADGER_MAX_BODY"] = str(max_body)
        if extra:
            env.update(extra)

        self.cfg = Config.load(env)
        # The settings a human changes go where they go on a real machine:
        # settings.conf, read by Context. Putting them in the environment would
        # test a path this project deliberately removed.
        if idle is not None:
            with open(os.path.join(self.tmp, "settings.conf"), "w") as fh:
                fh.write("IDLE_TIMEOUT=%s\n" % idle)
        self.ctx = Context(self.cfg)
        self.app = _ControllerServer(self.ctx).start()
        self.addCleanup(self.app.stop)
        self.port = self.app.port

    # --- client helpers -----------------------------------------------------
    def request(self, method, path, headers=None, body=None, auth=True):
        h = dict(headers or {})
        # The token rides on every request unless the caller is testing its absence.
        # An explicit Authorization in `headers` wins, so a wrong-token test works.
        if auth and not any(k.lower() == "authorization" for k in h):
            h["Authorization"] = "Bearer " + self.token
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=h)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, dict(resp.getheaders()), data
        finally:
            conn.close()

    def raw(self, data, auth=True):
        """Send raw bytes and read the whole reply, for malformed requests.

        `auth` injects the token right after the request line, so a malformed-request
        test still reaches the rule it means to exercise (a bad Content-Length must
        answer 400, not 401).
        """
        if auth:
            nl = data.find(b"\r\n")
            if nl != -1:
                data = (data[:nl] + b"\r\nAuthorization: Bearer " +
                        self.token.encode() + data[nl:])
        import socket
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
            sock.sendall(data)
            chunks = []
            while True:
                piece = sock.recv(65536)
                if not piece:
                    break
                chunks.append(piece)
            return b"".join(chunks)

    def write_settings(self, text):
        path = os.path.join(self.ctrl, "settings.conf")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        # Force a distinct mtime on every write so the live reload is
        # deterministic even on a filesystem with coarse timestamps.
        self._mtime_bump = getattr(self, "_mtime_bump", 0) + 1_000_000_000
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + self._mtime_bump))

    def write_flag(self, name):
        with open(os.path.join(self.ctrl, name), "w", encoding="utf-8") as fh:
            fh.write("")
