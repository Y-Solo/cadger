"""The settings that last served, and the ones taken back when a start dies.

The point of this module is a machine that cannot be left dead by a tuning: cadger writes
the settings, the engine decides whether they start, and when the engine says no the box
would otherwise sit there refusing every start while the person who changed it reads logs
that do not mention their change. So: what served is remembered, and a start that dies after
it is answered by putting those files back.
"""
import os
import shutil
import tempfile
import time
import unittest

from ctrl import lastgood
from ctrl.config import Config
from ctrl.context import Context


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class LastGoodTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cadger-lastgood-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = Config.load({"CADGER_CTRL": self.tmp, "LLM_HOST": "127.0.0.1",
                                "LLM_PORT": "1", "CADGER_POWEROFF_BACKEND": "log"})
        # The active engine comes from settings.conf on a real machine, so it comes from
        # settings.conf here - written BEFORE the Context that reads it, because a test that
        # assumed a default would test a different engine.
        _write(os.path.join(self.tmp, "settings.conf"), "ENGINE=polystrata\n")
        self.ctx = Context(self.cfg)
        # The engine's descriptor, as a real one: the run config lives in the store, under a
        # name derived from the model.
        _write(os.path.join(self.tmp, "engines", "polystrata.conf"),
               "NAME=polystrata\nSTORE=/data\n"
               "ARGS_CONF=/data/src/terminal/strata-{family}-{model}.json\n")
        self.models = os.path.join(self.tmp, "models.conf")
        self.env = self.cfg.engine_env_path
        self.run_cfg = os.path.join(self.tmp, "data", "src", "terminal",
                                    "strata-qwen4-ud-iq4_xs.json")
        self.served = os.path.join(self.tmp, lastgood.DIR_NAME, "served")
        # The store is /data (the descriptor says so), so both containers write the
        # supervisor's verdict at /data/.cadger/last-start - which is where the real machine
        # keeps it, beside the engine's own captured option list.
        self.marker = os.path.join(self.tmp, "data", ".cadger", "last-start")
        self.good()

    def good(self):
        _write(self.models, "FAMILY=qwen4\nMODEL=UD-IQ4_XS\nKV=q8_0\n")
        _write(self.env, "MTP=on\n")
        _write(self.run_cfg, '{\n "args": [\n  "--model",\n  "/data/gguf/X.gguf"\n ]\n}')

    def state(self):
        return lastgood.keep(self.ctx)

    def died(self, rc="2", when=None, ok="yes"):
        _write(self.marker, "result=%s\ntime=%d\npid=1\nrc=%s\n"
               % ("died" if ok == "yes" else "started", 1700000000000000000, rc))
        if when is not None:
            os.utime(self.marker, (when, when))

    # --- what served is noted -------------------------------------------------
    def test_what_serves_is_noted_with_the_engine_own_record(self):
        # The engine's recorded run config is part of "the settings", and it is the half
        # that makes a start FAST: the engine starts from it, so a copy of it is what turns
        # a recovery into a model load rather than a full setup.
        self.assertEqual("kept", self.state())
        for name in ("models.conf", "engine.env", os.path.basename(self.run_cfg), "served"):
            self.assertTrue(os.path.exists(os.path.join(self.tmp, lastgood.DIR_NAME, name)),
                            "%s was kept" % name)

    def test_the_same_settings_are_not_noted_twice(self):
        self.assertEqual("kept", self.state())
        self.assertEqual("", self.state(), "nothing changed, so nothing is written")

    # --- what died is answered ------------------------------------------------
    def test_a_start_that_died_puts_the_served_settings_back(self):
        self.state()
        _write(self.models, "FAMILY=qwen4\nMODEL=UD-IQ4_XS\nKV=not-a-format\n")
        _write(self.run_cfg, '{\n "args": []\n}')
        self.died(rc="2", when=time.time() + 5)
        self.assertEqual("restored", lastgood.take_back(self.ctx))
        self.assertEqual("q8_0", [ln.split("=", 1)[1] for ln in
                                  _text(self.models).splitlines()
                                  if ln.startswith("KV=")][0],
                         "the cache format that served is back")
        self.assertIn("X.gguf", _text(self.run_cfg),
                      "and so is the engine's own record")
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "restart")),
                        "the engine is asked to start again with them")

    def test_one_death_is_answered_once(self):
        # Otherwise a controller restart would put the same settings back for ever.
        self.state()
        _write(self.models, "FAMILY=qwen4\nMODEL=UD-IQ4_XS\n")
        self.died(when=time.time() + 5)
        self.assertEqual("restored", lastgood.take_back(self.ctx))
        self.assertEqual("", lastgood.take_back(self.ctx), "the same death is not re-answered")

    def test_a_start_that_died_before_the_snapshot_is_left_alone(self):
        # A death older than what served is a different story - a crash, a machine switched
        # off at the wall - and putting old settings over a change nobody has tested yet
        # would be cadger inventing an opinion.
        self.state()
        _write(self.models, "FAMILY=qwen4\nMODEL=UD-IQ4_XS\nKV=newer\n")
        self.died(when=time.time() - 100)
        self.assertEqual("", lastgood.take_back(self.ctx))
        self.assertIn("KV=newer", _text(self.models), "the newer setting is kept")

    def test_nothing_is_put_back_when_the_files_already_match(self):
        self.state()
        self.died(when=time.time() + 5)
        self.assertEqual("", lastgood.take_back(self.ctx), "nothing to take back")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "restart")),
                         "and no restart is asked for: a crash the settings had nothing to "
                         "do with must not get a spurious one")

    def test_no_snapshot_means_nothing_to_put_back(self):
        self.died(when=time.time() + 5)
        self.assertEqual("", lastgood.take_back(self.ctx))

    def test_a_start_that_started_is_not_a_death(self):
        self.state()
        _write(self.models, "FAMILY=qwen4\nMODEL=UD-IQ4_XS\nKV=newer\n")
        self.died(ok="no", when=time.time() + 5)
        self.assertEqual("", lastgood.take_back(self.ctx))

    # --- and it can never stop the watch loop ---------------------------------
    def test_a_check_that_cannot_run_never_raises(self):
        # The watch loop calls this on every serving pass: a fault here must not be able to
        # stop cadger watching, and the machine keeps running with what it has.
        self.assertEqual("", lastgood.keep_or_take_back(object()))
        self.assertEqual("", lastgood.keep_or_take_back(object(),
                                                        listening=lambda cfg: True))


if __name__ == "__main__":
    unittest.main()
