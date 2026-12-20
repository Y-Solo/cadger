import json
import os
import time
import unittest

from ctrl import lastgood
from tests.support import Harness


class LastgoodTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()
        self.cfg = self.h.config
        self.run_rel = "data/polystrata-src/terminal/strata-file-test.gguf.json"
        self.h.write(self.run_rel, json.dumps({"args": ["--model", "/data/gguf/test.gguf"],
                                               "user_args": []}))

    def tearDown(self):
        self.h.close()

    def test_keep_then_take_back_when_a_new_tuning_dies(self):
        self.assertEqual(lastgood.keep_or_take_back(self.h.ctx, listening=lambda c: True), "kept")
        self.assertTrue(os.path.exists(os.path.join(self.cfg.ctrl_dir, "last-good", "models.conf")))
        # a new tuning breaks the start
        time.sleep(0.02)
        self.h.write("engine.env", "CONTEXT=999999\n")
        marker = self.h.write("data/.cadger/last-start", "result=died\ntime=123\npid=1\nrc=7\n")
        served = os.path.join(self.cfg.ctrl_dir, "last-good", "served")
        stamp = os.path.getmtime(served) + 10
        os.utime(marker, (stamp, stamp))
        verdict = lastgood.keep_or_take_back(self.h.ctx, listening=lambda c: False)
        self.assertEqual(verdict, "restored")
        self.assertNotIn("CONTEXT=999999", self.h.read("engine.env"))
        # answered once: a second call does nothing
        self.assertEqual(lastgood.keep_or_take_back(self.h.ctx, listening=lambda c: False), "")

    def test_old_death_is_not_answered(self):
        self.assertEqual(lastgood.keep_or_take_back(self.h.ctx, listening=lambda c: True), "kept")
        self.h.write("data/.cadger/last-start", "result=died\ntime=1\npid=1\nrc=1\n")
        old = os.path.getmtime(os.path.join(self.cfg.ctrl_dir, "last-good", "served")) - 100
        os.utime(os.path.join(self.cfg.ctrl_dir, "last-good", "served"), (old, old))
        self.assertEqual(lastgood.keep_or_take_back(self.h.ctx, listening=lambda c: False), "")

    def test_nothing_to_restore_when_live_files_match(self):
        self.assertEqual(lastgood.keep_or_take_back(self.h.ctx, listening=lambda c: True), "kept")
        marker = self.h.write("data/.cadger/last-start", "result=died\ntime=5\npid=1\nrc=1\n")
        served = os.path.join(self.cfg.ctrl_dir, "last-good", "served")
        stamp = os.path.getmtime(served) + 10
        os.utime(marker, (stamp, stamp))
        self.assertEqual(lastgood.keep_or_take_back(self.h.ctx, listening=lambda c: False), "")
        self.assertTrue(os.path.exists(os.path.join(self.cfg.ctrl_dir, "last-good", "handled")))

    def test_no_snapshot_means_nothing_to_do(self):
        self.h.write("data/.cadger/last-start", "result=died\ntime=5\npid=1\nrc=1\n")
        self.assertEqual(lastgood.keep_or_take_back(self.h.ctx, listening=lambda c: False), "")


if __name__ == "__main__":
    unittest.main()
