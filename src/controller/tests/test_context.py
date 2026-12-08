"""Context: the bundle of collaborators the handler and the watch loop share.

The one thing worth pinning here is the ENGINE fallback. It is what GET /models
reports, and it must name the engine a fresh install actually runs - llamacpp,
the same default the supervisor's own reader uses (src/supervisor/lib/conf.sh).
A fallback the supervisor would never start made the API announce an engine the
machine was not serving.
"""
import os
import shutil
import tempfile
import unittest

from ctrl.config import Config
from ctrl.context import Context


class ContextEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cadger-ctx-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = Config.load({"CADGER_CTRL": self.tmp})

    def _write_settings(self, text):
        with open(os.path.join(self.tmp, "settings.conf"), "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_engine_defaults_to_llamacpp(self):
        # No settings.conf at all: the fallback must match the supervisor's own
        # default, or the API would report an engine nothing runs.
        ctx = Context(self.cfg)
        self.assertEqual(ctx.engine(), "llamacpp")

    def test_engine_is_read_from_settings(self):
        self._write_settings("ENGINE=polystrata\n")
        ctx = Context(self.cfg)
        self.assertEqual(ctx.engine(), "polystrata")


if __name__ == "__main__":
    unittest.main()
