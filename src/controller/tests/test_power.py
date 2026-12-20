import types
import unittest

from ctrl.power import PowerManager, SleepInhibitor


class _Res:
    def __init__(self, rc=0, stderr=""):
        self.returncode = rc
        self.stdout = ""
        self.stderr = stderr


class PowerTests(unittest.TestCase):
    def test_none_backend_is_disabled_and_never_due(self):
        p = PowerManager("none", inhibitor=_NoInhibitor())
        self.assertFalse(p.enabled)
        self.assertFalse(p.due())
        self.assertFalse(p.perform())

    def test_log_backend_records_itself(self):
        p = PowerManager("log", inhibitor=_NoInhibitor())
        self.assertTrue(p.due())
        self.assertTrue(p.perform())
        self.assertFalse(p.due())

    def test_backoff_on_failure(self):
        now = [100.0]
        calls = []

        def runner(cmd, **kwargs):
            calls.append(cmd)
            return _Res(1, "denied")

        p = PowerManager("busctl", now=lambda: now[0], runner=runner, inhibitor=_NoInhibitor())
        self.assertFalse(p.perform())
        self.assertEqual(len(calls), 1)
        self.assertFalse(p.due())
        now[0] += 5
        self.assertTrue(p.due())
        self.assertFalse(p.perform())
        now[0] += 9
        self.assertFalse(p.due())
        now[0] += 1
        self.assertTrue(p.due())
        self.assertEqual(calls[0][:5], ["busctl", "call", "org.freedesktop.login1",
                                        "/org/freedesktop/login1",
                                        "org.freedesktop.login1.Manager"])

    def test_auto_falls_back_to_systemctl(self):
        calls = []

        def runner(cmd, **kwargs):
            calls.append(cmd)
            return _Res(0 if cmd[0] == "systemctl" else 1)

        p = PowerManager("auto", runner=runner, inhibitor=_NoInhibitor())
        self.assertTrue(p.perform())
        self.assertEqual([c[0] for c in calls], ["busctl", "systemctl"])

    def test_unknown_backend_rejected(self):
        with self.assertRaises(ValueError):
            PowerManager("magic")

    def test_sleep_inhibitor_holds_and_releases(self):
        spawned = []

        class Child:
            pid = 42

            def __init__(self):
                self.terminated = False
                self.returncode = None

            def poll(self):
                return None

            def terminate(self):
                self.terminated = True

            def wait(self, timeout=None):
                return 0

        def spawn(cmd, **kwargs):
            child = Child()
            spawned.append((cmd, child))
            return child

        inh = SleepInhibitor(spawn=spawn)
        self.assertFalse(inh.held())
        inh.keep_awake(True)
        self.assertTrue(inh.held())
        inh.keep_awake(True)                 # idempotent: no second spawn
        self.assertEqual(len(spawned), 1)
        cmd = spawned[0][0]
        self.assertEqual(cmd[:3], ["systemd-inhibit", "--what=sleep", "--mode=block"])
        inh.keep_awake(False)
        self.assertFalse(inh.held())
        self.assertTrue(spawned[0][1].terminated)

    def test_sleep_inhibitor_gives_up_once_when_missing(self):
        calls = []

        def spawn(cmd, **kwargs):
            calls.append(cmd)
            raise FileNotFoundError(cmd[0])

        inh = SleepInhibitor(spawn=spawn)
        inh.keep_awake(True)
        inh.keep_awake(True)
        self.assertEqual(len(calls), 1)      # one attempt per serving cycle
        inh.keep_awake(False)
        inh.keep_awake(True)
        self.assertEqual(len(calls), 2)      # fresh cycle after release


class _NoInhibitor:
    def keep_awake(self, wanted):
        self.wanted = wanted


if __name__ == "__main__":
    unittest.main()
