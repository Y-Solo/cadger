"""The stop / hold flags and the busy/free state they drive."""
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

    def test_a_hold_does_not_make_the_llm_busy(self):
        # Only the stop flag says the LLM will not answer. A hold says the opposite - a
        # caller asked for the engine and is waiting - so reporting "busy" here would 503
        # the very caller who asked.
        self.state.ensure_hold()
        self.assertEqual(self.state.llm_state(), "free")

    def test_hold_requested_reports_the_flag(self):
        self.assertFalse(self.state.hold_requested())
        self.assertTrue(self.state.ensure_hold())
        self.assertTrue(self.state.hold_requested())

    def test_ensure_hold_reports_only_real_creations(self):
        self.assertTrue(self.state.ensure_hold())
        self.assertFalse(self.state.ensure_hold())   # already there

    def test_clear_hold_reports_only_real_removals(self):
        self.assertFalse(self.state.clear_hold())    # nothing to remove
        self.state.ensure_hold()
        self.assertTrue(self.state.clear_hold())
        self.assertFalse(self.state.hold_requested())

    def test_hold_flag_mode_is_group_writable(self):
        # 'cadger try' raises it from the human's shell, without root: group write is what
        # makes that possible, the same reason the stop flag has it.
        self.state.ensure_hold()
        mode = stat.S_IMODE(os.stat(os.path.join(self.dir, "try")).st_mode)
        self.assertEqual(mode, 0o664)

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
        self.state.ensure_hold()
        self.state.clear_all()
        self.assertEqual(self.state.llm_state(), "free")
        self.assertFalse(self.state.hold_requested())


if __name__ == "__main__":
    unittest.main()
