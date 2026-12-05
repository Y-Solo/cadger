"""Session detection: busctl JSON and the loginctl text fallback.

Every parser is fed synthetic input, so these tests never touch the real machine
and never depend on who is logged in on the host running them.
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
    def test_human_with_seat_detected(self):
        self.assertTrue(parse_busctl_json(BUSCTL_HUMAN, frozenset({"llm"})))

    def test_no_seat_means_not_human(self):
        self.assertFalse(parse_busctl_json(BUSCTL_ONLY_NON_HUMAN, frozenset({"llm"})))

    def test_gdm_is_not_human(self):
        self.assertFalse(parse_busctl_json(BUSCTL_GDM, frozenset({"llm"})))

    def test_empty_array(self):
        self.assertFalse(parse_busctl_json('{"type":"a(susso)","data":[[]]}',
                                           frozenset()))

    def test_flat_variant_also_parses(self):
        # Defensive: a busctl that stops wrapping in the extra level.
        flat = ('{"type":"a(susso)","data":[['
                '"4",1000,"bob","seat0","/o"]]}')
        self.assertTrue(parse_busctl_json(flat, frozenset()))


class LoginctlTextTests(unittest.TestCase):
    def test_human_with_seat_detected(self):
        self.assertTrue(parse_loginctl_text(LOGINCTL_HUMAN, frozenset({"llm", "gdm"})))

    def test_no_seat_means_not_human(self):
        self.assertFalse(parse_loginctl_text(LOGINCTL_ONLY_NON_HUMAN,
                                             frozenset({"llm"})))

    def test_gdm_column_detected_as_non_human(self):
        text = "9 1002 gdm seat0 1234 user tty1 no -\n"
        self.assertFalse(parse_loginctl_text(text, frozenset()))

    def test_short_lines_ignored(self):
        self.assertFalse(parse_loginctl_text("x y\n\n", frozenset()))


class _Result(SimpleNamespace):
    pass


def _result(returncode, stdout="", stderr=""):
    return _Result(returncode=returncode, stdout=stdout, stderr=stderr)


class HumanSessionPresentTests(unittest.TestCase):
    """Exercises the busctl-then-loginctl routing without touching the host."""

    def setUp(self):
        self.cfg = Config.load({"NON_HUMAN_USERS": "llm,gdm"})

    def test_busctl_success_path(self):
        calls = []

        def runner(cmd, timeout=10):
            calls.append(cmd[0])
            return _result(0, BUSCTL_HUMAN)

        self.assertTrue(human_session_present(self.cfg, runner=runner))
        self.assertEqual(calls, ["busctl"])   # fallback not used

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

    def test_both_failing_reports_no_human(self):
        def runner(cmd, timeout=10):
            raise subprocess.SubprocessError("boom")

        self.assertFalse(human_session_present(self.cfg, runner=runner))


if __name__ == "__main__":
    unittest.main()
