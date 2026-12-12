"""End-to-end tests: the real server on an ephemeral port, a fake upstream."""
import http.client
import json
import os
import stat
import time
import unittest
from unittest import mock

from ctrl import api, engine
from tests.support import ServerTestCase


class AuthTests(ServerTestCase):
    """Every route sits behind the API token - the one credential of this API.

    The LAN is the boundary, but a device that is not yours must not drive the control
    plane. The token is read from CADGER_API_KEY (the installer generates 32 random bytes
    and keeps them 0600 in the container environment). It is checked BEFORE routing, so an
    unauthenticated caller learns nothing - not even which routes exist.
    """

    ROUTES = [("GET", "/health"), ("GET", "/config"), ("GET", "/models"),
              ("GET", "/v1/models"), ("POST", "/models/select"), ("POST", "/v1/chat")]

    def test_a_request_without_a_token_is_401(self):
        self.start()
        for method, path in self.ROUTES:
            status, headers, _ = self.request(method, path, body=b"{}", auth=False)
            self.assertEqual(401, status, "%s %s" % (method, path))
            # Even a refusal carries the state header: a client can always tell busy
            # from free, auth or not.
            self.assertIn("X-LLM-State", headers)

    def test_a_wrong_token_is_401(self):
        self.start()
        status, _, _ = self.request("GET", "/config",
                                    headers={"Authorization": "Bearer nope"})
        self.assertEqual(401, status)

    def test_a_non_ascii_token_does_not_crash_the_handler(self):
        # compare_digest() raises on a non-ASCII str; a fuzzed header must answer 401,
        # never 500.
        self.start()
        status, _, _ = self.request("GET", "/health",
                                    headers={"Authorization": "Bearer \xff\xfe"})
        self.assertEqual(401, status)

    def test_an_empty_token_serves_nobody(self):
        # Fail closed: a machine whose installer never ran has no token, and an empty
        # token must mean "no access", not "every access".
        self.start(extra={"CADGER_API_KEY": ""})
        status, _, _ = self.request("GET", "/config", auth=False)
        self.assertEqual(401, status)

    def test_the_right_token_is_served_on_every_route(self):
        self.start()
        for method, path in self.ROUTES:
            status, headers, _ = self.request(method, path, body=b"{}")
            self.assertNotIn(status, (401, 403), "%s %s" % (method, path))
            self.assertIn("X-LLM-State", headers)


class HealthTests(ServerTestCase):
    def test_health_answers_and_reports_state(self):
        self.start()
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

    def test_a_refused_body_does_not_rearm_idle(self):
        # The refusal that still exists is about the SHAPE of the request (a body too
        # large, a bad length), not about who is asking. An accepted request, and only an
        # accepted one, is what keeps the box awake.
        self.start(max_body=16)
        self.ctx.idle.touch()
        time.sleep(0.05)
        before = self.ctx.idle.idle_seconds()
        status, _, _ = self.request("POST", "/models/select", body=b"x" * 64)
        after = self.ctx.idle.idle_seconds()
        self.assertEqual(413, status)
        self.assertGreater(after, before)

    def test_accepted_request_does_rearm_idle(self):
        self.start()
        self.ctx.idle.touch()
        time.sleep(0.05)
        self.request("GET", "/v1/models")
        self.assertLess(self.ctx.idle.idle_seconds(), 0.05)


    def test_select_records_the_vision_request(self):
        # A client that wants pictures read must ask for them when it switches: the
        # engine is told once, while it sets the model up, and never again.
        self.start()
        status, _, _ = self.request(
            "POST", "/models/select",
            body=b'{"family":"qwen4","model":"UD-IQ4_XS","vision":"yes"}')
        self.assertEqual(200, status)
        self.assertEqual("yes", self.ctx.models.read()["VISION"])

    def test_a_nonsense_vision_word_is_refused(self):
        self.start()
        status, _, _ = self.request(
            "POST", "/models/select",
            body=b'{"family":"qwen4","model":"UD-IQ4_XS","vision":"maybe"}')
        self.assertEqual(400, status)


class ConfigWriteTests(ServerTestCase):
    """POST /config: the runtime settings a caller may change over the LAN.

    idle_timeout and engine are the two. The port and the client list are not, and the
    message says why rather than leaving a caller to guess at a 400.
    """

    def settings_text(self):
        try:
            with open(os.path.join(self.ctrl, "settings.conf"), encoding="utf-8") as fh:
                return fh.read()
        except FileNotFoundError:
            return ""

    def test_a_caller_can_change_the_idle_timeout(self):
        self.start(idle="60")
        status, _, body = self.request("POST", "/config", body=b'{"idle_timeout": 15}')
        self.assertEqual(200, status)
        self.assertEqual(15, json.loads(body)["idle_timeout"])
        self.assertIn("IDLE_TIMEOUT=15", self.settings_text())
        _, _, body = self.request("GET", "/config")
        self.assertEqual(15, json.loads(body)["idle_timeout"], "and that is what is in force")

    def test_the_comments_in_settings_conf_survive_the_write(self):
        # The file is mostly the prose that explains each key. A writer that re-rendered it
        # would delete every word of it, which is why this one edits in place.
        self.start(idle="60")
        self.write_settings("# what the timeout means\nIDLE_TIMEOUT=60\n# and the engine\n")
        self.request("POST", "/config", body=b'{"idle_timeout": 7}')
        text = self.settings_text()
        self.assertIn("# what the timeout means", text)
        self.assertIn("IDLE_TIMEOUT=7", text)
        self.assertTrue(text.endswith("# and the engine\n"), "nothing is lost at the end")

    def test_an_unknown_setting_is_refused_with_the_reason(self):
        self.start()
        status, _, body = self.request("POST", "/config", body=b'{"proxy_port": 9999}')
        self.assertEqual(400, status)
        self.assertIn("belong to the install", body.decode())

    def test_a_client_list_cannot_be_widened_from_here(self):
        # There is no client list to widen: this port serves anything that can reach it and
        # keeps no credential at all (docs/ARCHITECTURE.md records the outage that removed
        # the allowlist cadger used to have). The refusal has to SAY that, and the old
        # wording did not - it and this comment both described a boundary sitting at the
        # keyboard in settings.conf, which no longer exists: tests/integration/test_cli.sh
        # asserts that no installer or command ever writes an ALLOWED_CLIENTS line again.
        self.start()
        status, _, body = self.request(
            "POST", "/config", body=b'{"allowed_clients": "0.0.0.0/0"}')
        self.assertEqual(400, status)
        self.assertIn("no client list to set", body.decode())

    def test_a_bad_idle_timeout_is_refused_and_nothing_is_written(self):
        self.start(idle="60")
        for bad in (b'{"idle_timeout": "soon"}', b'{"idle_timeout": -1}', b'{"idle_timeout": ""}'):
            status, _, _ = self.request("POST", "/config", body=bad)
            self.assertEqual(400, status, bad)
        self.assertIn("IDLE_TIMEOUT=60", self.settings_text())

    def test_an_engine_that_is_not_installed_is_refused_by_name(self):
        self.start()
        os.makedirs(os.path.join(self.ctrl, "engines"), exist_ok=True)
        with open(os.path.join(self.ctrl, "engines", "llamacpp.conf"), "w") as fh:
            fh.write("NAME=llamacpp\n")
        status, _, body = self.request("POST", "/config", body=b'{"engine": "vllm"}')
        self.assertEqual(400, status)
        self.assertIn("llamacpp", body.decode(), "the answer names what IS installed")
        self.assertNotIn("ENGINE=vllm", self.settings_text())

    def test_an_unreadable_engines_dir_is_not_reported_as_empty(self):
        # engines/ cannot be listed here (nothing created it), so listdir raises. The
        # answer must say the directory could not be read, not report an empty inventory:
        # "none" is an assertion about a directory this line never managed to read, and it
        # sends a caller to reinstall an engine the machine may well already have.
        self.start()
        status, _, body = self.request("POST", "/config", body=b'{"engine": "vllm"}')
        self.assertEqual(400, status)
        self.assertIn("could not be read", body.decode())
        self.assertNotIn("none", body.decode(), "it must not claim an inventory it could not read")

    def test_an_installed_engine_can_be_selected(self):
        self.start()
        os.makedirs(os.path.join(self.ctrl, "engines"), exist_ok=True)
        with open(os.path.join(self.ctrl, "engines", "llamacpp.conf"), "w") as fh:
            fh.write("NAME=llamacpp\n")
        status, _, body = self.request("POST", "/config", body=b'{"engine": "llamacpp"}')
        self.assertEqual(200, status)
        self.assertEqual("llamacpp", json.loads(body)["engine"])
        _, _, body = self.request("GET", "/models")
        self.assertEqual("llamacpp", json.loads(body)["engine"])

    def test_nothing_to_set_is_refused(self):
        self.start()
        status, _, body = self.request("POST", "/config", body=b'{}')
        self.assertEqual(400, status)
        self.assertIn("nothing to set", body.decode())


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
        self.start(idle="42")
        status, _, body = self.request("GET", "/config")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["idle_timeout"], 42)
        self.assertEqual(data["proxy_port"], 8081)

    def test_config_states_there_is_no_auth(self):
        # The key is kept in the payload - a client reads it - and its value is now the
        # truth instead of "allowlist-only", which would be a lie.
        self.start()
        status, _, data = self.request("GET", "/config")
        self.assertEqual(200, status)
        payload = json.loads(data)
        self.assertIn("none", payload["auth"])
        self.assertNotIn("allowed_clients", payload)


class ModelsRouteTests(ServerTestCase):
    def test_the_catalogue_includes_a_split_model_the_machine_holds(self):
        # The route an agent reads to learn what this machine has. A two-part set ON DISK
        # used to be invisible here - a part is not a model of its own - so a machine
        # actively serving that model answered with an EMPTY catalogue, and the setup
        # prompt's list and this one disagreed about whether the model existed at all.
        self.start()
        os.makedirs(os.path.join(self.ctrl, "engines"), exist_ok=True)
        with open(os.path.join(self.ctrl, "engines", "llamacpp.conf"), "w",
                  encoding="utf-8") as fh:
            fh.write("NAME=llamacpp\nMODEL_COUNT=1\n"
                     "MODEL_1_REF=file:Big-00001-of-00002.gguf\n"
                     "MODEL_1_PART_1=Big-00001-of-00002.gguf|10|aa\n"
                     "MODEL_1_PART_2=Big-00002-of-00002.gguf|10|bb\n")
        gguf = os.path.join(self.ctrl, "data", "gguf")
        os.makedirs(gguf, exist_ok=True)
        for name in ("Big-00001-of-00002.gguf", "Big-00002-of-00002.gguf"):
            open(os.path.join(gguf, name), "w", encoding="utf-8").close()
        _, _, body = self.request("GET", "/models")
        self.assertEqual(["file:Big-00001-of-00002.gguf"], json.loads(body)["available"])

    def test_the_active_block_reports_whether_images_are_read(self):
        # The one selection field that can make a start FAIL: "vision": "yes" makes the
        # engine load a picture reader it must find in the store. A caller that cannot see
        # it is a caller that sends an image and gets a machine that never came up.
        self.start()
        status, _, _ = self.request(
            "POST", "/models/select",
            body=json.dumps({"family": "qwen4", "model": "UD-IQ4_XS",
                             "vision": "yes"}).encode())
        self.assertEqual(200, status)
        _, _, body = self.request("GET", "/models")
        self.assertEqual("yes", json.loads(body)["active"]["vision"])

    def test_models_lists_before_any_select(self):
        self.start()
        status, _, body = self.request("GET", "/models")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["object"], "list")
        self.assertEqual(data["active"],
                         {"family": "", "model": "", "context": "", "kv": "", "vision": ""})
        self.assertEqual(data["known"], [])
        # Nothing is chosen yet, and the state SAYS so: a machine that installed without
        # a model is waiting, not broken. 'free' would claim something is being served and
        # 'busy' would blame a human who is not there - the two things a caller would then
        # go and debug.
        self.assertEqual(data["model_selected"], False)
        self.assertEqual(data["state"], "no model")

    def test_a_selection_clears_the_waiting_state(self):
        self.start()
        self.request("POST", "/models/select",
                     body=json.dumps({"family": "qwen4", "model": "UD-IQ4_XS"}))
        data = json.loads(self.request("GET", "/models")[2])
        self.assertEqual(data["model_selected"], True)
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
        # 'context' is the window in force; a switch that does not ask for one leaves it
        # to the ENGINE - cadger presets nothing - so the field is empty rather than a
        # number cadger invented. 'vision' is the opposite kind of field: a selection that
        # says nothing means NO images, because a 'yes' left over from another family
        # would meet a text-only model and cost a refused start.
        self.assertEqual(json.loads(body)["active"],
                         {"family": "f", "model": "m", "context": "", "kv": "", "vision": "no"})

    def test_a_kv_format_can_be_set_on_its_own(self):
        # The shape a caller already uses for the window: a setting alone keeps the model.
        # kv decides what the window COSTS in VRAM, so it belongs beside context rather
        # than only in the engine's own flags.
        self.start()
        self.request("POST", "/models/select",
                     body=b'{"family":"qwen4","model":"UD-IQ4_XS","context":262144}')
        status, _, body = self.request("POST", "/models/select", body=b'{"kv":"q8_0"}')
        self.assertEqual(200, status)
        self.assertEqual("q8_0", json.loads(body)["kv"])
        self.assertEqual("q8_0", self.ctx.models.read()["KV"])
        self.assertEqual("qwen4", self.ctx.models.read()["FAMILY"], "the model is kept")
        _, _, body = self.request("GET", "/models")
        self.assertEqual("q8_0", json.loads(body)["active"]["kv"])

    def test_q4_0_is_refused_and_the_reason_is_the_useful_half(self):
        # Upstream REFUSES q4_0 for these families and silently runs fp16, the most
        # expensive format there is. A 200 here would be a caller believing it saved VRAM
        # while the machine did the opposite.
        self.start()
        self.request("POST", "/models/select", body=b'{"family":"qwen4","model":"UD-IQ4_XS"}')
        status, _, body = self.request("POST", "/models/select", body=b'{"kv":"q4_0"}')
        self.assertEqual(400, status)
        self.assertIn("fp16", body.decode())
        self.assertIn("q8_0", body.decode(), "the refusal names the way that works")
        self.assertNotIn("KV", self.ctx.models.read(), "and nothing was written")

    def test_a_kv_that_is_not_a_format_name_is_refused(self):
        self.start()
        self.request("POST", "/models/select", body=b'{"family":"qwen4","model":"UD-IQ4_XS"}')
        status, _, _ = self.request("POST", "/models/select", body=b'{"kv":"q8_0; rm -rf /"}')
        self.assertEqual(400, status)
        self.assertNotIn("KV", self.ctx.models.read())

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
        # Read at the ENGINE's end, not ours. The old version asserted "Connection" was
        # absent from the controller's own RESPONSE, which the controller never sets and
        # the stand-in never sent - so emptying the DROP list would not have failed it.
        self.start()
        _, _, body = self.request("GET", "/v1/models")
        got = {k.lower() for k in json.loads(body)["headers"]}
        self.assertIn("host", got, "the engine did receive the request at all")
        for hop in ("connection", "transfer-encoding"):
            self.assertNotIn(hop, got, hop)

    def test_streaming_is_progressive(self):
        self.start()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", "/v1/stream",
                          headers={"Authorization": "Bearer " + self.token})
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

    def test_a_served_request_is_not_left_counted_as_in_flight(self):
        """The counter that holds the power-off must come back to zero.

        A leak here is silent and permanent: one straggler and the machine would never
        power itself off again - the opposite failure of the one it exists to prevent.
        Bounded wait rather than an instant check: the client can finish reading the last
        chunk a moment before the worker leaves its 'finally', and that is not a leak.
        """
        self.start()
        status, _, _ = self.request("GET", "/v1/stream")
        self.assertEqual(status, 200)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and self.ctx.idle.inflight():
            time.sleep(0.02)
        self.assertEqual(0, self.ctx.idle.inflight(), "the count came back to zero")

    def test_no_body_status_has_no_transfer_encoding(self):
        self.start()
        status, headers, body = self.request("GET", "/v1/nobody")
        self.assertEqual(status, 204)
        self.assertNotIn("Transfer-Encoding", headers)
        self.assertEqual(body, b"")

    def test_upstream_down_is_503(self):
        self.start()
        status, headers, _ = self.request("GET", "/v1/boom")
        self.assertEqual(status, 503)
        self.assertEqual(headers.get("X-LLM-State"), "free")


class PauseIsNotFailureTests(ServerTestCase):
    """A human at the PC stops the engine ON PURPOSE, and both cases answer 503.

    The lesson comes from a real install: the controller tried the (deliberately stopped)
    engine anyway, answered "LLM unavailable", logged a warning - and the client reported
    "the PC did not come up" about a machine that was up, with its owner sitting at it. A
    pause a client cannot distinguish from a failure is a pause that generates bug reports.
    """

    def test_a_busy_pc_reports_a_pause_and_its_reason(self):
        self.start()
        self.write_flag("stop")
        status, headers, body = self.request("POST", "/v1/chat/completions", body=b"{}")
        self.assertEqual(503, status)
        self.assertEqual("busy", headers.get("X-LLM-State"))
        payload = json.loads(body)
        self.assertIn("human", payload["detail"])
        self.assertIn("NOT an error", payload["detail"])
        self.assertFalse(payload["retryable"], "a pause must not invite a retry loop")
        self.assertNotIn("not answering", payload["detail"])
        self.assertNotIn("unavailable", payload["detail"])

    def test_an_engine_that_is_not_answering_is_not_dressed_up_as_a_pause(self):
        self.start()          # no flag: the state is FREE, and the upstream refuses
        status, headers, body = self.request("GET", "/v1/boom")
        self.assertEqual(503, status)
        self.assertEqual("free", headers.get("X-LLM-State"))
        payload = json.loads(body)
        self.assertTrue(payload["retryable"], "this one IS retryable, and says so")
        self.assertNotIn("human", payload["detail"])
        self.assertNotIn("PAUSE", payload["detail"])


class StateTests(ServerTestCase):
    def test_busy_when_stop_flag_present(self):
        self.start()
        self.write_flag("stop")
        _, headers, _ = self.request("GET", "/health")
        self.assertEqual(headers.get("X-LLM-State"), "busy")
        _, _, body = self.request("GET", "/models")
        self.assertEqual(json.loads(body)["state"], "busy")

    def test_a_hold_does_not_report_busy(self):
        # A hold is a caller asking for the engine: the LLM answers, so the state is free.
        # Reporting busy would make the API answer 503 to the caller who just asked.
        self.start()
        self.write_flag("try")
        _, headers, _ = self.request("GET", "/health")
        self.assertEqual(headers.get("X-LLM-State"), "free")

    def test_holding_the_engine_up_through_the_api(self):
        self.start()
        status, _, body = self.request("POST", "/engine/hold", body=json.dumps({"on": True}))
        self.assertEqual(200, status)
        payload = json.loads(body)
        self.assertTrue(payload["hold"])
        self.assertEqual("free", payload["state"])
        self.assertTrue(os.path.exists(os.path.join(self.ctrl, "try")),
                        "the flag the supervisor watches was raised")
        self.assertFalse(os.path.exists(os.path.join(self.ctrl, "stop")),
                         "and no stop flag: the supervisor parks on that one alone")
        _, _, body = self.request("POST", "/engine/hold", body=json.dumps({"on": True}))
        self.assertFalse(json.loads(body)["changed"], "asking twice says so honestly")

    def test_dropping_the_hold(self):
        self.start()
        self.request("POST", "/engine/hold", body=json.dumps({"on": True}))
        status, _, body = self.request("POST", "/engine/hold", body=json.dumps({"on": False}))
        self.assertEqual(200, status)
        self.assertFalse(json.loads(body)["hold"])
        self.assertFalse(os.path.exists(os.path.join(self.ctrl, "try")))

    def test_the_hold_needs_a_boolean(self):
        self.start()
        status, _, _ = self.request("POST", "/engine/hold", body=json.dumps({"on": "yes"}))
        self.assertEqual(400, status)

    def test_the_hold_is_reported_when_read(self):
        self.start()
        self.request("POST", "/engine/hold", body=json.dumps({"on": True}))
        status, _, body = self.request("GET", "/engine/hold")
        self.assertEqual(200, status)
        self.assertTrue(json.loads(body)["hold"])


class HotReloadTests(ServerTestCase):
    def test_idle_timeout_reloaded_from_settings(self):
        self.start(idle="60")
        self.write_settings("IDLE_TIMEOUT=1234\n")
        _, _, body = self.request("GET", "/config")
        self.assertEqual(json.loads(body)["idle_timeout"], 1234)

    def test_engine_reloaded_from_settings(self):
        self.start()
        self.write_settings("ENGINE=vllm\n")
        _, _, body = self.request("GET", "/models")
        self.assertEqual(json.loads(body)["engine"], "vllm")


class SelectFileModelTests(ServerTestCase):
    """A 'file' model is switched only when the file is really there: otherwise the
    engine would restart and fail, and the caller would be reading logs to find out."""

    def _select(self, family, model):
        return self.request("POST", "/models/select",
                            body=json.dumps({"family": family, "model": model}))

    def test_a_path_instead_of_a_name_is_refused(self):
        """A client on the LAN must not be able to point the controller outside the
        store: 'a/../../etc/passwd' was accepted as a name and only failed later, on
        the existence check - which answered whether an arbitrary file existed."""
        self.start()
        status, _, body = self._select("file", "a/../../etc/passwd")
        self.assertEqual(400, status)   # refused as a name: the charset rule catches it
        status, _, body = self._select("file", "sub/x.gguf")   # a slash, but no '..'
        self.assertEqual(400, status)
        self.assertIn(b"plain .gguf name", body)               # refused as a path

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


class SelectContextTests(ServerTestCase):
    """A selection may carry the context window, so a remote agent can set it too."""

    def _select(self, **payload):
        return self.request("POST", "/models/select", body=json.dumps(payload))

    def test_a_context_lands_in_models_conf(self):
        self.start()
        status, _, body = self._select(family="qwen4", model="UD-IQ4_XS", context=262144)
        self.assertEqual(200, status)
        self.assertEqual("262144", json.loads(body)["context"])
        with open(os.path.join(self.ctrl, "models.conf")) as fh:
            self.assertIn("CONTEXT=262144", fh.read())

    def test_a_k_suffix_is_accepted_and_stored_as_tokens(self):
        self.start()
        status, _, _ = self._select(family="qwen4", model="UD-IQ4_XS", context="128k")
        self.assertEqual(200, status)
        with open(os.path.join(self.ctrl, "models.conf")) as fh:
            self.assertIn("CONTEXT=131072", fh.read())

    def test_an_impossible_context_is_refused(self):
        self.start()
        for bad in (100, 1048577, "a lot"):
            status, _, body = self._select(family="qwen4", model="UD-IQ4_XS", context=bad)
            self.assertEqual(400, status, bad)
            self.assertIn(b"4096 to 1048576", body)

    def test_the_catalogue_reports_the_context_in_force(self):
        self.start()
        self._select(family="qwen4", model="UD-IQ4_XS", context=131072)
        _, _, body = self.request("GET", "/models")
        self.assertEqual("131072", json.loads(body)["active"]["context"])

    def test_no_context_leaves_the_model_switch_alone(self):
        self.start()
        status, _, body = self._select(family="qwen4", model="UD-IQ4_XS")
        self.assertEqual(200, status)
        self.assertEqual("", json.loads(body)["context"])   # nothing preset: the engine decides

    def test_a_setting_alone_keeps_the_model(self):
        """An agent asked for a bigger window must not have to name the model."""
        self.start()
        self._select(family="qwen4", model="UD-IQ4_XS")
        status, _, body = self._select(context=131072)
        self.assertEqual(200, status)
        answer = json.loads(body)
        self.assertEqual("131072", answer["context"])
        self.assertEqual("qwen4", answer["family"])    # the model is still the one
        self.assertEqual("UD-IQ4_XS", answer["model"])
        with open(os.path.join(self.ctrl, "models.conf")) as fh:
            conf = fh.read()
        self.assertIn("CONTEXT=131072", conf)
        self.assertIn("REF=qwen4/UD-IQ4_XS", conf)
        self.assertEqual(1, conf.count("REF="), "the reference was not duplicated")

    def test_a_setting_alone_with_no_model_yet_says_so(self):
        self.start()
        status, _, body = self._select(context=131072)
        self.assertEqual(400, status)
        self.assertIn(b"no model is selected yet", body)

    def test_a_request_with_neither_a_model_nor_a_setting_is_refused(self):
        self.start()
        status, _, body = self._select()
        self.assertEqual(400, status)
        self.assertIn(b"send a model", body)


class EngineRouteTests(ServerTestCase):
    """GET /engine and POST /engine/env: the engine's surface, and the one file a
    caller may write for it."""

    DESC = ("NAME=polystrata\nTITLE=PolyStrata\nPORT=8080\nSTORE=/data\n"
            "MODEL_ENV=FAMILY={family} MODEL={model}\n"
            "TUNING_ENV=CONTEXT={context} KV={kv} VISION={vision}\n")

    def useState(self):
        self.start()
        self.write_settings("IDLE_TIMEOUT=60\nENGINE=polystrata\n")
        os.makedirs(os.path.join(self.ctrl, "engines"), exist_ok=True)
        with open(os.path.join(self.ctrl, "engines", "polystrata.conf"), "w") as fh:
            fh.write(self.DESC)
        self.select(family="qwen4", model="UD-IQ4_XS", context=262144)

    def select(self, **payload):
        return self.request("POST", "/models/select", body=json.dumps(payload))

    def env_of(self, **payload):
        return self.request("POST", "/engine/env", body=json.dumps(payload))

    def engine_env_text(self):
        try:
            with open(os.path.join(self.ctrl, "engine.env")) as fh:
                return fh.read()
        except FileNotFoundError:
            return ""   # nothing was ever written, which is a result too

    def test_a_setting_the_engine_does_not_take_is_refused_with_the_way_that_works(self):
        # llama.cpp's case: its TUNING_ENV is empty ON PURPOSE, because it reads its window
        # as a NUMBER through the environment. A 200 here was a window nobody ever got.
        self.start()
        self.write_settings("IDLE_TIMEOUT=60\nENGINE=llamacpp\n")
        os.makedirs(os.path.join(self.ctrl, "engines"), exist_ok=True)
        with open(os.path.join(self.ctrl, "engines", "llamacpp.conf"), "w") as fh:
            fh.write("NAME=llamacpp\nSTORE=/data\nTUNING_ENV=\n")
        status, _, body = self.select(family="qwen4", model="UD-IQ4_XS", context=262144)
        self.assertEqual(400, status)
        self.assertIn(b"LLAMA_ARG_CTX_SIZE", body)

    def test_the_engines_settings_are_reached_under_the_engines_name(self):
        """GET /config is CADGER's; the engine's own list answers under /engine/settings.

        The two shared a name, and a document that sent a caller to GET /config for the
        engine's settings sent it to cadger's answer instead - from which it concluded the
        engine could not be configured at all, and said so with confidence.
        """
        self.start()
        _, _, body = self.request("GET", "/config")
        self.assertEqual(sorted(json.loads(body)),
                         ["auth", "engine", "idle_timeout", "proxy_port"])
        status, _, body = self.request("GET", "/engine/settings")
        self.assertEqual(200, status)
        self.assertEqual(json.loads(body)["path"], "/config")   # the ENGINE was asked
        status, _, body = self.request("POST", "/engine/settings",
                                       body=json.dumps({"set": {"truncate_middle": True}}))
        self.assertEqual(200, status)
        self.assertEqual(json.loads(body)["path"], "/config")   # and so was a write

    def test_the_host_is_reported(self):
        """Which machine runs the models: a caller that is about to tune it must know."""
        self.start()
        status, _, body = self.request("GET", "/host")
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertEqual(data["object"], "host")
        self.assertIn("cpus", data["cpu"])
        self.assertIn("total_mib", data["memory"])
        # An empty gpu block is an ANSWER (no card this machine can see, or no record):
        # a caller asking what it is tuning should not get a 500 for that.
        self.assertIn("gpu", data)
        self.assertEqual(sorted(data["gpu"]), ["driver", "name", "vram_mib"])

    def test_the_engine_surface_is_shown(self):
        self.useState()
        status, _, body = self.request("GET", "/engine")
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertEqual(data["engine"], "polystrata")
        self.assertEqual(data["descriptor"]["MODEL_ENV"], "FAMILY={family} MODEL={model}")
        self.assertEqual(data["tuning"]["context"], "262144")
        self.assertEqual(data["env"], {})
        # env_from_descriptor is the half of the engine's environment that comes from the
        # descriptor: the tuning travels here, so a caller can SEE it reach the engine
        # rather than having to trust that the supervisor renders TUNING_ENV.
        self.assertEqual(data["env_from_descriptor"]["CONTEXT"], "262144")
        self.assertEqual(data["env_from_descriptor"]["MODEL"], "UD-IQ4_XS")

    def test_a_caller_can_write_the_engine_env(self):
        self.useState()
        status, _, body = self.env_of(set={"STRATA_ROUTE_TAIL_SKIP": "7"})
        self.assertEqual(200, status)
        self.assertEqual(json.loads(body)["set"], ["STRATA_ROUTE_TAIL_SKIP"])
        self.assertIn("STRATA_ROUTE_TAIL_SKIP=7", self.engine_env_text())
        _, _, body = self.request("GET", "/engine")
        self.assertEqual(json.loads(body)["env"], {"STRATA_ROUTE_TAIL_SKIP": "7"})

    def test_it_can_remove_a_key_again(self):
        self.useState()
        self.env_of(set={"STRATA_DEFER_RANK": "4", "KEEP": "1"})
        status, _, _ = self.env_of(unset=["STRATA_DEFER_RANK"])
        self.assertEqual(200, status)
        text = self.engine_env_text()
        self.assertNotIn("STRATA_DEFER_RANK", text)
        self.assertIn("KEEP=1", text)

    def test_a_key_the_supervisor_would_drop_is_refused(self):
        self.useState()
        for bad in ("PATH", "LD_PRELOAD", "CADGER_CTRL", "not-a-name"):
            status, _, body = self.env_of(set={bad: "x"})
            self.assertEqual(400, status, bad)
            self.assertIn(b"cannot set", body)
        self.assertEqual("", self.engine_env_text())   # nothing was written

    def test_a_key_that_names_the_model_is_refused_with_the_way_to_set_it(self):
        self.useState()
        status, _, body = self.env_of(set={"MODEL": "something-else"})
        self.assertEqual(400, status)
        self.assertIn(b"/models/select", body)

    def test_one_bad_key_writes_nothing_at_all(self):
        self.useState()
        status, _, _ = self.env_of(set={"STRATA_DEFER_RANK": "4", "PATH": "x", "KEEP": "1"})
        self.assertEqual(400, status)
        self.assertEqual("", self.engine_env_text())

    def test_the_shapes_are_checked(self):
        self.useState()
        for payload in ({}, {"set": ["A"]}, {"unset": "A"}, {"set": {"A": {"nested": 1}}}):
            status, _, _ = self.env_of(**payload)
            self.assertEqual(400, status, payload)


class EngineFileLookupTests(ServerTestCase):
    """The engine's file is found by what it SAYS, not by a name cadger derived.

    EngineFlagRouteTests writes the engine's file under the name cadger computes, which is
    exactly why the route it tests never caught this: on a real machine the engine names
    that file after its own family and pack ('strata-qwen4-qwen4-35b-a3b-ud-iq4_xs.json')
    while the reference is a .gguf file name, and the two never meet. So this route
    answered 404 for every local model, and the log read alongside it as empty. These
    tests speak the engine's spelling instead, which is what a fixture has to do when the
    name belongs to someone else.
    """

    DESC = ("NAME=polystrata\nTITLE=PolyStrata\nPORT=8080\nSTORE=/data\n"
            "MODEL_ENV=FAMILY={family} MODEL={model}\n"
            "MODEL_ENV_LOCAL=MODEL_PATH={path}\n"
            "TUNING_ENV=CONTEXT={context} KV={kv} VISION={vision}\n"
            "ARGS_CONF=/data/polystrata-src/terminal/strata-{family}-{model}.json\n")

    MODEL = "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
    TAG = "qwen4-qwen4-35b-a3b-ud-iq4_xs"

    def useState(self):
        self.start()
        self.write_settings("IDLE_TIMEOUT=60\nENGINE=polystrata\n")
        os.makedirs(os.path.join(self.ctrl, "engines"), exist_ok=True)
        with open(os.path.join(self.ctrl, "engines", "polystrata.conf"), "w") as fh:
            fh.write(self.DESC)
        # A 'file' model must be IN the store for the switch to be accepted at all.
        gguf = os.path.join(self.ctrl, "data", "gguf")
        os.makedirs(gguf, exist_ok=True)
        open(os.path.join(gguf, self.MODEL), "w").close()
        self.request("POST", "/models/select",
                     body=json.dumps({"family": "file", "model": self.MODEL,
                                      "context": 262144}))
        folder = os.path.join(self.ctrl, "data", "polystrata-src", "terminal")
        os.makedirs(folder, exist_ok=True)
        mine = os.path.join(folder, "strata-%s.json" % self.TAG)
        with open(mine, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(
                {"exe": "/data/polystrata-src/terminal/engine-poly/strata-poly",
                 "args": ["--model", "/data/gguf/" + self.MODEL, "--max-context", "262144",
                          "--no-draft", "--kv", "q8_0"],
                 "log": "/data/polystrata-src/terminal/strata-%s.log" % self.TAG,
                 "api_key": "sk-live"}, indent=1))
        with open(os.path.join(folder, "strata-%s.log" % self.TAG), "w",
                  encoding="utf-8") as fh:
            fh.write("starting\nmodel loaded\nready on 8080\n")
        # ANOTHER model's file, NEWER, in the same folder: the newest file is not this
        # model's file, and picking it would report another model's options as this one's.
        other = os.path.join(folder, "strata-qwen36-qwen3.6-35b-a3b.json")
        with open(other, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"args": ["--model", "/data/gguf/Qwen3.6-35B-A3B.gguf"]}))
        os.utime(other, (time.time() + 600, time.time() + 600))
        return mine

    def test_the_file_is_found_by_the_model_it_names(self):
        path = self.useState()
        status, _, body = self.request("GET", "/engine")
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertEqual(path, data["flags_path"],
                         "the engine's own file, not the name cadger derives from the pair")
        self.assertIn("--no-draft", data["engine_args"],
                      "and its options come back from THAT file")

    def test_the_log_alongside_it_is_readable_again(self):
        self.useState()
        _, _, body = self.request("GET", "/engine")
        self.assertIn("ready on 8080", json.loads(body)["log_tail"])
        self.assertFalse(json.loads(body)["log_tail_truncated"])

    def test_the_engine_key_never_leaves_with_the_log(self):
        self.useState()
        _, _, body = self.request("GET", "/engine")
        self.assertNotIn(b"sk-live", body)

    def test_options_can_be_written_to_the_file_it_found(self):
        path = self.useState()
        status, _, body = self.request("POST", "/engine/flags",
                                       body=json.dumps({"set": ["--threads", "8"]}))
        self.assertEqual(200, status, body)
        self.assertIn("--threads", engine.flags_of(engine.read_run_config(path)))

    def test_a_model_the_engine_never_set_up_still_says_so(self):
        self.useState()
        # Selectable, so this is about the engine's missing file and nothing else - the
        # file the engine writes, not the file cadger serves.
        unknown = "Nobody-00001-of-00001.gguf"
        open(os.path.join(self.ctrl, "data", "gguf", unknown), "w").close()
        status, _, _ = self.request("POST", "/models/select",
                                    body=json.dumps({"family": "file", "model": unknown}))
        self.assertEqual(200, status)
        status, _, body = self.request("POST", "/engine/flags",
                                       body=json.dumps({"set": ["--threads", "8"]}))
        self.assertEqual(404, status)
        self.assertIn("no file for this model yet", body.decode())


class EngineFlagRouteTests(ServerTestCase):
    """POST /engine/flags: the engine's own options, the guards, and the way back."""

    DESC = ("NAME=polystrata\nTITLE=PolyStrata\nPORT=8080\nSTORE=/data\n"
            "MODEL_ENV=FAMILY={family} MODEL={model}\n"
            "TUNING_ENV=CONTEXT={context} KV={kv} VISION={vision}\n"
            "ARGS_CONF=/data/polystrata-src/terminal/strata-{family}-{model}.json\n")

    def useState(self):
        self.start()
        self.write_settings("IDLE_TIMEOUT=60\nENGINE=polystrata\n")
        os.makedirs(os.path.join(self.ctrl, "engines"), exist_ok=True)
        with open(os.path.join(self.ctrl, "engines", "polystrata.conf"), "w") as fh:
            fh.write(self.DESC)
        self.request("POST", "/models/select",
                     body=json.dumps({"family": "qwen4", "model": "UD-IQ4_XS",
                                      "context": 262144}))
        return self.run_config_path()

    def run_config_path(self):
        path = os.path.join(self.ctrl, "data", "polystrata-src", "terminal",
                            "strata-qwen4-ud-iq4_xs.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"exe": "/data/x/strata-poly",
                                 "args": ["--model", "/data/gguf/m.gguf",
                                          "--max-context", "32768", "--kv", "q8_0"],
                                 "args_written": ["--model", "/data/gguf/m.gguf"],
                                 "log": "/data/polystrata-src/terminal/m.log",
                                 "api_key": "sk-live"}, indent=1))
        return path

    def flags_of(self, path):
        return engine.flags_of(engine.read_run_config(path))

    def flags(self, **payload):
        return self.request("POST", "/engine/flags", body=json.dumps(payload))

    def test_clearing_an_option_the_engine_writes_says_it_did_nothing(self):
        # The NAS agent's report: POST /engine/flags {"clear":["--no-draft"]} answered 200
        # and changed nothing, because --no-draft is in the engine's BASE args and not in
        # the person's own options, so the clear had no target at all. A 200 that quietly
        # did nothing is the shape of bug this API refuses; the answer says so, and says
        # whose option it is.
        self.useState()
        status, _, body = self.flags(clear=["--no-draft"])
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertEqual(["--no-draft"], data["not_cleared"])
        self.assertIn("the engine's own setup writes", data["note"])

    def test_clearing_one_of_your_own_options_is_quiet_about_it(self):
        self.useState()
        status, _, body = self.flags(set=["--threads", "8"])
        self.assertEqual(200, status, body)
        status, _, body = self.flags(clear=["--threads"])
        self.assertEqual(200, status, body)
        data = json.loads(body)
        self.assertEqual([], data["not_cleared"], "there was a target, so nothing is reported")
        self.assertNotIn("--threads", data["flags"])

    def test_the_engine_surface_carries_its_options_and_its_log(self):
        path = self.useState()
        status, _, body = self.request("GET", "/engine")
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertEqual(data["flags"], [])
        self.assertEqual(data["flags_path"], path)
        self.assertEqual(data["tuning_forwarded"],
                         {"context": True, "kv": True, "vision": True})

    def test_the_engines_own_launch_arguments_are_reported(self):
        # The measurement that does not need the engine up: what it was LAST STARTED WITH.
        # A prompt length in log_tail says nothing (it is a ceiling nobody hit); the args
        # the launcher wrote say what really ran.
        path = self.useState()
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"args": ["--max-context", "32768", "--kv", "q8_0"],
                       "args_written": ["--max-context", "262144", "--kv", "q8_0"],
                       "user_args": ["--vram-reserve-mib", "700"]}, fh)
        status, _, body = self.request("GET", "/engine")
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertEqual(data["engine_args"], ["--max-context", "262144", "--kv", "q8_0"],
                         "args_written wins: it is what the engine was handed")
        self.assertEqual(data["flags"], ["--vram-reserve-mib", "700"],
                         "and the person's own options stay a separate list")

    def test_a_body_that_is_not_an_object_is_refused(self):
        # Every JSON route asks for a dict and then calls .get on it. This refusal is what
        # stands between a list body and a 500 from three routes - and nothing exercised it,
        # so removing it would have broken them silently (the whole suite stayed green).
        self.start()
        for bad in (b"[]", b"5", b"null", b'"a string"'):
            for route in ("/config", "/engine/env", "/engine/flags", "/models/select"):
                status, _, _ = self.request("POST", route, body=bad)
                self.assertEqual(400, status, "%s with %r" % (route, bad))

    def test_writing_flags_asks_for_a_restart(self):
        # What a caller expects after writing a launch option: for it to apply. The request
        # travels through a marker the supervisor watches, because the file the flags live
        # in is rewritten by the ENGINE at every setup - watching that one restarts for ever.
        self.useState()
        marker = os.path.join(self.ctrl, "restart")
        self.assertFalse(os.path.exists(marker), "nothing asked for a restart yet")
        self.flags(set=["--vram-reserve-mib", "700"])
        self.assertTrue(os.path.exists(marker), "the write raised the marker")
        first = open(marker, encoding="utf-8").read()
        self.flags(set=["--vram-reserve-mib", "701"])
        self.assertNotEqual(first, open(marker, encoding="utf-8").read(),
                            "and its content changes on every request")

    def test_the_route_also_reports_what_the_engine_says_it_takes(self):
        # The catalogue comes from the engine's own --help, captured by the supervisor at
        # start, so a caller can validate a name before writing it - the one thing a blind
        # passthrough cannot offer. While parked, this is the only way to know.
        self.useState()
        help_path = os.path.join(self.ctrl, "data", ".cadger", "polystrata.flags.txt")
        os.makedirs(os.path.dirname(help_path), exist_ok=True)
        with open(help_path, "w", encoding="utf-8") as fh:
            fh.write("usage: strata-poly [--model M] [--kv q8_0]\n"
                     "  --max-context N     the window\n"
                     "  --vram-reserve-mib N\n")
        status, _, body = self.request("GET", "/engine/flags")
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertEqual(data["accepted"],
                         ["--kv", "--max-context", "--model", "--vram-reserve-mib"])
        self.assertEqual(data["accepted_from"], help_path)
        self.assertTrue(data["accepted_at"], "and the moment it was captured")

    def test_accepted_is_null_until_the_engine_has_been_asked(self):
        # Told apart from "asked, and it named nothing": a caller that cannot validate has to
        # know that it cannot, rather than validating against an empty list that means none.
        self.useState()
        status, _, body = self.request("GET", "/engine/flags")
        self.assertEqual(200, status)
        self.assertIsNone(json.loads(body)["accepted"])

    def test_the_flags_can_be_read_back_from_the_route_that_writes_them(self):
        # POST writes them; GET reads them. It used to fall through to the engine and answer
        # 503 while POST answered 200, so reading and writing looked like different routes.
        path = self.useState()
        self.flags(set=["--vram-reserve-mib", "700"])
        status, _, body = self.request("GET", "/engine/flags")
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertEqual(data["flags"], ["--vram-reserve-mib", "700"])
        self.assertEqual(data["flags_path"], path)

    def test_a_caller_can_set_one_of_the_engines_options(self):
        path = self.useState()
        status, _, body = self.flags(set=["--vram-reserve-mib", "700"])
        self.assertEqual(200, status)
        self.assertEqual(json.loads(body)["flags"], ["--vram-reserve-mib", "700"])
        self.assertEqual(self.flags_of(path), ["--vram-reserve-mib", "700"])
        # The engine's own generated options are NOT touched: it applies the person's
        # over them at every start, which is why it is safe to write only this list.
        cfg = engine.read_run_config(path)
        self.assertEqual(cfg["args"], ["--model", "/data/gguf/m.gguf",
                                       "--max-context", "32768", "--kv", "q8_0"])

    def test_setting_the_same_option_again_replaces_it(self):
        path = self.useState()
        self.flags(set=["--max-context", "131072"])
        self.flags(set=["--max-context", "262144", "--spec", "4"])
        self.assertEqual(self.flags_of(path), ["--max-context", "262144", "--spec", "4"])

    def test_clearing_takes_one_back_out(self):
        path = self.useState()
        self.flags(set=["--vram-reserve-mib", "700", "--spec", "4"])
        status, _, body = self.flags(clear=["--vram-reserve-mib"])
        self.assertEqual(200, status)
        self.assertEqual(json.loads(body)["flags"], ["--spec", "4"])
        self.assertEqual(self.flags_of(path), ["--spec", "4"])

    def test_the_option_the_launcher_writes_is_refused_and_nothing_is_written(self):
        path = self.useState()
        for flag in ("--model", "--api-key", "--host", "--help"):
            status, _, body = self.flags(set=[flag, "x"])
            self.assertEqual(400, status, flag)
            self.assertIn(b"cannot set", body)
        self.assertEqual(self.flags_of(path), [])

    def test_one_bad_option_writes_nothing_at_all(self):
        path = self.useState()
        status, _, _ = self.flags(set=["--spec", "4", "--model", "x", "--vram-reserve-mib", "700"])
        self.assertEqual(400, status)
        self.assertEqual(self.flags_of(path), [])

    def test_the_shapes_are_checked(self):
        self.useState()
        for payload in ({}, {"set": "x"}, {"clear": "x"}, {"set": {"a": 1}}, {"set": []}):
            status, _, _ = self.flags(**payload)
            self.assertEqual(400, status, payload)

    def test_an_engine_that_keeps_its_options_as_environment_is_told_so(self):
        self.useState()
        with open(os.path.join(self.ctrl, "engines", "polystrata.conf"), "w") as fh:
            fh.write(self.DESC.replace(
                "ARGS_CONF=/data/polystrata-src/terminal/strata-{family}-{model}.json\n", ""))
        status, _, body = self.flags(set=["--spec", "4"])
        self.assertEqual(400, status)
        self.assertIn(b"/engine/env", body)

    def test_a_model_the_engine_has_not_set_up_yet_has_no_file(self):
        self.useState()
        os.remove(os.path.join(self.ctrl, "data", "polystrata-src", "terminal",
                               "strata-qwen4-ud-iq4_xs.json"))
        status, _, body = self.flags(set=["--spec", "4"])
        self.assertEqual(404, status)
        self.assertIn(b"no file", body)

    def test_a_write_that_does_not_read_back_is_taken_back(self):
        path = self.useState()
        real = engine.write_run_config

        def sabotage(where, cfg):
            real(where, cfg)
            with open(where, "w", encoding="utf-8") as fh:
                fh.write("this is not the JSON the next start needs")

        with mock.patch.object(engine, "write_run_config", sabotage):
            status, _, body = self.flags(set=["--spec", "4"])
        self.assertEqual(500, status)
        self.assertIn(b"in place again", body)
        # The earlier file is back, so the engine still starts.
        self.assertEqual(self.flags_of(path), [])
        self.assertEqual(engine.read_run_config(path)["args"],
                         ["--model", "/data/gguf/m.gguf", "--max-context", "32768", "--kv", "q8_0"])

    def test_the_log_tail_comes_back_with_the_key_taken_out(self):
        self.useState()
        log = os.path.join(self.ctrl, "data", "polystrata-src", "terminal", "m.log")
        with open(log, "w", encoding="utf-8") as fh:
            fh.write("strata-poly: ERROR unknown option --nonsense\nkey sk-live\n")
        _, _, body = self.request("GET", "/engine")
        data = json.loads(body)
        self.assertIn("unknown option", data["log_tail"])
        self.assertNotIn("sk-live", data["log_tail"])
        self.assertFalse(data["log_tail_truncated"], "a two-line log is the whole log")

    def test_a_long_log_tail_says_that_it_was_cut(self):
        # A tail that does not announce its own cut hides the error it was fetched for:
        # the cap is deliberate, so it is SAID, not silently raised.
        self.useState()
        log = os.path.join(self.ctrl, "data", "polystrata-src", "terminal", "m.log")
        with open(log, "w", encoding="utf-8") as fh:
            fh.write("\n".join("line %d" % n for n in range(200)) + "\n")
        _, _, body = self.request("GET", "/engine")
        data = json.loads(body)
        self.assertEqual(40, len(data["log_tail"].splitlines()))
        self.assertTrue(data["log_tail_truncated"])


class EngineRestartRouteTests(ServerTestCase):
    """POST /engine/restart: the deterministic trigger the supervisor already watches.

    The controller is not the engine's parent, so this starts nothing itself - it raises
    the marker `<ctrl>/restart` the supervisor fingerprints in conf_snapshot(), the SAME
    one POST /engine/flags raises. The engine (re)starts through its supervisor, or does
    not, and the answer says which.
    """

    DESC = ("NAME=polystrata\nTITLE=PolyStrata\nPORT=8080\nSTORE=/data\n"
            "MODEL_ENV=FAMILY={family} MODEL={model}\n"
            "TUNING_ENV=CONTEXT={context} KV={kv} VISION={vision}\n")

    def useState(self):
        self.start()
        self.write_settings("IDLE_TIMEOUT=60\nENGINE=polystrata\n")
        os.makedirs(os.path.join(self.ctrl, "engines"), exist_ok=True)
        with open(os.path.join(self.ctrl, "engines", "polystrata.conf"), "w") as fh:
            fh.write(self.DESC)
        self.request("POST", "/models/select",
                     body=json.dumps({"family": "qwen4", "model": "UD-IQ4_XS"}))

    def restart(self):
        return self.request("POST", "/engine/restart")

    def write_help(self):
        """Stand in for the supervisor's capture at start: the engine's own --help, kept."""
        help_path = os.path.join(self.ctrl, "data", ".cadger", "polystrata.flags.txt")
        os.makedirs(os.path.dirname(help_path), exist_ok=True)
        with open(help_path, "w", encoding="utf-8") as fh:
            fh.write("usage: strata-poly [--model M] [--kv q8_0]\n"
                     "  --max-context N     the window\n"
                     "  --vram-reserve-mib N\n")
        return help_path

    def test_the_restart_raises_the_marker_the_supervisor_watches(self):
        self.useState()
        marker = os.path.join(self.ctrl, "restart")
        self.assertFalse(os.path.exists(marker), "nothing asked for a restart yet")
        status, _, body = self.restart()
        self.assertEqual(200, status)
        self.assertTrue(json.loads(body)["ok"])
        self.assertTrue(os.path.exists(marker), "the marker the supervisor fingerprints")
        first = open(marker, encoding="utf-8").read()
        self.restart()
        self.assertNotEqual(first, open(marker, encoding="utf-8").read(),
                            "and its content changes on every request, so the loop re-arms")

    def test_the_answer_carries_the_accepted_catalogue(self):
        # accepted / accepted_from / accepted_at: the same trio GET /engine/flags answers
        # with, so a client reads, in the restart's own answer, whether the engine has been
        # asked its options yet - the supervisor captures it while it starts the engine,
        # which is exactly what a restart makes happen.
        self.useState()
        help_path = self.write_help()
        status, _, body = self.restart()
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertEqual(data["accepted"],
                         ["--kv", "--max-context", "--model", "--vram-reserve-mib"])
        self.assertEqual(data["accepted_from"], help_path)
        self.assertTrue(data["accepted_at"], "and the moment it was captured")

    def test_accepted_is_null_until_the_engine_has_been_asked(self):
        # Before any capture, accepted is null and accepted_at is empty - not [] and not a
        # made-up time: a caller that cannot validate must be able to tell that it cannot.
        # These fields are wired to the engine's start, so a restart is what populates them,
        # and GET /engine/flags - the surface they are shared with - agrees.
        self.useState()
        status, _, body = self.restart()
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertIsNone(data["accepted"])
        self.assertEqual("", data["accepted_at"])
        _, _, body = self.request("GET", "/engine/flags")
        self.assertIsNone(json.loads(body)["accepted"])
        # ...and the same catalogue appears on both once the engine has been asked.
        self.write_help()
        self.restart()
        _, _, body = self.request("GET", "/engine/flags")
        self.assertIsNotNone(json.loads(body)["accepted"])

    def test_a_restart_while_parked_is_a_no_op_that_reports_the_park(self):
        # A human holds the GPU (the stop flag). The supervisor never starts while a hold
        # is set, so the restart is a no-op - and it must NOT clear the hold: a restart that
        # fought the park would hand the GPU back to the LLM while its owner is using it.
        self.useState()
        self.write_flag("stop")
        status, headers, body = self.restart()
        self.assertEqual(200, status)
        self.assertEqual("busy", headers.get("X-LLM-State"))
        data = json.loads(body)
        self.assertEqual(data["state"], "busy")
        self.assertIn("parked", data["note"].lower())
        self.assertTrue(os.path.exists(os.path.join(self.ctrl, "stop")),
                        "the hold is still there: the restart did not fight the park")

    def test_a_restart_with_no_model_selected_says_nothing_will_start(self):
        # The supervisor starts only when there is something to serve: a restart with no
        # model is another way the engine stays down, and the answer says so rather than
        # promising a start that cannot happen.
        self.start()
        self.write_settings("IDLE_TIMEOUT=60\nENGINE=polystrata\n")
        status, headers, body = self.restart()
        self.assertEqual(200, status)
        self.assertEqual("free", headers.get("X-LLM-State"))
        self.assertIn("nothing is selected", json.loads(body)["note"])

    def test_a_free_restart_says_the_engine_is_asked_to_come_up(self):
        self.useState()
        status, headers, body = self.restart()
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertEqual(data["state"], "free")
        self.assertIn("restart now", data["note"])

    def test_the_route_takes_no_body(self):
        # A bare control, like the JSON routes' empty object but with nothing to send: a
        # POST with no body at all is a valid request.
        self.start()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.putrequest("POST", "/engine/restart")
            conn.putheader("Authorization", "Bearer " + self.token)
            conn.endheaders()
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(200, resp.status)
        finally:
            conn.close()


class VersionTests(ServerTestCase):
    """GET /version: the running build, readable with the engine parked.

    The route names the deployment when the engine cannot be asked anything, which is
    exactly the moment a caller otherwise could not tell which build it reached.
    """

    def test_the_version_is_one_key(self):
        self.start()
        status, _, body = self.request("GET", "/version")
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertEqual(list(data), ["version"])
        self.assertIsInstance(data["version"], str)

    def test_it_answers_while_the_engine_is_parked(self):
        # The route must not depend on the engine or the relay: with a human holding the
        # GPU (a stop flag) it still answers, and X-LLM-State says the machine is busy.
        self.start()
        self.write_flag("stop")
        status, headers, body = self.request("GET", "/version")
        self.assertEqual(200, status)
        self.assertEqual("busy", headers.get("X-LLM-State"))
        self.assertEqual(list(json.loads(body)), ["version"])

    def test_the_stamped_value_is_what_is_reported(self):
        # The value is the VERSION file the installer stages; the field carries what it
        # read, nothing invented.
        self.start()
        with mock.patch("ctrl.api.VERSION", "9.9.9"):
            _, _, body = self.request("GET", "/version")
        self.assertEqual(json.loads(body), {"version": "9.9.9"})

    def test_an_unstamped_build_says_unknown_not_a_made_up_version(self):
        # A source tree no installer built must NOT invent a number and must not answer an
        # empty string: the stamp cannot be read, and the answer says so.
        with mock.patch("builtins.open", side_effect=OSError):
            self.assertEqual("unknown", api._running_version())


class RoutingTests(ServerTestCase):
    """Routing happens BEFORE parking decides.

    A 404 means the route is ABSENT whether the engine is parked or up, and a 405 means it
    exists with another verb. This is the ordering a competent external agent found missing:
    while parked, every unknown path answered the same 503 PAUSE as a real relayed route, so
    it concluded - correctly, but for a reason that also covered routes that DO exist - that
    no restart route existed. A 503 must now mean exactly one thing: the route exists and
    needs the engine.
    """

    def test_an_unknown_route_is_404_while_free(self):
        self.start()
        status, headers, body = self.request("GET", "/nexistepas")
        self.assertEqual(404, status)
        self.assertEqual("free", headers.get("X-LLM-State"))
        self.assertNotIn(b"PAUSE", body)

    def test_an_unknown_route_is_still_404_while_parked(self):
        self.start()
        self.write_flag("stop")
        status, headers, body = self.request("GET", "/nexistepas")
        self.assertEqual(404, status, "a parked engine must not turn an absence into a pause")
        self.assertEqual("busy", headers.get("X-LLM-State"))
        self.assertNotIn(b"PAUSE", body)

    def test_the_restart_route_exists_in_both_states(self):
        # POST /engine/restart is in _ROUTES, so routing decides before parking does: a
        # state-changing route that EXISTS must never be indistinguishable from an absent
        # one, whether a human holds the GPU or not (the 4392a2e fix). It was absent once,
        # on purpose; the owner has since decided the agent needs a deterministic trigger.
        self.start()
        marker = os.path.join(self.ctrl, "restart")
        for parked in (False, True):
            if parked:
                self.write_flag("stop")
            status, _, _ = self.request("POST", "/engine/restart")
            self.assertEqual(200, status, "parked=%s" % parked)
            self.assertTrue(os.path.exists(marker), "parked=%s" % parked)
            os.remove(marker)   # measure each state on its own

    def test_a_known_path_with_the_wrong_verb_is_405(self):
        self.start()
        status, headers, body = self.request("GET", "/models/select")
        self.assertEqual(405, status)
        self.assertEqual("POST", headers.get("Allow"))
        self.assertIn(b"select", body)

    def test_the_restart_route_with_the_wrong_verb_is_405(self):
        # GET is not a restart. The route exists, so the answer must tell a caller that it
        # is the VERB that is wrong - not hide the route behind a 404 the engine would
        # otherwise share.
        self.start()
        status, headers, body = self.request("GET", "/engine/restart")
        self.assertEqual(405, status)
        self.assertEqual("POST", headers.get("Allow"))
        self.assertIn(b"restart", body)

    def test_a_relayed_route_still_pauses_while_parked(self):
        # The other half of the same rule: a path that DOES need the engine answers the
        # pause. 503 is now the one signal that the route is real and the engine is gone.
        self.start()
        self.write_flag("stop")
        status, _, body = self.request("GET", "/v1/models")
        self.assertEqual(503, status)
        self.assertIn(b"PAUSE", body)


class KvRemovalTests(ServerTestCase):
    """Removing the cache format - and the empty value that is NOT how to ask for it.

    An engine with a faster cache mode of its own (BasinKV) will not use it while a format
    is named, and there was no way to un-name one: the page offers a list of formats and no
    "none", and models/select refused an empty string. So a caller with the right idea -
    "leave it out" - was left writing `KV=` into engine.env, which is a VALUE the engine
    reads as a flag with nothing after it, and the machine refused to start at all.
    """

    def test_kv_null_removes_the_format(self):
        self.start()
        self.request("POST", "/models/select",
                     body=b'{"family":"qwen4","model":"UD-IQ4_XS","kv":"q8_0"}')
        self.assertEqual("q8_0", self.ctx.models.read()["KV"])
        status, _, body = self.request("POST", "/models/select", body=b'{"kv":null}')
        self.assertEqual(200, status)
        self.assertEqual("", json.loads(body)["kv"])
        self.assertNotIn("KV", self.ctx.models.read(), "the line is gone from models.conf")

    def test_kv_null_asks_for_no_format_rather_than_nothing(self):
        # A body of {"kv": null} alone is a tuning request, not an empty one: it keeps the
        # model and takes the format away.
        self.start()
        self.request("POST", "/models/select", body=b'{"family":"qwen4","model":"UD-IQ4_XS"}')
        status, _, _ = self.request("POST", "/models/select", body=b'{"kv":null}')
        self.assertEqual(200, status)
        self.assertEqual("qwen4", self.ctx.models.read()["FAMILY"], "the model is kept")

    def test_an_empty_kv_string_is_refused_and_names_the_way_out(self):
        self.start()
        self.request("POST", "/models/select", body=b'{"family":"qwen4","model":"UD-IQ4_XS"}')
        status, _, body = self.request("POST", "/models/select", body=b'{"kv":""}')
        self.assertEqual(400, status)
        self.assertIn("null", body.decode(), "the refusal names the lever that works")
        self.assertNotIn("KV", self.ctx.models.read(), "and nothing was written")

    def test_an_empty_engine_env_value_is_refused(self):
        # The lockout this closes, at the other door: `KV=` in engine.env.
        self.start()
        status, _, body = self.request("POST", "/engine/env",
                                       headers={"Content-Type": "application/json"},
                                       body=b'{"set":{"KV":""}}')
        self.assertEqual(400, status)
        self.assertIn("unset", body.decode(), "the reason names the lever that works")
        path = os.path.join(self.ctrl, "engine.env")
        self.assertFalse(os.path.exists(path) and "KV=" in open(path).read(),
                         "nothing was written")

    def test_unsetting_a_key_still_works(self):
        # The other half: removing a key is how a caller goes back to the default, and the
        # empty-value rule must not close that door.
        self.start()
        self.request("POST", "/engine/env", headers={"Content-Type": "application/json"},
                     body=b'{"set":{"MTP":"on"}}')
        status, _, body = self.request("POST", "/engine/env",
                                       headers={"Content-Type": "application/json"},
                                       body=b'{"unset":["MTP"]}')
        self.assertEqual(200, status)
        self.assertNotIn("MTP", json.loads(body)["env"], "the key is gone")


class EnginesTests(ServerTestCase):
    """GET /engines is pure; POST /engines/update is a REQUEST, never an action."""

    def _write_engine(self, name, body):
        d = os.path.join(self.ctrl, "engines")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name + ".conf"), "w", encoding="utf-8") as fh:
            fh.write(body)

    def test_engines_lists_descriptors_and_names_the_active_one(self):
        self.start(idle=None)
        self.write_settings("ENGINE=llamacpp\nIDLE_TIMEOUT=60\n")
        self._write_engine("llamacpp",
                           "NAME=llamacpp\nTITLE=llama.cpp\n"
                           "IMAGE=ghcr.io/ggml-org/llama.cpp:server-cuda13@sha256:aa\n")
        self._write_engine("polystrata",
                           "NAME=polystrata\nTITLE=PolyStrata\nIMAGE=\n"
                           "BUILD_URL=https://github.com/simplexai-labs/PolyStrata\n"
                           "BUILD_REF=latest\n")
        with open(os.path.join(self.ctrl, "engines", "polystrata.built"), "w",
                  encoding="utf-8") as fh:
            fh.write("ref=v0.2.20-poly.10\ncommit=deadbeef\n")
        status, _, body = self.request("GET", "/engines")
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertEqual("llamacpp", data["active"])
        by = {e["name"]: e for e in data["engines"]}
        self.assertEqual(sorted(by), ["llamacpp", "polystrata"])
        self.assertTrue(by["llamacpp"]["current"])
        self.assertFalse(by["polystrata"]["current"])
        self.assertEqual("v0.2.20-poly.10", by["polystrata"]["installed_ref"])
        self.assertEqual("", by["llamacpp"]["installed_ref"])

    def test_an_update_is_queued_as_a_file_not_run(self):
        self.start()
        status, _, body = self.request("POST", "/engines/update")
        self.assertEqual(202, status)
        self.assertTrue(json.loads(body)["requested"])
        req = os.path.join(self.ctrl, "provision", "request")
        self.assertTrue(os.path.exists(req), "the request is a file the path unit watches")
        self.assertIn("engines-update", open(req, encoding="utf-8").read())

    def test_a_second_update_while_one_is_in_flight_is_409(self):
        # One at a time: a second write to the same path is one trigger and two intentions.
        self.start()
        self.assertEqual(202, self.request("POST", "/engines/update")[0])
        status, _, _ = self.request("POST", "/engines/update")
        self.assertEqual(409, status)

    def test_provision_reports_the_queue_and_the_last_result(self):
        self.start()
        status, _, body = self.request("GET", "/provision")
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertIsNone(data["pending"])
        self.assertIsNone(data["last"])
        self.request("POST", "/engines/update")
        os.makedirs(os.path.join(self.ctrl, "provision"), exist_ok=True)
        with open(os.path.join(self.ctrl, "provision", "result"), "w",
                  encoding="utf-8") as fh:
            json.dump({"ok": True, "action": "engines-update", "note": "done"}, fh)
        status, _, body = self.request("GET", "/provision")
        data = json.loads(body)
        self.assertEqual("engines-update", data["pending"])
        self.assertTrue(data["last"]["ok"])

    def test_installing_an_engine_writes_the_choice_and_queues_the_deploy(self):
        self.start(idle=None)
        self.write_settings("IDLE_TIMEOUT=60\n")
        self._write_engine("llamacpp", "NAME=llamacpp\nIMAGE=ghcr.io/x/y@sha256:aa\n")
        status, _, body = self.request("POST", "/engines/install",
                                       headers={"Content-Type": "application/json"},
                                       body=b'{"name":"llamacpp"}')
        self.assertEqual(202, status)
        self.assertEqual("llamacpp", json.loads(body)["engine"])
        # The CHOICE goes where the supervisor reads it...
        self.assertEqual("llamacpp", self.ctx.engine())
        # ...and the DEPLOY is a request, with the engine named on its own line.
        lines = open(os.path.join(self.ctrl, "provision", "request"),
                     encoding="utf-8").read().splitlines()
        self.assertEqual("engine-install", lines[0])
        self.assertEqual("llamacpp", lines[1])

    def test_installing_an_engine_that_is_not_installed_is_400(self):
        self.start()
        status, _, _ = self.request("POST", "/engines/install",
                                    headers={"Content-Type": "application/json"},
                                    body=b'{"name":"nope"}')
        self.assertEqual(400, status)

    def test_install_refuses_while_a_request_is_in_flight(self):
        self.start(idle=None)
        self.write_settings("IDLE_TIMEOUT=60\n")
        self._write_engine("llamacpp", "NAME=llamacpp\nIMAGE=ghcr.io/x/y@sha256:aa\n")
        hdr = {"Content-Type": "application/json"}
        self.assertEqual(202, self.request("POST", "/engines/install", headers=hdr,
                                           body=b'{"name":"llamacpp"}')[0])
        status, _, _ = self.request("POST", "/engines/install", headers=hdr,
                                    body=b'{"name":"llamacpp"}')
        self.assertEqual(409, status)


class DoctorTests(ServerTestCase):
    """The diagnostic is a REQUEST too: the checks need the host, not the controller."""

    def test_nobody_has_run_it_yet(self):
        self.start()
        status, _, body = self.request("GET", "/doctor")
        self.assertEqual(200, status)
        data = json.loads(body)
        self.assertIsNone(data["last"])
        self.assertEqual("", data["report"])

    def test_a_read_only_run_is_queued(self):
        self.start()
        status, _, body = self.request("POST", "/doctor")
        self.assertEqual(202, status)
        self.assertTrue(json.loads(body)["requested"])
        req = os.path.join(self.ctrl, "provision", "request")
        self.assertEqual("doctor", open(req, encoding="utf-8").read().splitlines()[0])

    def test_a_fix_is_queued_as_its_own_action(self):
        self.start()
        status, _, _ = self.request("POST", "/doctor/fix")
        self.assertEqual(202, status)
        req = os.path.join(self.ctrl, "provision", "request")
        self.assertEqual("doctor-fix", open(req, encoding="utf-8").read().splitlines()[0])

    def test_a_second_run_while_one_is_in_flight_is_409(self):
        self.start()
        self.assertEqual(202, self.request("POST", "/doctor")[0])
        self.assertEqual(409, self.request("POST", "/doctor/fix")[0])

    def test_the_report_and_the_result_are_read_back(self):
        self.start()
        os.makedirs(os.path.join(self.ctrl, "provision"), exist_ok=True)
        with open(os.path.join(self.ctrl, "provision", "doctor.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("doctor - Linux\n\n  4 ok, 0 failed\n")
        with open(os.path.join(self.ctrl, "provision", "result"), "w",
                  encoding="utf-8") as fh:
            json.dump({"action": "doctor", "ok": True, "note": "report written"}, fh)
        status, _, body = self.request("GET", "/doctor")
        data = json.loads(body)
        self.assertEqual("doctor", data["last"]["action"])
        self.assertIn("4 ok, 0 failed", data["report"])


if __name__ == "__main__":
    unittest.main()
