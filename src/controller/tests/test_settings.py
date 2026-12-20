import os
import tempfile
import unittest

from ctrl.context import Context
from ctrl.config import Config
from ctrl.settings import Settings


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "settings.conf")

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_is_empty(self):
        self.assertEqual(Settings(self.path).all(), {})

    def test_hot_reload_on_mtime_change(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("# c\nIDLE_TIMEOUT=300\nENGINE=polystrata\n")
        settings = Settings(self.path)
        self.assertEqual(settings.get("IDLE_TIMEOUT"), "300")
        self.assertEqual(settings.get("ENGINE"), "polystrata")
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("IDLE_TIMEOUT=0\nENGINE=other\n")
        st = os.stat(self.path)
        os.utime(self.path, ns=(st.st_atime_ns + 5_000_000_000, st.st_mtime_ns + 5_000_000_000))
        self.assertEqual(settings.get("IDLE_TIMEOUT"), "0")
        self.assertEqual(settings.get("ENGINE"), "other")

    def test_context_defaults_and_limits(self):
        cfg = Config.load({"CADGER_CTRL": self.tmp.name, "CADGER_STATE_DIR": self.tmp.name})
        ctx = Context(cfg)
        self.assertEqual(ctx.engine(), "polystrata")
        self.assertEqual(ctx.idle_limit(), 300)
        self.assertEqual(ctx.proxy_port(), 8081)
        self.assertEqual(ctx.phase(), "booting")
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("IDLE_TIMEOUT=notanumber\nENGINE=polystrata\n")
        self.assertEqual(ctx.idle_limit(), 300)
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("IDLE_TIMEOUT=0\n")
        self.assertEqual(ctx.idle_limit(), 0)
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("IDLE_TIMEOUT=42\n")
        self.assertEqual(ctx.idle_limit(), 42)


if __name__ == "__main__":
    unittest.main()
