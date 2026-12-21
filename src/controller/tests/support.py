"""Shared harness: a real controller + API server on an ephemeral port, in front of
a fake upstream engine, a fake systemd host and a temporary state directory.

Nothing here touches /var/lib/cadger, a real engine, systemd or the machine: every
path lives under a temporary directory, the host and power backends are fakes, and
the human-session / engine-listening probes are patched on the controller module.
"""
import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from ctrl.api import make_server
from ctrl.config import Config
from ctrl.context import Context
from ctrl.controller import Controller

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
TOKEN = "test-token-0123456789abcdef0123456789"
UNIT = "cadger-engine-polystrata.service"


class FakeHost:
    """Stands in for systemd: units are loaded on demand, start/stop update `active`."""

    def __init__(self, boot_id="boot-0001"):
        self.boot_id_value = boot_id
        self.units_loaded = True
        self.loaded = set()
        self.active = set()
        self.deactivating = set()
        self.deactivate_on_stop = False
        self.calls = []
        self.start_result = True
        self.start_marks_active = True

    def boot_id(self):
        return self.boot_id_value

    def unit_active(self, unit):
        return unit in self.active or unit in self.deactivating

    def unit_loaded(self, unit):
        return self.units_loaded or unit in self.loaded

    def start_unit(self, unit):
        self.calls.append(("start", unit))
        if not self.start_result:
            return False
        if self.start_marks_active:
            self.active.add(unit)
            self.deactivating.discard(unit)
        return True

    def start_unit_wait(self, unit, timeout=30):
        self.calls.append(("start-wait", unit))
        return True

    def stop_unit(self, unit):
        self.calls.append(("stop", unit))
        self.active.discard(unit)
        if self.deactivate_on_stop:
            self.deactivating.add(unit)
        return True


class FakePower:
    """PowerManager stand-in: records keep_awake and perform()."""

    def __init__(self, enabled=True):
        self.enabled = enabled
        self.due_value = True
        self.performs = 0
        self.kept = []
        self.fail = False

    def keep_awake(self, wanted):
        self.kept.append(bool(wanted))

    def due(self):
        return self.enabled and self.due_value

    def perform(self):
        if not self.due():
            return False
        if self.fail:
            self.performs += 1
            return False
        self.performs += 1
        self.due_value = False
        return True


class Harness:
    def __init__(self, boot_id="boot-0001", human=False, ready=False, write_defaults=True,
                 env=None):
        self.tmp = tempfile.TemporaryDirectory(prefix="cadger-test-")
        self.dir = self.tmp.name
        self.host = FakeHost(boot_id)
        self.power = FakePower()
        self.human = human
        self.ready = ready
        self.env = {
            "CADGER_CTRL": self.dir,
            "CADGER_STATE_DIR": self.dir,
            "CADGER_POWEROFF_BACKEND": "log",
            "CADGER_BOOT_ID_FILE": os.path.join(self.dir, "boot_id"),
            "CADGER_TOKEN_FILE": os.path.join(self.dir, "api-token"),
            "CADGER_POLL_SECS": "1",
            "CADGER_BENCH_TIMEOUT": "60",
        }
        self.env.update(env or {})
        self.config = Config.load(self.env)
        if write_defaults:
            self.write_defaults()
        self._human_patch = mock.patch(
            "ctrl.controller.human_session_present",
            side_effect=lambda config=None, runner=None: self.human)
        self._listen_patch = mock.patch(
            "ctrl.controller.engine_listening",
            side_effect=lambda config=None, opener=None: self.ready)
        self._human_patch.start()
        self._listen_patch.start()
        self.ctx = Context(self.config, host=self.host, power=self.power)
        self.controller = Controller(self.ctx, self.host, self.power)
        self._server = None
        self._thread = None

    # --- files -------------------------------------------------------------
    def write(self, rel, text, mode=0o640):
        path = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.chmod(path, mode)
        return path

    def read(self, rel):
        with open(os.path.join(self.dir, rel), "r", encoding="utf-8") as fh:
            return fh.read()

    def write_defaults(self):
        with open(os.path.join(REPO_ROOT, "engines", "polystrata.conf"),
                  "r", encoding="utf-8") as fh:
            descriptor = fh.read()
        self.write("engines/polystrata.conf", descriptor)
        self.write("settings.conf", "IDLE_TIMEOUT=300\nENGINE=polystrata\n")
        self.write("models.conf", "REF=file:test.gguf\nFAMILY=file\nMODEL=test.gguf\nVISION=no\n")
        self.write("engine.env", "# extra settings\n")
        self.write("known.list", "file:test.gguf\n")
        self.write("data/gguf/test.gguf", "GGUF")
        self.write("host", "GPU_NAME=Test GPU\nGPU_VRAM_MIB=24576\nGPU_DRIVER=580.65\n"
                           "RECORDED=2026-01-01T00:00:00Z\n")
        self.write("api-token", TOKEN + "\n", mode=0o600)

    # --- control -----------------------------------------------------------
    def set_human(self, value):
        self.human = bool(value)

    def set_ready(self, value):
        self.ready = bool(value)

    def tick(self):
        self.controller.tick()

    def snapshot(self):
        return self.controller.snapshot()

    @property
    def phase(self):
        return self.controller.phase

    def calls(self):
        return list(self.host.calls)

    # --- HTTP server -------------------------------------------------------
    def start_server(self):
        self._server = make_server(self.ctx, host="127.0.0.1", port=0)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def request(self, method, path, body=None, headers=None, token=None):
        hdrs = dict(headers or {})
        if token is not None:
            hdrs["Authorization"] = "Bearer " + token
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=data, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            try:
                payload = json.loads(raw.decode("utf-8")) if raw else None
            except ValueError:
                payload = raw.decode("utf-8", "replace")
            return resp.status, payload, dict(resp.getheaders())
        finally:
            conn.close()

    def stop_server(self):
        if self._server is not None:
            self._server.stopping = True
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=5)
            self._server = None

    def close(self):
        self.stop_server()
        self._human_patch.stop()
        self._listen_patch.stop()
        self.tmp.cleanup()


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
        self.server.seen.append(("GET", self.path, dict(self.headers)))
        if self.path == "/v1/models":
            self._json(200, {"object": "list", "data": [{"id": "fake"}]})
            return
        if self.path == "/v1/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for piece in (b"data: one\n\n", b"data: two\n\n"):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            return
        self._json(404, {"error": "nope"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.server.seen.append(("POST", self.path, dict(self.headers), body))
        self._json(200, {"ok": True, "echo": len(body)})


class UpstreamServer:
    def __init__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
        self.server.seen = []
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class ServerTestCase(unittest.TestCase):
    """A Harness with the API server started; closed automatically."""

    def setUp(self):
        self.h = Harness().start_server()

    def tearDown(self):
        self.h.close()
