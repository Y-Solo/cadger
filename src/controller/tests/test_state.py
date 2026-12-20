import json
import os
import tempfile
import unittest

from ctrl.state import BootState


class BootStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "state.json")
        self.boot = "boot-1"

    def tearDown(self):
        self.tmp.cleanup()

    def make(self):
        return BootState(self.path, "/nonexistent", reader=lambda: self.boot)

    def test_fresh_boot_is_armed(self):
        state = self.make()
        self.assertEqual(state.boot_id, "boot-1")
        self.assertFalse(state.retired)
        with open(self.path, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["boot_id"], "boot-1")
        self.assertFalse(doc["retired"])

    def test_retire_persists_within_the_same_boot(self):
        state = self.make()
        self.assertTrue(state.retire())
        self.assertFalse(state.retire())          # already retired: no change
        again = self.make()                        # controller restarted, same boot
        self.assertTrue(again.retired)
        self.assertEqual(again.boot_id, "boot-1")

    def test_new_boot_rearms(self):
        state = self.make()
        state.retire()
        self.boot = "boot-2"
        again = self.make()
        self.assertEqual(again.boot_id, "boot-2")
        self.assertFalse(again.retired)

    def test_sync_detects_a_new_boot(self):
        state = self.make()
        state.retire()
        self.assertFalse(state.sync())
        self.assertTrue(state.retired)
        self.boot = "boot-2"
        self.assertTrue(state.sync())
        self.assertFalse(state.retired)
        again = self.make()
        self.assertEqual(again.boot_id, "boot-2")
        self.assertFalse(again.retired)

    def test_unknown_boot_never_serves_from_a_stale_latch(self):
        # An unreadable boot id cannot prove it is the same boot: start armed.
        self.boot = "unknown"
        state = self.make()
        self.assertFalse(state.retired)
        state.retire()
        again = self.make()
        self.assertFalse(again.retired)

    def test_corrupt_file_is_ignored(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        state = self.make()
        self.assertFalse(state.retired)
        self.assertEqual(state.boot_id, "boot-1")


if __name__ == "__main__":
    unittest.main()
