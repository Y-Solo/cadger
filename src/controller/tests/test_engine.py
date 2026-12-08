"""The engine surface: what cadger shows a caller, and what it refuses to write.

Two rules drive everything here, and both come from the same lesson: a setting that
cadger accepts and the supervisor then drops would be a setting that silently does
nothing, and a write that leaves the file in a shape the readers disagree with is worse
than no write at all.
"""
import os
import tempfile
import unittest

from ctrl import engine
from ctrl.config import Config

DESCRIPTOR = """\
NAME=polystrata
TITLE=PolyStrata
PORT=8080
STORE=/data
DEFAULT_MODEL=qwen36/UD-Q3_K_M
MODEL_ENV=FAMILY={family} MODEL={model}
MODEL_ENV_LOCAL=MODEL_PATH={path}
TUNING_ENV=CONTEXT={context} KV={kv} VISION={vision}
# a comment nobody should lose
ODD_KEY=kept
"""


class SurfaceTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cadger-surface-")
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        self.cfg = Config.load({"CADGER_CTRL": self.tmp})
        os.makedirs(self.cfg.engines_dir, exist_ok=True)

    def write_descriptor(self, text=DESCRIPTOR, name="polystrata"):
        with open(os.path.join(self.cfg.engines_dir, "%s.conf" % name), "w") as fh:
            fh.write(text)

    def read_env(self):
        return engine.read_kv(self.cfg.engine_env_path)

    def write_env(self, text):
        with open(self.cfg.engine_env_path, "w", encoding="utf-8") as fh:
            fh.write(text)


class DescriptorTests(SurfaceTestCase):
    def test_a_descriptor_is_read_the_way_every_other_reader_reads_it(self):
        self.write_descriptor()
        desc = engine.descriptor(self.cfg, "polystrata")
        self.assertEqual(desc["NAME"], "polystrata")
        self.assertEqual(desc["PORT"], "8080")
        self.assertEqual(desc["ODD_KEY"], "kept")

    def test_a_missing_descriptor_is_empty_not_an_exception(self):
        self.assertEqual({}, engine.descriptor(self.cfg, "nope"))

    def test_the_keys_that_name_the_model_are_found(self):
        desc = {"MODEL_ENV": "FAMILY={family} MODEL={model}",
                "MODEL_ENV_LOCAL": "MODEL_PATH={path}"}
        self.assertEqual(engine.model_keys(desc), {"FAMILY", "MODEL", "MODEL_PATH"})

    def test_the_surface_shows_the_contract_and_the_live_env(self):
        self.write_descriptor()
        self.write_env("STRATA_ROUTE_TAIL_SKIP=7\n")
        with open(self.cfg.models_path, "w") as fh:
            fh.write("REF=qwen4/UD-IQ4_XS\nFAMILY=qwen4\nMODEL=UD-IQ4_XS\n"
                     "CONTEXT=262144\nKV=q8_0\nVISION=yes\n")
        out = engine.surface(self.cfg, "polystrata", engine.read_kv(self.cfg.models_path))
        self.assertEqual(out["engine"], "polystrata")
        self.assertEqual(out["descriptor"]["MODEL_ENV"], "FAMILY={family} MODEL={model}")
        self.assertEqual(out["tuning"], {"context": "262144", "kv": "q8_0", "vision": "yes"})
        self.assertEqual(out["env"], {"STRATA_ROUTE_TAIL_SKIP": "7"})


class RefusalTests(SurfaceTestCase):
    def test_a_shell_name_is_the_shape_a_key_must_have(self):
        for bad in ("", "1ABC", "A-B", "A.B", "A B", "A\nB"):
            self.assertIsNotNone(engine.refusal(bad, "1", {}), bad)

    def test_the_keys_the_supervisor_would_drop_are_refused_here_too(self):
        for bad in ("PATH", "HOME", "IFS", "LD_PRELOAD", "CADGER_CTRL", "SHELL"):
            self.assertIsNotNone(engine.refusal(bad, "x", {}), bad)

    def test_a_key_that_names_the_model_is_refused_with_a_better_way(self):
        desc = {"MODEL_ENV": "FAMILY={family} MODEL={model}"}
        why = engine.refusal("MODEL", "something-else", desc)
        self.assertIsNotNone(why)
        self.assertIn("/models/select", why)

    def test_a_value_cannot_carry_a_line_break(self):
        self.assertIsNotNone(engine.refusal("OK", "a\nb", {}))
        self.assertIsNone(engine.refusal("OK", "a b\tc", {}))   # spaces are fine

    def test_validate_reports_every_bad_key_at_once(self):
        desc = {"MODEL_ENV": "MODEL={model}"}
        bad = engine.validate({"PATH": "x", "MODEL": "y", "GOOD": "1"}, ["BAD-NAME"], desc)
        self.assertEqual(sorted(bad), ["BAD-NAME", "MODEL", "PATH"])


class WriteEnvTests(SurfaceTestCase):
    def test_it_creates_the_file_when_there_is_none(self):
        engine.write_env(self.cfg, {"STRATA_ROUTE_TAIL_SKIP": "7"}, [])
        self.assertEqual(self.read_env(), {"STRATA_ROUTE_TAIL_SKIP": "7"})

    def test_comments_and_untouched_keys_are_kept_where_they_were(self):
        self.write_env("# the human's note\nENGINE_STAYS=1\n")
        engine.write_env(self.cfg, {"STRATA_DEFER_RANK": "4"}, [])
        text = engine.read_text(self.cfg.engine_env_path)
        self.assertIn("# the human's note", text)
        self.assertIn("ENGINE_STAYS=1", text)
        self.assertIn("STRATA_DEFER_RANK=4", text)

    def test_a_key_present_twice_is_rewritten_in_both_places(self):
        # The supervisor reads last-wins: replacing only the first line would leave the
        # old value winning and the write doing nothing.
        self.write_env("K=old\nOTHER=1\nK=old\n")
        engine.write_env(self.cfg, {"K": "new"}, [])
        self.assertEqual(self.read_env()["K"], "new")
        self.assertNotIn("K=old", engine.read_text(self.cfg.engine_env_path))

    def test_unset_removes_the_line_and_only_that_line(self):
        self.write_env("A=1\nB=2\n")
        engine.write_env(self.cfg, {}, ["A"])
        self.assertEqual(self.read_env(), {"B": "2"})

    def test_setting_and_unsetting_the_same_key_sets_it(self):
        self.write_env("A=1\n")
        engine.write_env(self.cfg, {"A": "2"}, ["A"])
        self.assertEqual(self.read_env(), {"A": "2"})

    def test_unsetting_a_key_that_is_not_there_is_not_an_error(self):
        self.write_env("A=1\n")
        engine.write_env(self.cfg, {}, ["NOPE"])
        self.assertEqual(self.read_env(), {"A": "1"})


if __name__ == "__main__":
    unittest.main()
