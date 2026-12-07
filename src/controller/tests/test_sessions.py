"""Session detection: busctl JSON, the loginctl text fallback, and the lock state.

Every parser is fed synthetic input and every subprocess is stubbed, so these tests never
touch the real machine and never depend on who is logged in on the host running them. The
`locked` probe in particular must be injected: its default reads the REAL session table, and
a test that quietly asked the host whether the person running it had locked their screen
would be both slow and meaningless.
"""
import subprocess
import unittest
from types import SimpleNamespace

from ctrl.config import Config
from ctrl.sessions import (human_session_present, parse_busctl_json,
                           parse_loginctl_text, session_is_locked)

# The exact shape busctl --json=short returns for a(susso): data wraps the array
# of structs, each struct being [id, uid, user, seat, object_path].
BUSCTL_HUMAN = (
    '{"type":"a(susso)","data":[[' 
    '["4",1000,"yannismichalet","seat0","/org/freedesktop/login1/session/_34"],'
    '["2",1001,"llm","","/org/freedesktop/login1/session/_32"],'
    '["1",1000,"yannismichalet","","/org/freedesktop/login1/session/_31"]]]}'
)
BUSCTL_ONLY_NON_HUMAN = (
    '{"type":"a(susso)","data":[[' 
    '["2",1001,"llm","","/org/freedesktop/login1/session/_32"],'
    '["1",1000,"yannismichalet","","/org/freedesktop/login1/session/_31"]]]}'
)  # every session has no seat -> nobody in front of the screen
BUSCTL_GDM = (
    '{"type":"a(susso)","data":[[' 
    '["3",1002,"gdm","seat0","/org/freedesktop/login1/session/_33"]]]}'
)

LOGINCTL_HUMAN = (
    "1 1000 yannismichalet -     1332 manager -    no -\n"
    "2 1001 llm            -     1333 manager -    no -\n"
    "4 1000 yannismichalet seat0 3848 user    tty2 no -\n"
)
LOGINCTL_ONLY_NON_HUMAN = (
    "1 1000 yannismichalet -     1332 manager -    no -\n"
    "2 1001 llm            -     1333 manager -    no -\n"
)


class BusctlJsonTests(unittest.TestCase):
    def test_human_with_seat_is_a_candidate(self):
        self.assertEqual(["4"], parse_busctl_json(BUSCTL_HUMAN, frozenset({"llm"})))

    def test_no_seat_is_not_a_candidate(self):
        self.assertEqual([], parse_busctl_json(BUSCTL_ONLY_NON_HUMAN, frozenset({"llm"})))

    def test_gdm_is_not_a_candidate(self):
        self.assertEqual([], parse_busctl_json(BUSCTL_GDM, frozenset({"llm"})))

    def test_empty_array(self):
        self.assertEqual([], parse_busctl_json('{"type":"a(susso)","data":[[]]}', frozenset()))

    def test_flat_variant_also_parses(self):
        # Defensive: a busctl that stops wrapping in the extra level.
        flat = ('{"type":"a(susso)","data":[[' '"4",1000,"bob","seat0","/o"]]}')
        self.assertEqual(["4"], parse_busctl_json(flat, frozenset()))


class LoginctlTextTests(unittest.TestCase):
    def test_human_with_seat_is_a_candidate(self):
        self.assertEqual(["4"], parse_loginctl_text(LOGINCTL_HUMAN, frozenset({"llm", "gdm"})))

    def test_no_seat_is_not_a_candidate(self):
        self.assertEqual([], parse_loginctl_text(LOGINCTL_ONLY_NON_HUMAN, frozenset({"llm"})))

    def test_gdm_column_is_not_a_candidate(self):
        self.assertEqual([], parse_loginctl_text("9 1002 gdm seat0 1234 user tty1 no -\n",
                                                 frozenset()))

    def test_short_lines_ignored(self):
        self.assertEqual([], parse_loginctl_text("x y\n\n", frozenset()))


class _Result(SimpleNamespace):
    pass


def _result(returncode, stdout="", stderr=""):
    return _Result(returncode=returncode, stdout=stdout, stderr=stderr)


def unlocked(session_id, runner):
    return False


def locked(session_id, runner):
    return True


def unknown(session_id, runner):
    return None


class SessionIsLockedTests(unittest.TestCase):
    """LockedHint: the field that decides whether anyone is really there."""

    def _runner(self, returncode=0, stdout="", stderr=""):
        return lambda cmd, timeout=10: _result(returncode, stdout, stderr)

    def test_yes_means_locked(self):
        self.assertTrue(session_is_locked("4", self._runner(0, "LockedHint=yes\n")))

    def test_no_means_unlocked(self):
        self.assertFalse(session_is_locked("4", self._runner(0, "LockedHint=no\n")))

    def test_a_failed_read_is_none_not_a_guess(self):
        self.assertIsNone(session_is_locked("4", self._runner(1, stderr="nope")))

    def test_an_unexpected_reply_is_none(self):
        self.assertIsNone(session_is_locked("4", self._runner(0, "SomethingElse=1\n")))

    def test_an_exception_is_none(self):
        def boom(cmd, timeout=10):
            raise OSError("no loginctl")
        self.assertIsNone(session_is_locked("4", boom))


class HumanSessionPresentTests(unittest.TestCase):
    """Exercises the busctl-then-loginctl routing without touching the host."""

    def setUp(self):
        self.cfg = Config.load({"NON_HUMAN_USERS": "llm,gdm"})

    def test_busctl_success_path(self):
        calls = []

        def runner(cmd, timeout=10):
            calls.append(cmd[0])
            return _result(0, BUSCTL_HUMAN)

        self.assertTrue(human_session_present(self.cfg, runner=runner, locked=unlocked))
        self.assertEqual(calls, ["busctl"])   # fallback not used

    def test_falls_back_to_loginctl_when_busctl_fails(self):
        calls = []

        def runner(cmd, timeout=10):
            calls.append(cmd[0])
            if cmd[0] == "busctl":
                return _result(1, stderr="no bus")
            return _result(0, LOGINCTL_HUMAN)

        self.assertTrue(human_session_present(self.cfg, runner=runner, locked=unlocked))
        self.assertEqual(calls, ["busctl", "loginctl"])

    def test_falls_back_when_busctl_raises(self):
        calls = []

        def runner(cmd, timeout=10):
            calls.append(cmd[0])
            if cmd[0] == "busctl":
                raise FileNotFoundError("busctl missing")
            return _result(0, LOGINCTL_ONLY_NON_HUMAN)

        self.assertFalse(human_session_present(self.cfg, runner=runner, locked=unlocked))
        self.assertEqual(calls, ["busctl", "loginctl"])

    def test_a_failed_enumeration_assumes_a_human(self):
        """An unreadable session table is NOT "nobody at the keyboard".

        The module's own rule, one function above: an unreadable LOCK state counts as
        a human, so that a failed read never cuts the engine under someone. The
        enumeration deserves the same answer - assuming "nobody" here clears the stop
        flag and can power the machine off while a human is sitting at it. This test
        used to pin the unsafe answer.
        """
        def runner(cmd, timeout=10):
            raise subprocess.SubprocessError("boom")

        self.assertTrue(human_session_present(self.cfg, runner=runner, locked=unlocked))

    # --- the fix this file was rewritten for ------------------------------------

    def test_a_locked_screen_is_not_a_human(self):
        # The premise of this machine: it lends its GPU while its owner is away. A locked
        # session counted as "someone is here" stopped the engine on a PC nobody was using,
        # and its owner found it unreachable from the LAN with a locked screen in front.
        def runner(cmd, timeout=10):
            return _result(0, BUSCTL_HUMAN)

        self.assertFalse(human_session_present(self.cfg, runner=runner, locked=locked))

    def test_one_unlocked_session_among_locked_ones_is_a_human(self):
        seen = []

        def runner(cmd, timeout=10):
            return _result(0, BUSCTL_HUMAN)

        def only_four_unlocked(session_id, runner):
            seen.append(session_id)
            return session_id != "4"

        self.assertTrue(human_session_present(self.cfg, runner=runner,
                                              locked=only_four_unlocked))
        self.assertIn("4", seen)

    def test_an_unknown_lock_state_counts_as_a_human(self):
        # A failed read must never cut the engine under someone's hands. Wrong in this
        # direction costs a pause; wrong in the other direction costs someone their GPU.
        def runner(cmd, timeout=10):
            return _result(0, BUSCTL_HUMAN)

        self.assertTrue(human_session_present(self.cfg, runner=runner, locked=unknown))

    def test_a_locked_session_is_not_a_human_on_the_loginctl_path_too(self):
        def runner(cmd, timeout=10):
            if cmd[0] == "busctl":
                return _result(1, stderr="no bus")
            return _result(0, LOGINCTL_HUMAN)

        self.assertFalse(human_session_present(self.cfg, runner=runner, locked=locked))


if __name__ == "__main__":
    unittest.main()
