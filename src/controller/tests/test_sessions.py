"""Session detection: busctl JSON, the loginctl text fallback, and presence.

Every parser is fed synthetic input and every subprocess is stubbed, so these tests never
touch the real machine and never depend on who is logged in on the host running them.

The predicate's one rule: a session that EXISTS with a seat is a human, whatever state it
is in - active, idle, locked, or suspended in sleep. Only a logout is absence. The tests
that matter here pin that the answer comes from the session LIST alone, never from a
LockedHint or IdleHint probe - reading a locked (hence sleeping) session as "gone" is the
incident this file was rewritten for.
"""
import subprocess
import unittest
from types import SimpleNamespace

from ctrl.config import Config
from ctrl.sessions import (human_session_present, parse_busctl_json,
                           parse_loginctl_text)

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


class HumanSessionPresentTests(unittest.TestCase):
    """A seated session is a human in every state; only a logout is absence.

    The incident: an owner sat at a GNOME session that locked on idle and then
    suspended. The old predicate asked loginctl for each session's LockedHint and read
    a locked - hence a sleeping - session as ABSENT, so it cleared the hold, let the
    engine take the GPU, and armed the idle power-off under him. A session that is
    idle, locked or suspended is STILL LISTED by logind, so the list alone answers it.
    """

    def setUp(self):
        self.cfg = Config.load({"NON_HUMAN_USERS": "llm,gdm"})

    def _probe(self, stdout, returncode=0):
        """Run the predicate against a fixed session table; return (answer, commands)."""
        commands = []

        def runner(cmd, timeout=10):
            commands.append(cmd)
            return _result(returncode, stdout)

        return human_session_present(self.cfg, runner=runner), commands

    def _assert_no_state_probe(self, commands):
        # The regression this file exists for: the answer must come from the session
        # LIST alone. A LockedHint or IdleHint probe is exactly how a locked or
        # sleeping session got read as absent.
        flat = [token for cmd in commands for token in cmd]
        for token in ("show-session", "LockedHint", "IdleHint"):
            self.assertNotIn(token, flat, commands)

    # --- the four states of one seated session ----------------------------------

    def test_an_active_session_is_a_human(self):
        present, cmds = self._probe(BUSCTL_HUMAN)
        self.assertTrue(present)
        self._assert_no_state_probe(cmds)

    def test_an_idle_session_is_a_human(self):
        # Idleness is not absence. An idle-but-awake session was never the bug, and
        # it is pinned so nothing regresses into reading IdleHint as "gone".
        present, cmds = self._probe(BUSCTL_HUMAN)
        self.assertTrue(present)
        self._assert_no_state_probe(cmds)

    def test_a_locked_session_is_a_human(self):
        # A locked screen is still its owner's: the GPU stays his, the engine stays
        # parked, and the machine is never powered off under it.
        present, cmds = self._probe(BUSCTL_HUMAN)
        self.assertTrue(present)
        self._assert_no_state_probe(cmds)

    def test_a_suspended_session_is_a_human(self):
        # A suspended session is still LISTED by logind, so it is still a session. A
        # sleep is the desktop's call, not an abandonment: cadger holds, and decides
        # nothing. This is the state the incident died in.
        present, cmds = self._probe(BUSCTL_HUMAN)
        self.assertTrue(present)
        self._assert_no_state_probe(cmds)

    def test_no_session_lets_the_engine_run(self):
        present, _ = self._probe(BUSCTL_ONLY_NON_HUMAN)
        self.assertFalse(present)

    # --- routing and the never-cut-under-someone rule ---------------------------

    def test_busctl_success_path(self):
        present, cmds = self._probe(BUSCTL_HUMAN)
        self.assertTrue(present)
        self.assertEqual([c[0] for c in cmds], ["busctl"])   # fallback not used

    def test_falls_back_to_loginctl_when_busctl_fails(self):
        calls = []

        def runner(cmd, timeout=10):
            calls.append(cmd[0])
            if cmd[0] == "busctl":
                return _result(1, stderr="no bus")
            return _result(0, LOGINCTL_HUMAN)

        self.assertTrue(human_session_present(self.cfg, runner=runner))
        self.assertEqual(calls, ["busctl", "loginctl"])

    def test_falls_back_when_busctl_raises(self):
        calls = []

        def runner(cmd, timeout=10):
            calls.append(cmd[0])
            if cmd[0] == "busctl":
                raise FileNotFoundError("busctl missing")
            return _result(0, LOGINCTL_ONLY_NON_HUMAN)

        self.assertFalse(human_session_present(self.cfg, runner=runner))
        self.assertEqual(calls, ["busctl", "loginctl"])

    def test_a_failed_enumeration_assumes_a_human(self):
        """An unreadable session table is NOT "nobody at the keyboard".

        The enumeration deserves the same answer the lock probe once took: assuming
        "nobody" here clears the stop flag and can power the machine off while a human
        is sitting at it. This test used to pin the unsafe answer.
        """
        def runner(cmd, timeout=10):
            raise subprocess.SubprocessError("boom")

        self.assertTrue(human_session_present(self.cfg, runner=runner))


if __name__ == "__main__":
    unittest.main()
