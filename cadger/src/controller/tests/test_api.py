"""End-to-end tests: the real server on an ephemeral port, a fake upstream."""
import http.client
import json
import os
import stat
import time
import unittest

from tests.support import ServerTestCase


class ClientCheckTests(ServerTestCase):
    def test_off_allowlist_rejected_on_every_route(self):
        self.start(allowed="10.0.0.1")   # our client is 127.0.0.1
        for method, path in [("GET", "/health"), ("GET", "/config"),
                             ("GET", "/models"), ("GET", "/v1/models"),
                             ("POST", "/models/select"), ("POST", "/v1/chat")]:
            status, headers, _ = self.request(method, path)
            self.assertEqual(status, 403, "%s %s" % (method, path))
            self.assertEqual(headers.get("X-LLM-State"), "free")

    def test_missing_token_is_401(self):
        self.start(token="s3cr3t")
        status, headers, _ = self.request("GET", "/models")
        self.assertEqual(status, 401)
        self.assertIn("X-LLM-State", headers)

    def test_wrong_token_is_401(self):
        self.start(token="s3cr3t")
        status, _, _ = self.request("GET", "/models",
                                    headers={"Authorization": "Bearer nope"})
        self.assertEqual(status, 401)

    def test_correct_token_is_accepted(self):
        self.start(token="s3cr3t")
        status, _, _ = self.request("GET", "/models",
                                    headers={"Authorization": "Bearer s3cr3t"})
        self.assertEqual(status, 200)

    def test_non_ascii_authorization_does_not_crash(self):
        # A crafted header must not raise inside hmac.compare_digest.
        self.start(token="s3cr3t")
        status, _, _ = self.request("GET", "/models",
                                    headers={"Authorization": "Bearer \xff\xfe"})
        self.assertEqual(status, 401)


class HealthTests(ServerTestCase):
    def test_health_ok_without_token(self):
        self.start(token="s3cr3t")
        status, headers, body = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"ok")
        self.assertEqual(headers.get("X-LLM-State"), "free")

    def test_health_does_not_rearm_idle(self):
        self.start()
        self.ctx.idle.touch()
        time.sleep(0.05)
        before = self.ctx.idle.idle_seconds()
        self.request("GET", "/health")
        after = self.ctx.idle.idle_seconds()
        self.assertGreater(after, before)   # timer kept running, not reset

    def test_rejected_request_does_not_rearm_idle(self):
        self.start(token="s3cr3t")
        self.ctx.idle.touch()
        time.sleep(0.05)
        before = self.ctx.idle.idle_seconds()
        self.request("GET", "/models")      # 401
        after = self.ctx.idle.idle_seconds()
        self.assertGreater(after, before)

    def test_accepted_request_does_rearm_idle(self):
        self.start()
        self.ctx.idle.touch()
        time.sleep(0.05)
        self.request("GET", "/v1/models")
        self.assertLess(self.ctx.idle.idle_seconds(), 0.05)


class BodyLimitTests(ServerTestCase):
    def test_oversized_body_is_413(self):
        self.start(max_body=16)
        status, headers, _ = self.request("POST", "/v1/chat", body=b"x" * 1000)
        self.assertEqual(status, 413)
        self.assertIn("X-LLM-State", headers)

    def test_body_within_limit_is_forwarded(self):
        self.start(max_body=16)
        status, _, body = self.request("POST", "/v1/chat", body=b"x" * 16)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["path"], "/v1/chat")

    def test_malformed_content_length_is_400(self):
        self.start()
        raw = self.raw(b"POST /v1/chat HTTP/1.1\r\nHost: x\r\n"
                       b"Content-Length: abc\r\nConnection: close\r\n\r\n")
        self.assertIn(b" 400 ", raw)

    def test_post_without_content_length_is_411(self):
        self.start()
        raw = self.raw(b"POST /v1/chat HTTP/1.1\r\nHost: x\r\n"
                       b"Connection: close\r\n\r\n")
        self.assertIn(b" 411 ", raw)

    def test_rejection_carries_state_header(self):
        self.start(max_body=16)
        raw = self.raw(b"POST /v1/chat HTTP/1.1\r\nHost: x\r\n"
                       b"Content-Length: 999999\r\nConnection: close\r\n\r\n")
        self.assertIn(b" 413 ", raw)
        self.assertIn(b"X-LLM-State: free", raw)


class ConfigRouteTests(ServerTestCase):
    def test_config_reports_values(self):
        self.start(allowed="127.0.0.1,::1,10.0.0.5", token="t", idle="42")
        status, _, body = self.request("GET", "/config",
                                       headers={"Authorization": "Bearer t"})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["idle_timeout"], 42)
        self.assertEqual(data["proxy_port"], 8081)
        self.assertEqual(data["auth"], "token")
        self.assertIn("10.0.0.5", data["allowed_clients"])

    def test_config_auth_is_allowlist_only_without_token(self):
        self.start()
        _, _, body = self.request("GET", "/config")
        self.assertEqual(json.loads(body)["auth"], "allowlist-only")


class ModelsRouteTests(ServerTestCase):
    def test_models_lists_before_any_select(self):
        self.start()
        status, _, body = self.request("GET", "/models")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["object"], "list")
        self.assertEqual(data["active"], {"family": "", "model": ""})
        self.assertEqual(data["known"], [])
        self.assertEqual(data["state"], "free")

    def test_select_writes_conf_and_known(self):
        self.start()
        status, _, body = self.request(
            "POST", "/models/select",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"family": "meta-llama", "model": "Llama-3-8B"}).encode())
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])

        with open(os.path.join(self.ctrl, "models.conf"), encoding="utf-8") as fh:
            conf = fh.read()
        self.assertIn("FAMILY=meta-llama", conf)
        self.assertIn("MODEL=Llama-3-8B", conf)
        self.assertIn("REF=meta-llama/Llama-3-8B", conf)

        mode = stat.S_IMODE(os.stat(os.path.join(self.ctrl, "models.conf")).st_mode)
        self.assertEqual(mode, 0o664)

        with open(os.path.join(self.ctrl, "known.list"), encoding="utf-8") as fh:
            self.assertIn("meta-llama/Llama-3-8B", fh.read())

    def test_select_then_models_reports_active(self):
        self.start()
        self.request("POST", "/models/select",
                     headers={"Content-Type": "application/json"},
                     body=json.dumps({"family": "f", "model": "m"}).encode())
        _, _, body = self.request("GET", "/models")
        self.assertEqual(json.loads(body)["active"], {"family": "f", "model": "m"})

    def test_select_rejects_invalid_name(self):
        self.start()
        status, _, _ = self.request(
            "POST", "/models/select",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"family": "../etc", "model": "m"}).encode())
        self.assertEqual(status, 400)

    def test_select_rejects_bad_json(self):
        self.start()
        status, _, _ = self.request("POST", "/models/select",
                                    headers={"Content-Type": "application/json"},
                                    body=b"{not json")
        self.assertEqual(status, 400)


class ProxyTests(ServerTestCase):
    def test_forwards_json_and_adds_state(self):
        self.start()
        status, headers, body = self.request("GET", "/v1/models")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("X-LLM-State"), "free")
        self.assertEqual(json.loads(body)["path"], "/v1/models")

    def test_forwarded_headers_exclude_hop_by_hop(self):
        self.start()
        _, headers, _ = self.request("GET", "/v1/models")
        self.assertNotIn("Connection", headers)

    def test_streaming_is_progressive(self):
        self.start()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", "/stream")
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.getheader("X-LLM-State"), "free")
            self.assertEqual(resp.getheader("Transfer-Encoding"), "chunked")

            t0 = time.monotonic()
            first = resp.read1(4096)
            t1 = time.monotonic()
            rest = b""
            while True:
                piece = resp.read1(4096)
                if not piece:
                    break
                rest += piece
            t2 = time.monotonic()
            body = first + rest
            self.assertIn(b"chunk-0", body)
            self.assertIn(b"chunk-2", body)
            # The first piece arrives at once; the stream keeps coming after,
            # which is what proves it is not buffered until the end.
            self.assertLess(t1 - t0, 0.2)
            self.assertGreater(t2 - t1, 0.2)
        finally:
            conn.close()

    def test_no_body_status_has_no_transfer_encoding(self):
        self.start()
        status, headers, body = self.request("GET", "/nobody")
        self.assertEqual(status, 204)
        self.assertNotIn("Transfer-Encoding", headers)
        self.assertEqual(body, b"")

    def test_upstream_down_is_503(self):
        self.start()
        status, headers, _ = self.request("GET", "/boom")
        self.assertEqual(status, 503)
        self.assertEqual(headers.get("X-LLM-State"), "free")


class StateTests(ServerTestCase):
    def test_busy_when_stop_flag_present(self):
        self.start()
        self.write_flag("stop")
        _, headers, _ = self.request("GET", "/health")
        self.assertEqual(headers.get("X-LLM-State"), "busy")
        _, _, body = self.request("GET", "/models")
        self.assertEqual(json.loads(body)["state"], "busy")

    def test_busy_when_try_flag_present(self):
        self.start()
        self.write_flag("try")
        _, headers, _ = self.request("GET", "/health")
        self.assertEqual(headers.get("X-LLM-State"), "busy")


class HotReloadTests(ServerTestCase):
    def test_idle_timeout_reloaded_from_settings(self):
        self.start(idle="60")
        self.write_settings("IDLE_TIMEOUT=1234\n")
        _, _, body = self.request("GET", "/config")
        self.assertEqual(json.loads(body)["idle_timeout"], 1234)

    def test_allowlist_reloaded_from_settings(self):
        self.start(allowed="127.0.0.1")
        # Live change: drop 127.0.0.1 and add another host.
        self.write_settings("ALLOWED_CLIENTS=10.9.9.9\n")
        status, _, _ = self.request("GET", "/health")
        self.assertEqual(status, 403)   # our 127.0.0.1 is now excluded

    def test_engine_reloaded_from_settings(self):
        self.start()
        self.write_settings("ENGINE=vllm\n")
        _, _, body = self.request("GET", "/models")
        self.assertEqual(json.loads(body)["engine"], "vllm")


if __name__ == "__main__":
    unittest.main()


class SelectFileModelTests(ServerTestCase):
    """A 'file' model is switched only when the file is really there: otherwise the
    engine would restart and fail, and the caller would be reading logs to find out."""

    def _select(self, family, model):
        return self.request("POST", "/models/select",
                            body=json.dumps({"family": family, "model": model}))

    def test_absent_file_is_refused(self):
        self.start()
        status, _, body = self._select("file", "nope.gguf")
        self.assertEqual(status, 404)
        self.assertIn(b"no such file", body)
        self.assertFalse(os.path.exists(os.path.join(self.ctrl, "models.conf")))

    def test_present_file_is_selected(self):
        self.start()
        gguf = os.path.join(self.ctrl, "data", "gguf")
        os.makedirs(gguf, exist_ok=True)
        with open(os.path.join(gguf, "real.gguf"), "wb") as fh:
            fh.write(b"x")
        status, _, _ = self._select("file", "real.gguf")
        self.assertEqual(status, 200)
        with open(os.path.join(self.ctrl, "models.conf")) as fh:
            self.assertIn("REF=file:real.gguf", fh.read())

    def test_catalogue_model_needs_no_file(self):
        self.start()
        status, _, _ = self._select("qwen36", "UD-Q3_K_M")
        self.assertEqual(status, 200)
