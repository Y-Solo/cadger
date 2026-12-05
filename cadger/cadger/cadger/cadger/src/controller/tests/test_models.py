"""models.conf / known.list: validation, atomic writes, group and mode kept."""
import os
import stat
import tempfile
import unittest

from ctrl.models import Models, valid_name


class ValidNameTests(unittest.TestCase):
    def test_accepts_real_references(self):
        for name in ("llama-3-8b", "meta-llama/Llama-3-8B", "repo:Q4_K_M", "7b", "a.b_c"):
            self.assertTrue(valid_name(name), name)

    def test_rejects_dangerous_names(self):
        for name in ("", "-flag", ".hidden", "a b", "a;b", "a$(x)",
                     "a" * 129, "../etc", "x\n"):
            self.assertFalse(valid_name(name), name)


class ModelsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cadger-models-")
        self.models_path = os.path.join(self.dir, "models.conf")
        self.known_path = os.path.join(self.dir, "known.list")
        self.store = Models(self.models_path, self.known_path)

    def test_read_missing_is_empty(self):
        self.assertEqual(self.store.read(), {})
        self.assertEqual(self.store.known(), [])

    def test_select_writes_conf_and_known(self):
        self.store.select("meta-llama", "Llama-3-8B")
        cfg = self.store.read()
        self.assertEqual(cfg["FAMILY"], "meta-llama")
        self.assertEqual(cfg["MODEL"], "Llama-3-8B")
        self.assertEqual(cfg["REF"], "meta-llama/Llama-3-8B")
        self.assertEqual(cfg["CONTEXT"], "256k")   # defaults applied
        self.assertEqual(self.store.known(), ["meta-llama/Llama-3-8B"])

    def test_conf_is_mode_0664(self):
        self.store.select("f", "m")
        mode = stat.S_IMODE(os.stat(self.models_path).st_mode)
        self.assertEqual(mode, 0o664)
        mode = stat.S_IMODE(os.stat(self.known_path).st_mode)
        self.assertEqual(mode, 0o664)

    def test_known_is_deduplicated(self):
        self.store.select("f", "m")
        self.store.select("f", "m")
        self.store.select("f", "m")
        self.assertEqual(self.store.known(), ["f/m"])

    def test_known_accumulates_distinct_models(self):
        self.store.select("f", "m1")
        self.store.select("f", "m2")
        self.assertEqual(self.store.known(), ["f/m1", "f/m2"])

    def test_select_keeps_tuning_and_foreign_keys(self):
        with open(self.models_path, "w", encoding="utf-8") as fh:
            fh.write("FAMILY=old\nMODEL=old\nCONTEXT=128k\nKV=q8_0\nEXTRA=keepme\n")
        self.store.select("new", "m")
        cfg = self.store.read()
        self.assertEqual(cfg["CONTEXT"], "128k")   # kept, not reset to default
        self.assertEqual(cfg["KV"], "q8_0")
        self.assertEqual(cfg["EXTRA"], "keepme")
        self.assertEqual(cfg["FAMILY"], "new")

    def test_atomic_write_leaves_no_temp_file(self):
        self.store.select("f", "m")
        leftovers = [n for n in os.listdir(self.dir) if n.startswith(".cadger.tmp")]
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
