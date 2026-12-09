"""The power backend, the backoff, and the promise that 'log' executes nothing."""
import unittest
from unittest import mock

from ctrl.power import PowerManager


class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class _Result:
    def __init__(self, rc, stderr=""):
        self.returncode = rc
        self.stderr = stderr
        self.stdout = ""


class LogBackendTests(unittest.TestCase):
    def test_log_backend_executes_nothing(self):
        # If it ever shells out, this blows up: proves 'log' is inert. The runner is
        # INJECTED on purpose - patching subprocess.run cannot intercept it, because
        # PowerManager binds runner=subprocess.run as a default argument at definition
        # time, so the mock was never the object the code called and this test passed
        # even with the branch shelling out.
        def boom(*args, **kwargs):
            raise AssertionError("ran a command")

        self.assertTrue(PowerManager("log", runner=boom).perform())

    def test_log_backend_reports_success_and_does_not_retry(self):
        pm = PowerManager("log")
        self.assertTrue(pm.perform())    # first attempt: logged, "succeeded"
        self.assertFalse(pm.perform())   # second call: nothing left to do

    def test_none_backend_is_disabled(self):
        pm = PowerManager("none")
        self.assertFalse(pm.enabled)
        self.assertFalse(pm.due())
        self.assertFalse(pm.perform())

    def test_unknown_backend_rejected(self):
        with self.assertRaises(ValueError):
            PowerManager("warp")


class BackendCommandTests(unittest.TestCase):
    def test_busctl_backend_runs_the_dbus_action(self):
        seen = []

        def runner(cmd, capture_output=True, text=True, timeout=None):
            seen.append(cmd)
            return _Result(0)

        pm = PowerManager("busctl", runner=runner)
        self.assertTrue(pm.perform())
        self.assertEqual(seen[0][:2], ["busctl", "call"])
        self.assertIn("PowerOff", seen[0])

    def test_systemctl_backend_runs_systemctl(self):
        seen = []

        def runner(cmd, capture_output=True, text=True, timeout=None):
            seen.append(cmd)
            return _Result(0)

        pm = PowerManager("systemctl", runner=runner)
        self.assertTrue(pm.perform())
        self.assertEqual(seen[0], ["systemctl", "poweroff"])

    def test_auto_backend_falls_back_to_systemctl(self):
        seen = []

        def runner(cmd, capture_output=True, text=True, timeout=None):
            seen.append(cmd[0])
            return _Result(1 if cmd[0] == "busctl" else 0)

        pm = PowerManager("auto", runner=runner)
        self.assertTrue(pm.perform())
        self.assertEqual(seen, ["busctl", "systemctl"])


class BackoffTests(unittest.TestCase):
    def test_failure_spaces_out_attempts(self):
        clock = _Clock()
        attempts = []

        def runner(cmd, capture_output=True, text=True, timeout=None):
            attempts.append(cmd)
            return _Result(1, stderr="denied")

        pm = PowerManager("systemctl", now=clock, runner=runner)
        self.assertFalse(pm.perform())          # attempt 1 fails
        self.assertEqual(len(attempts), 1)
        self.assertFalse(pm.due())              # right after: must wait
        self.assertFalse(pm.perform())          # ignored, no second attempt
        self.assertEqual(len(attempts), 1)

        clock.t = 5.0                            # after the first delay
        self.assertTrue(pm.due())
        self.assertFalse(pm.perform())          # attempt 2 fails
        self.assertEqual(len(attempts), 2)

        clock.t = 5.0 + 9.0                      # 10s not yet elapsed
        self.assertFalse(pm.due())
        clock.t = 5.0 + 10.0
        self.assertTrue(pm.due())

    def test_success_stops_retrying(self):
        clock = _Clock()

        def runner(cmd, capture_output=True, text=True, timeout=None):
            return _Result(0)

        pm = PowerManager("systemctl", now=clock, runner=runner)
        self.assertTrue(pm.perform())
        clock.t = 1_000_000.0
        self.assertFalse(pm.due())     # a success settles the timer: no retry
        self.assertFalse(pm.perform())


if __name__ == "__main__":
    unittest.main()
