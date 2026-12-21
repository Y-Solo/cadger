import os
import tempfile
import unittest

from ctrl import models


class ModelsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.models_path = os.path.join(self.dir, "models.conf")
        self.known_path = os.path.join(self.dir, "known.list")
        with open(self.models_path, "w", encoding="utf-8") as fh:
            fh.write("# header\nREF=old/model\nFAMILY=old\nMODEL=model\nCUSTOM=kept\n")
        self.m = models.Models(self.models_path, self.known_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_names_and_files(self):
        self.assertTrue(models.valid_name("qwen36/UD-Q3_K_M"))
        self.assertTrue(models.valid_name("file:a-b.gguf"))
        self.assertFalse(models.valid_name("a/../../etc"))
        self.assertFalse(models.valid_name("x\n"))
        self.assertFalse(models.valid_name(""))
        self.assertTrue(models.valid_file_name("a.gguf"))
        self.assertFalse(models.valid_file_name("dir/a.gguf"))
        self.assertTrue(models.is_model_file("model.gguf"))
        self.assertFalse(models.is_model_file("mmproj-BF16.gguf"))
        self.assertFalse(models.is_model_file("model-00001-of-00002.gguf"))
        self.assertFalse(models.is_model_file("model.bin"))

    def test_valid_context(self):
        self.assertEqual(models.valid_context(131072), 131072)
        self.assertEqual(models.valid_context("128k"), 131072)
        self.assertEqual(models.valid_context("64K"), 65536)
        self.assertEqual(models.valid_context("131_072"), 131072)
        for bad in ("1k", "4095", "2000000", "abc", "²", "", None):
            self.assertIsNone(models.valid_context(bad), bad)

    def test_kv_and_vision(self):
        self.assertIsNone(models.kv_error("q8_0"))
        self.assertIsNone(models.kv_error("bf16"))
        self.assertIn("q4_0", models.kv_error("q4_0"))
        self.assertIsNotNone(models.kv_error(""))
        self.assertIsNotNone(models.kv_error("bad kv"))
        self.assertEqual(models.valid_vision(" YES "), "yes")
        self.assertEqual(models.valid_vision("off"), "no")
        self.assertEqual(models.valid_vision("gpu"), "gpu")
        self.assertIsNone(models.valid_vision("maybe"))

    def test_select_rewrites_in_canonical_order(self):
        self.m.select("file", "x.gguf", vision="yes", context=131072, kv="q8_0")
        with open(self.models_path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("REF=file:x.gguf", text)
        self.assertIn("FAMILY=file", text)
        self.assertIn("MODEL=x.gguf", text)
        self.assertLess(text.index("FAMILY="), text.index("MODEL="))
        self.assertLess(text.index("MODEL="), text.index("CONTEXT="))
        self.assertLess(text.index("CONTEXT="), text.index("KV="))
        self.assertLess(text.index("KV="), text.index("VISION="))
        self.assertIn("CUSTOM=kept", text)
        self.assertEqual(self.m.known(), ["file:x.gguf"])
        cfg = self.m.read()
        self.assertEqual(cfg["VISION"], "yes")

    def test_select_defaults_vision_to_no(self):
        self.m.select("qwen36", "UD-Q3_K_M")
        cfg = self.m.read()
        self.assertEqual(cfg["REF"], "qwen36/UD-Q3_K_M")
        self.assertEqual(cfg["VISION"], "no")

    def test_tune_keeps_model_and_drops_empty_kv(self):
        self.m.select("file", "x.gguf", context=32768, kv="q8_0")
        self.m.tune(context=65536, kv="")
        cfg = self.m.read()
        self.assertEqual(cfg["REF"], "file:x.gguf")
        self.assertEqual(cfg["CONTEXT"], "65536")
        self.assertNotIn("KV", cfg)
        with self.assertRaises(ValueError):
            models.Models(os.path.join(self.dir, "empty.conf"), self.known_path).tune(context=4096)

    def test_available_lists_declared_offers_and_files(self):
        os.makedirs(os.path.join(self.dir, "data", "gguf"))
        for name in ("a.gguf", "b.gguf", "mmproj-x.gguf"):
            open(os.path.join(self.dir, "data", "gguf", name), "w").close()
        desc = {"MODEL_COUNT": "2",
                "MODEL_1_REF": "file:a.gguf", "MODEL_1_PART_1": "a.gguf|1|sha|url",
                "MODEL_2_REF": "file:missing.gguf",
                "MODEL_2_PART_1": "missing.gguf|1|sha|url"}
        avail = self.m.available(desc)
        self.assertEqual(avail, ["file:a.gguf", "file:b.gguf"])

    def test_set_key_keeps_comments_and_single_line(self):
        path = os.path.join(self.dir, "s.conf")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# c\nKEY=1\n# KEY=2\nKEY=3\nOTHER=x\n")
        models.set_key(path, "KEY", "9")
        models.set_key(path, "NEW", "v")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("# c", text)
        self.assertIn("# KEY=2", text)
        self.assertEqual(text.count("\nKEY="), 1)
        self.assertIn("KEY=9\n", text)
        self.assertIn("NEW=v\n", text)
        self.assertIn("OTHER=x", text)


if __name__ == "__main__":
    unittest.main()
