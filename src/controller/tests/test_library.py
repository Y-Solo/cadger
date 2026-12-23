import hashlib
import os
import time
import unittest
from unittest import mock

from ctrl import download, install, library

from .support import ServerTestCase

PART = b"GGUF"
VISION = b"VIS"
PART_SHA = hashlib.sha256(PART).hexdigest()
VISION_SHA = hashlib.sha256(VISION).hexdigest()

OFFERS = (
    "\nMODEL_COUNT=1\n"
    "MODEL_1_NAME=Test Qwen\n"
    "MODEL_1_WHY=one small test model\n"
    "MODEL_1_SIZE=7\n"
    "MODEL_1_REF=file:qwen-test.gguf\n"
    "MODEL_1_PART_1=qwen-test.gguf|%d|%s|https://example.invalid/qwen-test.gguf\n"
    "MODEL_1_MMPROJ=mmproj-test.gguf|%d|%s|https://example.invalid/mmproj-test.gguf\n"
    % (len(PART), PART_SHA, len(VISION), VISION_SHA)
)
PAYLOAD = {"https://example.invalid/qwen-test.gguf": PART,
           "https://example.invalid/mmproj-test.gguf": VISION}


def add_offers(h, offers_text=None):
    path = os.path.join(h.dir, "engines", "polystrata.conf")
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    base = [line for line in text.splitlines()
            if not line.startswith(("MODEL_", "SUGGEST_"))]
    h.write("engines/polystrata.conf",
            "\n".join(base) + "\n" + (OFFERS if offers_text is None else offers_text))


def fake_download(url, dest, sha256=None, size=None, progress=None, opener=None):
    data = PAYLOAD[url]
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as fh:
        fh.write(data)
    if progress:
        progress(len(data), len(data))
    return {"path": dest, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


class LibraryApiTests(ServerTestCase):
    def setUp(self):
        super().setUp()
        add_offers(self.h)

    def library(self):
        status, body, _ = self.h.request("GET", "/api/v1/models/library")
        self.assertEqual(status, 200)
        return body

    def wait_op(self, op_id):
        for _ in range(200):
            status, body, _ = self.h.request("GET", "/api/v1/operations/%s" % op_id)
            self.assertEqual(status, 200)
            if body["state"] in ("done", "failed"):
                return body
            time.sleep(0.01)
        self.fail("operation %s did not finish" % op_id)

    def test_library_lists_offers_and_loose_files(self):
        body = self.library()
        self.assertEqual(body["object"], "model_library")
        self.assertEqual(body["engine"], "polystrata")
        by_ref = {m["ref"]: m for m in body["models"]}
        offer = by_ref["file:qwen-test.gguf"]
        self.assertTrue(offer["offered"])
        self.assertEqual(offer["name"], "Test Qwen")
        self.assertEqual(offer["state"], "missing")
        self.assertFalse(offer["installed"])
        self.assertTrue(offer["can_download"])
        self.assertFalse(offer["can_delete"])
        self.assertEqual(offer["total_bytes"], len(PART) + len(VISION))
        self.assertFalse(offer["vision"]["present"])
        loose = by_ref["file:test.gguf"]
        self.assertFalse(loose["offered"])
        self.assertTrue(loose["installed"])
        self.assertTrue(loose["active"])
        self.assertFalse(loose["can_delete"])
        self.assertNotIn("file:mmproj-test.gguf", by_ref)

    def test_download_with_vision_then_refuse_active_delete_and_delete(self):
        with mock.patch.object(download, "download", side_effect=fake_download):
            status, body, _ = self.h.request("POST", "/api/v1/models/library/download",
                                             {"ref": "file:qwen-test.gguf", "vision": True})
            self.assertEqual(status, 202, body)
            op = self.wait_op(body["operation_id"])
            self.assertEqual(op["state"], "done", op)
            self.assertEqual(op["result"]["ref"], "file:qwen-test.gguf")
            self.assertTrue(op["result"]["vision"])
            self.assertEqual(op["bytes_done"], len(PART) + len(VISION))

        offer = {m["ref"]: m for m in self.library()["models"]}["file:qwen-test.gguf"]
        self.assertTrue(offer["installed"])
        self.assertTrue(offer["vision"]["present"])
        self.assertEqual(offer["state"], "installed")
        self.assertTrue(offer["can_delete"])
        self.assertFalse(offer["can_download"])
        # downloading again is refused
        status, body, _ = self.h.request("POST", "/api/v1/models/library/download",
                                         {"ref": "file:qwen-test.gguf", "vision": True})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "already_installed")

        # select it, then deletion is refused as in_use
        st, _, _ = self.h.request("POST", "/api/v1/model",
                                  {"family": "file", "model": "qwen-test.gguf", "vision": "yes"})
        self.assertEqual(st, 200)
        status, body, _ = self.h.request("POST", "/api/v1/models/library/delete",
                                         {"ref": "file:qwen-test.gguf"})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "in_use")
        self.assertTrue(os.path.exists(os.path.join(self.h.dir, "data", "gguf",
                                                    "qwen-test.gguf")))

        # switch back to test.gguf, then deletion removes the model and its reader
        self.h.write("models.conf", "REF=file:test.gguf\nFAMILY=file\nMODEL=test.gguf\n")
        self.h.write("known.list", "file:test.gguf\nfile:qwen-test.gguf\n")
        status, body, _ = self.h.request("POST", "/api/v1/models/library/delete",
                                         {"ref": "file:qwen-test.gguf"})
        self.assertEqual(status, 200, body)
        self.assertEqual(sorted(body["deleted"]), ["mmproj-test.gguf", "qwen-test.gguf"])
        self.assertFalse(body["kept_vision"])
        gguf = os.path.join(self.h.dir, "data", "gguf")
        self.assertFalse(os.path.exists(os.path.join(gguf, "qwen-test.gguf")))
        self.assertFalse(os.path.exists(os.path.join(gguf, "mmproj-test.gguf")))
        self.assertNotIn("file:qwen-test.gguf", self.h.read("known.list"))
        self.assertIn("file:test.gguf", self.h.read("known.list"))
        offer = {m["ref"]: m for m in self.library()["models"]}["file:qwen-test.gguf"]
        self.assertEqual(offer["state"], "missing")

    def test_download_without_vision_keeps_vision_missing_and_can_add_it_later(self):
        with mock.patch.object(download, "download", side_effect=fake_download):
            st, body, _ = self.h.request("POST", "/api/v1/models/library/download",
                                         {"ref": "file:qwen-test.gguf"})
            self.assertEqual(st, 202, body)
            self.wait_op(body["operation_id"])
            offer = {m["ref"]: m for m in self.library()["models"]}["file:qwen-test.gguf"]
            self.assertTrue(offer["installed"])
            self.assertFalse(offer["vision"]["present"])
            self.assertTrue(offer["can_download"])
            st, body, _ = self.h.request("POST", "/api/v1/models/library/download",
                                         {"ref": "file:qwen-test.gguf", "vision": True})
            self.assertEqual(st, 202, body)
            self.assertEqual(body["operation"]["files"], ["mmproj-test.gguf"])
            self.wait_op(body["operation_id"])
            offer = {m["ref"]: m for m in self.library()["models"]}["file:qwen-test.gguf"]
            self.assertTrue(offer["vision"]["present"])

    def test_download_auto_selects_only_when_no_model_is_selected(self):
        self.h.write("models.conf", "REF=\n")
        self.h.write("known.list", "")
        with mock.patch.object(download, "download", side_effect=fake_download):
            st, body, _ = self.h.request("POST", "/api/v1/models/library/download",
                                         {"ref": "file:qwen-test.gguf", "vision": True})
            self.assertEqual(st, 202, body)
            op = self.wait_op(body["operation_id"])
        self.assertEqual(op["state"], "done", op)
        self.assertEqual(op["result"]["selected"], "file:qwen-test.gguf")
        cfg = self.h.read("models.conf")
        self.assertIn("FAMILY=file", cfg)
        self.assertIn("MODEL=qwen-test.gguf", cfg)
        self.assertIn("VISION=yes", cfg)
        body = self.library()
        self.assertEqual(body["active"], "file:qwen-test.gguf")
        offer = {m["ref"]: m for m in body["models"]}["file:qwen-test.gguf"]
        self.assertTrue(offer["active"])
        self.assertFalse(offer["can_delete"])

    def test_download_errors_and_loose_delete(self):
        st, body, _ = self.h.request("POST", "/api/v1/models/library/download", {})
        self.assertEqual(st, 400)
        st, body, _ = self.h.request("POST", "/api/v1/models/library/download",
                                     {"ref": "file:unknown.gguf"})
        self.assertEqual(st, 404)
        self.assertEqual(body["error"]["code"], "not_found")
        st, body, _ = self.h.request("POST", "/api/v1/models/library/delete",
                                     {"ref": "file:../settings.conf"})
        self.assertEqual(st, 404)
        st, body, _ = self.h.request("POST", "/api/v1/models/library/delete", {})
        self.assertEqual(st, 400)
        self.h.write("data/gguf/extra.gguf", "EXTRA")
        self.h.write("known.list", "file:test.gguf\nfile:extra.gguf\n")
        st, body, _ = self.h.request("POST", "/api/v1/models/library/delete",
                                     {"ref": "file:extra.gguf"})
        self.assertEqual(st, 200, body)
        self.assertEqual(body["deleted"], ["extra.gguf"])
        self.assertFalse(os.path.exists(os.path.join(self.h.dir, "data", "gguf", "extra.gguf")))
        self.assertNotIn("file:extra.gguf", self.h.read("known.list"))

    def test_kept_vision_when_another_installed_offer_shares_it(self):
        # A second offer that uses the same picture reader.
        extra = ("\nMODEL_COUNT=2\n"
                 "MODEL_1_NAME=Test Qwen\n"
                 "MODEL_1_WHY=one small test model\n"
                 "MODEL_1_SIZE=7\n"
                 "MODEL_1_REF=file:qwen-test.gguf\n"
                 "MODEL_1_PART_1=qwen-test.gguf|%d|%s|https://example.invalid/qwen-test.gguf\n"
                 "MODEL_1_MMPROJ=mmproj-test.gguf|%d|%s|https://example.invalid/mmproj-test.gguf\n"
                 "MODEL_2_NAME=Shared reader\n"
                 "MODEL_2_SIZE=4\n"
                 "MODEL_2_REF=file:other-test.gguf\n"
                 "MODEL_2_PART_1=other-test.gguf|4|%s|https://example.invalid/other-test.gguf\n"
                 "MODEL_2_MMPROJ=mmproj-test.gguf|%d|%s|https://example.invalid/mmproj-test.gguf\n"
                 % (len(PART), PART_SHA, len(VISION), VISION_SHA,
                    hashlib.sha256(b"OTHR").hexdigest(), len(VISION), VISION_SHA))
        add_offers(self.h, extra)
        gguf = os.path.join(self.h.dir, "data", "gguf")
        for name, data in (("qwen-test.gguf", PART), ("other-test.gguf", b"OTHR"),
                           ("mmproj-test.gguf", VISION)):
            with open(os.path.join(gguf, name), "wb") as fh:
                fh.write(data)
        st, body, _ = self.h.request("POST", "/api/v1/models/library/delete",
                                     {"ref": "file:qwen-test.gguf"})
        self.assertEqual(st, 200, body)
        self.assertEqual(body["deleted"], ["qwen-test.gguf"])
        self.assertTrue(body["kept_vision"])
        self.assertTrue(os.path.exists(os.path.join(gguf, "mmproj-test.gguf")))


class UpdatesCheckApiTests(ServerTestCase):
    def test_forced_check_starts_the_root_update_units(self):
        st, body, _ = self.h.request("POST", "/api/v1/updates/check", {"target": "all"})
        self.assertEqual(st, 202, body)
        self.assertEqual(body["started"],
                         ["cadger-engine-update-check.service", "cadger-update-check.service"])
        starts = [unit for verb, unit in self.h.calls() if verb == "start"]
        self.assertIn("cadger-engine-update-check.service", starts)
        self.assertIn("cadger-update-check.service", starts)
        self.h.host.calls.clear()
        st, body, _ = self.h.request("POST", "/api/v1/updates/check", {"target": "engine"})
        self.assertEqual(st, 202, body)
        self.assertEqual(body["started"], ["cadger-engine-update-check.service"])
        st, body, _ = self.h.request("POST", "/api/v1/updates/check", {"target": "nope"})
        self.assertEqual(st, 400)

    def test_missing_update_units_report_not_installed(self):
        self.h.host.units_loaded = False
        st, body, _ = self.h.request("POST", "/api/v1/updates/check", {"target": "all"})
        self.assertEqual(st, 503)
        self.assertEqual(body["error"]["code"], "not_installed")


class LibraryUnitTests(unittest.TestCase):
    def test_offers_parse_legacy_suggest_fields(self):
        desc = {"SUGGEST_FILE": "a.gguf", "SUGGEST_SIZE": "12", "SUGGEST_SHA256": "abc",
                "SUGGEST_URL": "https://example.invalid/a.gguf"}
        got = library.offers(desc)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["ref"], "file:a.gguf")
        self.assertEqual(got[0]["parts"][0]["url"], "https://example.invalid/a.gguf")
        self.assertEqual(got[0]["size"], "12")

    def test_installer_resolves_downloads_without_questions(self):
        offered = [{"name": "First", "mmproj": {"name": "mmproj.gguf"}},
                   {"name": "Second", "mmproj": None}]
        args = install.parse_args([])
        self.assertEqual(install.install_downloads(args, offered), ([], None))
        self.assertEqual(install.install_idle_timeout(args, {}), 300)
        args = install.parse_args(["--download-model", "--download-vision"])
        selected, vision = install.install_downloads(args, offered)
        self.assertEqual([o["name"] for o in selected], ["First"])
        self.assertIs(vision, selected[0])
        self.assertEqual(install.install_idle_timeout(args, {"IDLE_TIMEOUT": "90"}), 90)
        self.assertEqual(install.install_idle_timeout(
            install.parse_args(["--idle-timeout", "0"]), {"IDLE_TIMEOUT": "90"}), 0)


if __name__ == "__main__":
    unittest.main()
