import json
import os
import unittest

from ctrl import engine
from tests.support import REPO_ROOT, Harness


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()
        self.cfg = self.h.config

    def tearDown(self):
        self.h.close()

    def test_descriptor_surface_and_tuning(self):
        desc = engine.descriptor(self.cfg, "polystrata")
        self.assertEqual(desc["NAME"], "polystrata")
        self.assertEqual(desc["TITLE"], "PolyStrata")
        self.assertEqual(engine.engine_names(self.cfg), ["polystrata"])
        surface = engine.surface(self.cfg, "polystrata", self.h.ctx.models.read())
        self.assertEqual(surface["engine"], "polystrata")
        self.assertEqual(surface["descriptor"]["TITLE"], "PolyStrata")
        self.assertIn("CMD", surface["descriptor_other_keys"])
        self.assertIn("BENCH_ENV", surface["descriptor_other_keys"])
        self.assertEqual(surface["tuning"], {"context": "", "kv": "", "vision": "no"})
        self.assertEqual(surface["tuning_forwarded"],
                         {"context": True, "kv": True, "vision": True})
        # a 'file:' reference uses MODEL_ENV_LOCAL: MODEL_PATH is what reaches the engine
        self.assertEqual(surface["env_from_descriptor"].get("MODEL_PATH"),
                         "/data/gguf/test.gguf")
        self.assertEqual(surface["env_from_descriptor"].get("VISION"), "no")
        self.assertNotIn("FAMILY", surface["env_from_descriptor"])
        self.assertEqual(surface["capabilities"]["bench"]["env"], "TUNE")
        self.assertTrue(surface["capabilities"]["flags"])

    def test_local_model_env_uses_model_path(self):
        desc = engine.descriptor(self.cfg, "polystrata")
        env = engine.descriptor_env(desc, {"REF": "file:test.gguf", "FAMILY": "file",
                                           "MODEL": "test.gguf"}, {"MODEL_PATH": "/mine"})
        self.assertNotIn("MODEL_PATH", env)          # engine.env wins

    def test_bench_capability(self):
        desc = engine.descriptor(self.cfg, "polystrata")
        self.assertEqual(engine.bench_capability(desc), {
            "env": "TUNE", "values": ["quick", "thorough"],
            "reset": ["/data/polystrata-src/terminal/strata-*.json"]})
        self.assertIsNone(engine.bench_capability({"NAME": "x"}))
        self.assertIsNone(engine.bench_capability({"BENCH_ENV": "bad name"}))
        self.assertEqual(engine.bench_capability({"BENCH_ENV": "TUNE", "BENCH_VALUES": "a, b"}),
                         {"env": "TUNE", "values": ["a", "b"], "reset": []})

    def test_host_path_gguf_dir_and_run_config(self):
        cfg = self.cfg
        self.assertEqual(engine.gguf_dir(cfg), os.path.join(cfg.data_dir, "gguf"))
        self.assertEqual(engine.host_path(cfg, "polystrata", "/data/gguf/x.gguf"),
                         os.path.join(cfg.data_dir, "gguf", "x.gguf"))
        self.assertEqual(engine.host_path(cfg, "polystrata", "/other/x"), "/other/x")
        models = {"FAMILY": "file", "MODEL": "test.gguf"}
        derived = os.path.join(cfg.data_dir, "polystrata-src", "terminal",
                               "strata-file-test.gguf.json")
        self.assertEqual(engine.run_config_path(cfg, "polystrata", models), derived)
        self.h.write("data/polystrata-src/terminal/strata-file-test.gguf.json",
                     json.dumps({"args": ["--model", "/data/gguf/test.gguf"], "user_args": []}))
        self.assertEqual(engine.run_config_path(cfg, "polystrata", models), derived)
        self.assertTrue(os.path.exists(engine.run_config_path(cfg, "polystrata", models)))
        # fallback: the engine names its file differently but names this model inside
        self.h.write("data/polystrata-src/terminal/strata-other-name.json",
                     json.dumps({"args": ["--model", "/data/gguf/test.gguf"]}))
        os.remove(derived)
        self.assertEqual(engine.run_config_path(cfg, "polystrata", models),
                         os.path.join(cfg.data_dir, "polystrata-src", "terminal",
                                      "strata-other-name.json"))

    def test_refusal_of_reserved_and_empty_keys(self):
        desc = engine.descriptor(self.cfg, "polystrata")
        self.assertIsNone(engine.refusal("CONTEXT", "131072", desc))
        self.assertIsNone(engine.refusal("CONTEXT", None, desc))
        for key in ("PATH", "LD_PRELOAD", "CADGER_STATE_DIR", "API_KEY", "FAMILY", "MODEL",
                    "MODEL_PATH", "bad-key", "1ABC"):
            self.assertIsNotNone(engine.refusal(key, "x", desc), key)
        self.assertIsNotNone(engine.refusal("CONTEXT", "   ", desc))
        self.assertIsNotNone(engine.refusal("CONTEXT", "a\nb", desc))
        bad = engine.validate({"PATH": "/x", "CONTEXT": "1"}, ["FAMILY"], desc)
        self.assertIn("PATH", bad)
        self.assertIn("FAMILY", bad)
        self.assertNotIn("CONTEXT", bad)

    def test_write_env_preserves_comments_and_rewrites_duplicates(self):
        self.h.write("engine.env", "# header\nCONTEXT=1\nKV=q8_0\nCONTEXT=2\nKEEP=yes\n")
        engine.write_env(self.cfg, {"CONTEXT": "4096", "TUNE": "quick"}, ["KV"])
        text = self.h.read("engine.env")
        self.assertIn("# header", text)
        self.assertIn("CONTEXT=4096", text)
        self.assertNotIn("CONTEXT=1", text)
        self.assertNotIn("KV=", text)
        self.assertIn("KEEP=yes", text)
        self.assertIn("TUNE=quick", text)
        self.assertEqual(engine.read_kv(self.cfg.engine_env_path)["CONTEXT"], "4096")

    def test_flag_helpers(self):
        self.assertEqual(engine.flag_groups(["--a", "1", "2", "--b", "3"]),
                         [["--a", "1", "2"], ["--b", "3"]])
        self.assertEqual(engine.set_flags(["--a", "1", "--b", "2"], ["--a", "9", "8"]),
                         ["--b", "2", "--a", "9", "8"])
        self.assertEqual(engine.clear_flags(["--a", "1", "--b", "2"], ["--a"]), ["--b", "2"])
        self.assertEqual(engine.clear_misses(["--a", "1"], ["--a", "--no-draft"]), ["--no-draft"])
        self.assertEqual(engine.check_flags(["--kv", "q8_0"]), {})
        self.assertIn("--api-key", engine.check_flags(["--api-key", "x"]))
        self.assertTrue(engine.check_flags(["value-without-option"]))
        self.assertTrue(engine.check_flags(["--help"]))
        self.assertTrue(engine.check_flags([]))

    def test_run_config_read_write_startable(self):
        path = os.path.join(self.h.dir, "run.json")
        cfg = {"args": ["--model", "x"], "user_args": []}
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        self.assertIsNone(engine.startable(cfg))
        self.assertIsNotNone(engine.startable({"args": []}))
        self.assertIsNotNone(engine.startable([]))
        self.assertIsNotNone(engine.startable({"args": ["x"], "user_args": "nope"}))
        engine.write_run_config(path, {"args": ["--model", "x"], "user_args": ["--threads", "4"]})
        self.assertEqual(engine.read_run_config(path)["user_args"], ["--threads", "4"])
        self.assertTrue(os.path.exists(path + ".bak"))
        self.assertIn("\n ", open(path, encoding="utf-8").read())   # indent=1 like the engine

    def test_validate_descriptor(self):
        good = engine.descriptor(self.cfg, "polystrata")
        self.assertEqual(engine.validate_descriptor(good), [])
        repo = os.path.join(REPO_ROOT, "engines", "template.conf")
        template = engine.read_kv(repo)
        self.assertEqual(engine.validate_descriptor(template), [])
        self.assertTrue(engine.validate_descriptor({"NAME": "x"}))
        self.assertTrue(engine.validate_descriptor({"NAME": "x", "CMD": "a {bogus}"}))
        self.assertTrue(engine.validate_descriptor({"NAME": "bad name", "CMD": "x",
                                                    "BUILD_URL": "https://x"}))
        self.assertTrue(engine.validate_descriptor({"NAME": "x", "CMD": "x",
                                                    "BUILD_URL": "https://x",
                                                    "BENCH_ENV": "TUNE"}))
        self.assertTrue(engine.validate_descriptor({"NAME": "x", "CMD": "x",
                                                    "BUILD_URL": "https://x",
                                                    "BENCH_ENV": "PATH", "BENCH_VALUES": "a"}))
        self.assertEqual(engine.validate_descriptor({"NAME": "x", "CMD": "x",
                                                     "BUILD_URL": "https://x",
                                                     "BENCH_ENV": "TUNE", "BENCH_VALUES": "a"}),
                         [])

    def test_write_run_env_and_host_facts(self):
        path = engine.write_run_env(self.cfg, "polystrata")
        self.assertEqual(path, self.cfg.run_env_path("polystrata"))
        text = self.h.read("run/polystrata.env")
        self.assertIn("CADGER_ENGINE=polystrata", text)
        self.assertIn("API_KEY=sk-cadger-local", text)
        facts = engine.host_facts(self.cfg)
        self.assertEqual(facts["gpu"]["name"], "Test GPU")
        self.assertEqual(facts["gpu"]["driver"], "580.65")
        if hasattr(os, "statvfs"):
            self.assertEqual(facts["disk"]["path"], self.cfg.data_dir)
        self.assertIn("cpu", facts)

    def test_log_tail_hides_the_upstream_key(self):
        log_path = os.path.join(self.cfg.data_dir, "engine.log")
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write("line1\nusing key sk-cadger-local here\nline3\n")
        self.h.write("data/polystrata-src/terminal/strata-file-test.gguf.json",
                     json.dumps({"args": ["x"], "log": "/data/engine.log"}))
        tail, truncated = engine.log_tail(self.cfg, "polystrata",
                                          {"FAMILY": "file", "MODEL": "test.gguf"})
        self.assertIn("line3", tail)
        self.assertNotIn("sk-cadger-local", tail)
        self.assertFalse(truncated)


if __name__ == "__main__":
    unittest.main()
