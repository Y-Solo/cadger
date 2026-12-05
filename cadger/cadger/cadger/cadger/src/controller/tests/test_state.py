"""The stop / try flags and the busy/free state they drive."""
import os
import stat
import tempfile
import unittest

from ctrl.state import State


class StateTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cadger-state-")
        self.state = State(os.path.join(self.dir, "stop"),
                           os.path.join(self.dir, "try"))

    def test_free_when_no_flag(self):
        self.assertEqual(self.state.llm_state(), "free")

    def test_busy_when_stop_flag_present(self):
        self.state.ensure_stop()
        self.assertEqual(self.state.llm_state(), "busy")

    def test_busy_when_try_flag_present(self):
        with open(os.path.join(self.dir, "try"), "w", encoding="utf-8"):
            pass
        self.assertEqual(self.state.llm_state(), "busy")

    def test_ensure_stop_reports_only_real_creations(self):
        self.assertTrue(self.state.ensure_stop())
        self.assertFalse(self.state.ensure_stop())   # already there

    def test_clear_stop_reports_only_real_removals(self):
        self.assertFalse(self.state.clear_stop())    # nothing to remove
        self.state.ensure_stop()
        self.assertTrue(self.state.clear_stop())
        self.assertEqual(self.state.llm_state(), "free")

    def test_stop_flag_mode_is_group_writable(self):
        self.state.ensure_stop()
        mode = stat.S_IMODE(os.stat(os.path.join(self.dir, "stop")).st_mode)
        self.assertEqual(mode, 0o664)

    def test_clear_all_removes_both_flags(self):
        self.state.ensure_stop()
        with open(os.path.join(self.dir, "try"), "w", encoding="utf-8"):
            pass
        self.state.clear_all()
        self.assertEqual(self.state.llm_state(), "free")


if __name__ == "__main__":
    unittest.main()
