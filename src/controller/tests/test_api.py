import json
import time
import unittest
from unittest import mock

from tests.support import Harness, ServerTestCase, TOKEN, UNIT, UpstreamServer


class ApiBasicsTests(ServerTestCase):
    def test_health_and_state(self):
        status, doc, headers = self.h.request("GET", "/api/v1/health")
        self.assertEqual(status, 200)
        self.assertTrue(doc["ok"])
        self.assertIn("version", doc)
        status, doc, headers = self.h.request("GET", "/api/v1/state")
        self.assertEqual(status, 200)
        self.assertEqual(doc["phase"], "booting")
        self.assertEqual(doc["engine"], "polystrata")
        self.assertEqual(doc["model"]["family"], "file")
        self.assertEqual(doc["proxy_port"], 8081)
        self.assertEqual(headers.get("X-LLM-State"), "free")
        self.assertIn("bench_values", doc["capabilities"])
        self.assertEqual(doc["capabilities"]["bench_values"], ["quick", "thorough"])

    def test_errors_are_json_with_a_code(self):
        status, doc, _ = self.h.request("GET", "/api/v1/nope")
        self.assertEqual(status, 404)
        self.assertEqual(doc["error"]["code"], "not_found")
        self.assertIn("message", doc["error"])
        status, doc, headers = self.h.request("POST", "/api/v1/state", body={})
        self.assertEqual(status, 405)
        self.assertEqual(doc["error"]["code"], "method_not_allowed")
        self.assertIn("Allow", {k.title(): v for k, v in headers.items()})
        status, doc, _ = self.h.request("GET", "/nope")
        self.assertEqual(status, 404)

    def test_loopback_needs_no_token_but_a_remote_client_does(self):
        with mock.patch("ctrl.api._LOOPBACK", frozenset()):
            status, doc, headers = self.h.request("GET", "/api/v1/state")
            self.assertEqual(status, 401)
            self.assertEqual(doc["error"]["code"], "unauthorized")
            self.assertIn("WWW-Authenticate", headers)
            status, doc, _ = self.h.request("GET", "/api/v1/state", token="wrong")
            self.assertEqual(status, 401)
            status, doc, _ = self.h.request("GET", "/v1/models")
            self.assertEqual(status, 401)
            status, doc, _ = self.h.request("GET", "/api/v1/state", token=TOKEN)
            self.assertEqual(status, 200)
            self.assertEqual(doc["phase"], "booting")
        # loopback without a token is trusted
        status, doc, _ = self.h.request("GET", "/api/v1/state")
        self.assertEqual(status, 200)


class ApiControlTests(ServerTestCase):
    def test_settings_get_and_put(self):
        status, doc, _ = self.h.request("GET", "/api/v1/settings")
        self.assertEqual(status, 200)
        self.assertEqual(doc, {"idle_timeout": 300, "engine": "polystrata",
                               "engine_auto_update": False, "cadger_auto_update": False,
                               "proxy_port": 8081})
        status, doc, _ = self.h.request("PUT", "/api/v1/settings", body={"idle_timeout": 120})
        self.assertEqual(status, 200)
        self.assertEqual(doc["changed"], ["IDLE_TIMEOUT"])
        self.assertEqual(doc["idle_timeout"], 120)
        status, doc, _ = self.h.request("PUT", "/api/v1/settings", body={"engine": "nope"})
        self.assertEqual(status, 400)
        self.assertEqual(doc["error"]["code"], "no_such_engine")
        status, doc, _ = self.h.request("PUT", "/api/v1/settings", body={"proxy_port": 1})
        self.assertEqual(status, 400)
        status, doc, _ = self.h.request("PUT", "/api/v1/settings", body={"idle_timeout": "abc"})
        self.assertEqual(status, 400)
        status, doc, _ = self.h.request("PUT", "/api/v1/settings", body={"engine": "polystrata"})
        self.assertEqual(status, 200)
        self.assertEqual(doc["engine"], "polystrata")
        self.assertEqual(doc["note"], "nothing changed")     # same engine: no restart, no false note

    def test_putting_the_same_engine_while_serving_does_not_restart_it(self):
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        status, doc, _ = self.h.request("PUT", "/api/v1/settings", body={"engine": "polystrata"})
        self.assertEqual(status, 200)
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        self.assertEqual(self.h.calls().count(("stop", UNIT)), 0)

    def test_engine_env_get_put_and_refusals(self):
        status, doc, _ = self.h.request("GET", "/api/v1/engine/env")
        self.assertEqual(status, 200)
        self.assertEqual(doc["env"], {})
        status, doc, _ = self.h.request("PUT", "/api/v1/engine/env",
                                        body={"set": {"CONTEXT": "131072", "KV": "q8_0"}})
        self.assertEqual(status, 200)
        self.assertEqual(doc["env"], {"CONTEXT": "131072", "KV": "q8_0"})
        self.assertIn("CONTEXT=131072", self.h.read("engine.env"))
        for bad in ({"set": {"PATH": "/x"}}, {"set": {"API_KEY": "x"}}, {"set": {"CONTEXT": ""}},
                    {"set": {"FAMILY": "x"}}, {"set": {"BAD KEY": "x"}},
                    {"set": {"A": "line\nbreak"}}, {"unset": "CONTEXT"}, {"nope": 1}):
            with self.subTest(bad=bad):
                status, doc, _ = self.h.request("PUT", "/api/v1/engine/env", body=bad)
                self.assertEqual(status, 400, doc)
                self.assertEqual(doc["error"]["code"], "bad_request")
        status, doc, _ = self.h.request("PUT", "/api/v1/engine/env", body={"unset": ["KV"]})
        self.assertEqual(status, 200)
        self.assertEqual(doc["env"], {"CONTEXT": "131072"})
        self.assertNotIn("KV=", self.h.read("engine.env"))

    def test_engine_flags_roundtrip(self):
        run = "data/polystrata-src/terminal/strata-file-test.gguf.json"
        self.h.write(run, json.dumps({"args": ["--model", "/data/gguf/test.gguf"],
                                      "user_args": []}))
        status, doc, _ = self.h.request("GET", "/api/v1/engine/flags")
        self.assertEqual(status, 200)
        self.assertEqual(doc["flags"], [])
        self.assertTrue(doc["flags_path"].endswith("strata-file-test.gguf.json"))
        status, doc, _ = self.h.request("PUT", "/api/v1/engine/flags",
                                        body={"set": ["--threads", "8"]})
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["flags"], ["--threads", "8"])
        status, doc, _ = self.h.request("PUT", "/api/v1/engine/flags",
                                        body={"set": ["--threads", "4"], "clear": []})
        self.assertEqual(status, 200)
        self.assertEqual(doc["flags"], ["--threads", "4"])
        status, doc, _ = self.h.request("PUT", "/api/v1/engine/flags",
                                        body={"clear": ["--threads", "--no-draft"]})
        self.assertEqual(status, 200)
        self.assertEqual(doc["flags"], [])
        self.assertEqual(doc["not_cleared"], ["--no-draft"])
        self.assertIn("--threads", self.h.read(run + ".bak"))
        status, doc, _ = self.h.request("PUT", "/api/v1/engine/flags",
                                        body={"set": ["--api-key", "x"]})
        self.assertEqual(status, 400)
        status, doc, _ = self.h.request("PUT", "/api/v1/engine/flags", body={"set": []})
        self.assertEqual(status, 400)

    def test_engine_flags_without_a_run_config(self):
        status, doc, _ = self.h.request("GET", "/api/v1/engine/flags")
        self.assertEqual(status, 200)
        self.assertEqual(doc["flags"], [])
        status, doc, _ = self.h.request("PUT", "/api/v1/engine/flags", body={"set": ["--x"]})
        self.assertEqual(status, 404)
        self.assertEqual(doc["error"]["code"], "not_found")

    def test_models_list_and_select(self):
        status, doc, _ = self.h.request("GET", "/api/v1/models")
        self.assertEqual(status, 200)
        self.assertEqual(doc["engine"], "polystrata")
        self.assertTrue(doc["model_selected"])
        self.assertEqual(doc["active"]["family"], "file")
        self.assertIn("file:test.gguf", doc["available"])
        status, doc, _ = self.h.request("POST", "/api/v1/model",
                                        body={"family": "file", "model": "missing.gguf"})
        self.assertEqual(status, 404)
        status, doc, _ = self.h.request("POST", "/api/v1/model", body={"family": "file"})
        self.assertEqual(status, 400)
        status, doc, _ = self.h.request("POST", "/api/v1/model", body={"context": "128k"})
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["context"], "131072")
        status, doc, _ = self.h.request("POST", "/api/v1/model", body={"context": "10"})
        self.assertEqual(status, 400)
        status, doc, _ = self.h.request("POST", "/api/v1/model", body={"kv": "q4_0"})
        self.assertEqual(status, 400)
        status, doc, _ = self.h.request("POST", "/api/v1/model",
                                        body={"family": "file", "model": "test.gguf",
                                              "vision": "yes", "kv": None})
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["vision"], "yes")
        self.assertEqual(doc["kv"], "")
        conf = self.h.read("models.conf")
        self.assertIn("FAMILY=file", conf)
        self.assertIn("MODEL=test.gguf", conf)
        self.assertIn("VISION=yes", conf)
        self.assertNotIn("KV=", conf)
        status, doc, _ = self.h.request("POST", "/api/v1/model", body={"vision": "maybe"})
        self.assertEqual(status, 400)

    def test_engines_and_engine_switch(self):
        status, doc, _ = self.h.request("GET", "/api/v1/engines")
        self.assertEqual(status, 200)
        polystrata = doc["engines"][0]
        self.assertEqual(polystrata["name"], "polystrata")
        self.assertTrue(polystrata["active"])
        self.assertEqual(polystrata["problems"], [])
        self.assertEqual(polystrata["capabilities"]["bench"]["env"], "TUNE")
        self.assertEqual(polystrata["capabilities"]["bench"]["values"], ["quick", "thorough"])
        status, doc, _ = self.h.request("GET", "/api/v1/engine")
        self.assertEqual(status, 200)
        self.assertEqual(doc["descriptor"]["TITLE"], "PolyStrata")
        self.assertEqual(doc["runtime"]["unit"], UNIT)
        self.assertFalse(doc["runtime"]["running"])
        status, doc, _ = self.h.request("POST", "/api/v1/engine", body={"name": "polystrata"})
        self.assertEqual(status, 200)
        self.assertFalse(doc["changed"])
        status, doc, _ = self.h.request("POST", "/api/v1/engine", body={"name": "nope"})
        self.assertEqual(status, 400)
        self.assertEqual(doc["error"]["code"], "no_such_engine")
        status, doc, _ = self.h.request("POST", "/api/v1/engine", body={"name": "../x"})
        self.assertEqual(status, 400)

    def test_logs_host_doctor_operations(self):
        status, doc, _ = self.h.request("GET", "/api/v1/engine/logs?lines=10")
        self.assertEqual(status, 200)
        self.assertEqual(doc["engine"], "polystrata")
        self.assertIn("log_tail", doc)
        self.assertIn("launch_tail", doc)
        self.assertIn("last_start", doc)
        status, doc, _ = self.h.request("GET", "/api/v1/engine/logs?lines=0")
        self.assertEqual(status, 400)
        status, doc, _ = self.h.request("GET", "/api/v1/host")
        self.assertEqual(status, 200)
        self.assertEqual(doc["gpu"]["name"], "Test GPU")
        self.assertEqual(doc["gpu"]["vram_mib"], "24576")
        status, doc, _ = self.h.request("GET", "/api/v1/doctor")
        self.assertEqual(status, 200)
        self.assertTrue(doc["ok"], doc)
        self.assertTrue(any(c["name"] == "bench" and c["status"] == "ok" for c in doc["checks"]))
        status, doc, _ = self.h.request("GET", "/api/v1/operations")
        self.assertEqual(status, 200)
        self.assertEqual(doc["operations"], [])
        status, doc, _ = self.h.request("GET", "/api/v1/operations/nope")
        self.assertEqual(status, 404)
        self.assertEqual(doc["error"]["code"], "not_found")

    def test_wake_and_restart(self):
        status, doc, _ = self.h.request("POST", "/api/v1/wake", body={})
        self.assertEqual(status, 200)
        self.assertEqual(doc["phase"], "booting")
        self.h.set_human(True)
        self.h.tick()
        self.assertEqual(self.h.phase, "human")
        status, doc, _ = self.h.request("POST", "/api/v1/wake", body={})
        self.assertEqual(status, 409)
        self.assertEqual(doc["error"]["code"], "human_present")
        status, doc, _ = self.h.request("POST", "/api/v1/restart", body={})
        self.assertEqual(status, 200)
        self.assertIn("human", doc["note"])

    def test_bench_endpoint_returns_202_and_an_operation(self):
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        self.h.set_ready(False)
        status, doc, _ = self.h.request("POST", "/api/v1/engine/bench", body={"mode": "quick"})
        self.assertEqual(status, 202, doc)
        op_id = doc["operation_id"]
        self.assertEqual(doc["operation"]["state"], "running")
        self.h.tick()
        self.assertEqual(self.h.phase, "benchmarking")
        status, op, _ = self.h.request("GET", "/api/v1/operations/%s" % op_id)
        self.assertEqual(status, 200)
        self.assertEqual(op["state"], "running")
        self.assertEqual(op["env_value"], "quick")
        status, doc, _ = self.h.request("GET", "/api/v1/operations")
        self.assertIn(op_id, [o["id"] for o in doc["operations"]])
        self.h.set_ready(True)
        self.h.tick()
        status, op, _ = self.h.request("GET", "/api/v1/operations/%s" % op_id)
        self.assertEqual(op["state"], "done")
        self.assertEqual(self.h.phase, "serving")
        status, doc, _ = self.h.request("POST", "/api/v1/engine/bench", body={"mode": "bogus"})
        self.assertEqual(status, 400)
        self.assertEqual(doc["error"]["code"], "bad_mode")

    def test_fetch_endpoint_validation_and_operation(self):
        status, doc, _ = self.h.request("POST", "/api/v1/models/fetch",
                                        body={"url": "ftp://x/a", "name": "a.gguf"})
        self.assertEqual(status, 400)
        status, doc, _ = self.h.request("POST", "/api/v1/models/fetch",
                                        body={"url": "http://127.0.0.1:1/a.gguf", "name": "../a.gguf"})
        self.assertEqual(status, 400)
        status, doc, _ = self.h.request("POST", "/api/v1/models/fetch",
                                        body={"url": "http://127.0.0.1:1/a.gguf", "name": "test.gguf"})
        self.assertEqual(status, 409)
        self.assertEqual(doc["error"]["code"], "file_exists")
        status, doc, _ = self.h.request("POST", "/api/v1/models/fetch",
                                        body={"url": "http://127.0.0.1:1/a.gguf", "name": "a.gguf"})
        self.assertEqual(status, 202)
        op_id = doc["operation_id"]
        deadline = time.time() + 5
        op = None
        while time.time() < deadline:
            status, op, _ = self.h.request("GET", "/api/v1/operations/%s" % op_id)
            if op["state"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(op["state"], "failed")
        self.assertEqual(op["kind"], "fetch")


class ApiRelayTests(unittest.TestCase):
    def setUp(self):
        self.up = UpstreamServer()
        self.h = Harness(env={"LLM_PORT": str(self.up.port)}).start_server()

    def tearDown(self):
        self.h.close()
        self.up.close()

    def test_503_carries_phase_and_retry_after_before_serving(self):
        status, doc, headers = self.h.request("GET", "/v1/models")
        self.assertEqual(status, 503)
        self.assertEqual(doc["phase"], "booting")
        self.assertEqual(doc["error"]["code"], "engine_not_ready")
        self.assertTrue(doc["retryable"])
        self.assertEqual(doc["retry_after"], 3)
        self.assertEqual(headers.get("X-LLM-State"), "free")

    def test_relay_streams_and_rewrites_the_upstream_key(self):
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        status, doc, headers = self.h.request("GET", "/v1/models")
        self.assertEqual(status, 200)
        self.assertEqual(doc["data"][0]["id"], "fake")
        status, doc, _ = self.h.request("POST", "/v1/chat/completions", body={"x": 1})
        self.assertEqual(status, 200)
        self.assertTrue(doc["ok"])
        method, path, hdrs, _body = self.up.server.seen[-1]
        self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
        self.assertEqual(hdrs.get("Authorization"), "Bearer sk-cadger-local")
        status, doc, _ = self.h.request("GET", "/v1/stream")
        self.assertEqual(status, 200)
        self.assertEqual(doc, "data: one\n\ndata: two\n\n")

    def test_remote_relay_requires_the_bearer_token(self):
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        with mock.patch("ctrl.api._LOOPBACK", frozenset()):
            status, doc, _ = self.h.request("GET", "/v1/models")
            self.assertEqual(status, 401)
            status, doc, _ = self.h.request("GET", "/v1/models", token=TOKEN)
            self.assertEqual(status, 200)
            self.assertEqual(self.up.server.seen[-1][2].get("Authorization"),
                             "Bearer sk-cadger-local")

    def test_human_then_retired_phases_are_non_retryable_503(self):
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        self.h.set_human(True)
        self.h.tick()
        self.assertEqual(self.h.phase, "human")
        status, doc, headers = self.h.request("GET", "/v1/models")
        self.assertEqual(status, 503)
        self.assertEqual(doc["phase"], "human")
        self.assertEqual(doc["error"]["code"], "human_present")
        self.assertFalse(doc["retryable"])
        self.assertIsNone(doc["retry_after"])
        self.assertEqual(headers.get("X-LLM-State"), "busy")
        self.h.set_human(False)
        self.h.tick()
        self.assertEqual(self.h.phase, "off")
        status, doc, _ = self.h.request("GET", "/v1/models")
        self.assertEqual(status, 503)
        self.assertEqual(doc["phase"], "off")
        self.assertEqual(doc["error"]["code"], "retired")
        self.assertFalse(doc["retryable"])

    def test_unreachable_engine_is_a_retryable_503(self):
        self.h.close()
        import socket
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        self.h = Harness(env={"LLM_PORT": str(port)}).start_server()
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        status, doc, _ = self.h.request("GET", "/v1/models")
        self.assertEqual(status, 503)
        self.assertEqual(doc["error"]["code"], "engine_unreachable")
        self.assertTrue(doc["retryable"])


if __name__ == "__main__":
    unittest.main()
