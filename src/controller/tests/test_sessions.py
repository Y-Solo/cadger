import json
import types
import unittest

from ctrl.config import Config
from ctrl.sessions import (human_session_present, parse_busctl_json, parse_loginctl_text)

CFG = Config.load({})


def _res(stdout="", rc=0):
    return types.SimpleNamespace(returncode=rc, stdout=stdout, stderr="")


class SessionsTests(unittest.TestCase):
    def test_busctl_keeps_only_seated_non_greeter_sessions(self):
        doc = {"type": "a(susso)", "data": [[
            ["c1", 1000, "alice", "seat0", "/org/freedesktop/login1/session/c1"],
            ["c2", 42, "gdm", "seat0", "/org/freedesktop/login1/session/c2"],
            ["c3", 43, "gdm-greeter", "seat0", "/org/freedesktop/login1/session/c3"],
            ["c4", 1000, "alice", "-", "/org/freedesktop/login1/session/c4"],
            ["c5", 1000, "alice", "", "/org/freedesktop/login1/session/c5"],
            ["c6", 1001, "bob", "seat1", "/org/freedesktop/login1/session/c6"],
        ]]}
        self.assertEqual(parse_busctl_json(json.dumps(doc)), ["c1", "c6"])

    def test_busctl_tolerates_a_flat_array(self):
        doc = {"data": [["c1", 1000, "alice", "seat0", "/x"]]}
        self.assertEqual(parse_busctl_json(json.dumps(doc)), ["c1"])

    def test_loginctl_fallback_parsing(self):
        text = (" 2 1000 alice seat0 900 class user tty2 - -\n"
                " 3 42 gdm seat0 800 class greeter tty1 - -\n"
                " 4 1000 alice - 700 class user pts/0 - -\n")
        self.assertEqual(parse_loginctl_text(text), ["2"])

    def test_busctl_answer_wins(self):
        doc = {"data": [[["c1", 1000, "alice", "seat0", "/x"]]]}
        calls = []

        def runner(cmd):
            calls.append(cmd[0])
            return _res(json.dumps(doc))

        self.assertTrue(human_session_present(CFG, runner=runner))
        self.assertEqual(calls, ["busctl"])

    def test_empty_table_is_no_human(self):
        doc = {"data": [[]]}
        self.assertFalse(human_session_present(CFG, runner=lambda cmd: _res(json.dumps(doc))))

    def test_falls_back_to_loginctl(self):
        def runner(cmd):
            if cmd[0] == "busctl":
                return _res("", rc=1)
            return _res(" 7 1000 alice seat0 900 class user tty2 - -\n")
        self.assertTrue(human_session_present(CFG, runner=runner))

    def test_unreadable_table_counts_as_human(self):
        def bad(cmd):
            raise OSError("no bus")
        self.assertTrue(human_session_present(CFG, runner=bad))
        self.assertTrue(human_session_present(CFG, runner=lambda cmd: _res("", rc=1)))
        # locked/suspended sessions are still listed with a seat: human in every state
        doc = {"data": [[["c1", 1000, "alice", "seat0", "/x"]]]}
        self.assertTrue(human_session_present(CFG, runner=lambda cmd: _res(json.dumps(doc))))


if __name__ == "__main__":
    unittest.main()
