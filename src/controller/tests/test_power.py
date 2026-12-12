"""The power backend, the backoff, and the promise that 'log' executes nothing."""
import io
import unittest

from ctrl.power import PowerManager, SleepInhibitor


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


class _Child:
    """A stub `systemd-inhibit` child: alive until something kills it."""

    def __init__(self, rc=None, stderr=b""):
        self.pid = 4242
        self.returncode = rc
        self.stderr = io.BytesIO(stderr)
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        if self.returncode is None:
            self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode


class SleepInhibitorTests(unittest.TestCase):
    """The machine must not suspend while the engine serves - and must still power off.

    The machine serves with nobody logged in, so the only thing on its display is the login
    screen, whose own power daemon suspends after 15 idle minutes. A resume is what killed
    that screen on a real machine (26,445 aborted frames against 196 memory errors, and one
    suspend deadlocked in nvidia_resume needing a hard power-off). cadger cannot fix a driver,
    but it can refuse to let the machine nap while it holds the GPU.
    """

    def setUp(self):
        self.spawned = []

    def _spawner(self, child=None):
        def spawn(cmd, **kwargs):
            self.spawned.append(cmd)
            return child if child is not None else _Child()
        return spawn

    def test_serving_holds_the_machine_awake(self):
        inh = SleepInhibitor(spawn=self._spawner())
        inh.keep_awake(True)
        self.assertEqual(len(self.spawned), 1, "one child was started")
        self.assertEqual(self.spawned[0][0], "systemd-inhibit")
        self.assertTrue(inh.held())

    def test_it_inhibits_sleep_and_never_shutdown(self):
        # `shutdown` would block cadger's OWN idle power-off - the other half of the product.
        inh = SleepInhibitor(spawn=self._spawner())
        inh.keep_awake(True)
        self.assertIn("--what=sleep", self.spawned[0])
        self.assertNotIn("shutdown", " ".join(self.spawned[0]))

    def test_asking_twice_holds_one_lock_not_a_pile(self):
        inh = SleepInhibitor(spawn=self._spawner())
        inh.keep_awake(True)
        inh.keep_awake(True)
        self.assertEqual(len(self.spawned), 1)

    def test_a_human_arriving_lets_go(self):
        child = _Child()
        inh = SleepInhibitor(spawn=self._spawner(child))
        inh.keep_awake(True)
        inh.keep_awake(False)
        self.assertTrue(child.terminated, "the child was killed: the lock goes with it")
        self.assertFalse(inh.held())

    def test_releasing_when_nothing_is_held_is_quiet(self):
        inh = SleepInhibitor(spawn=self._spawner())
        inh.release()
        inh.keep_awake(False)
        self.assertEqual(self.spawned, [], "nothing is spawned to release nothing")

    def test_a_missing_tool_is_said_once_and_not_spawned_in_a_loop(self):
        calls = []

        def spawn(cmd, **kwargs):
            calls.append(cmd)
            raise FileNotFoundError(2, "No such file or directory", cmd[0])

        inh = SleepInhibitor(spawn=spawn)
        with self.assertLogs("ctrl.power", level="WARNING") as said:
            inh.keep_awake(True)
            inh.keep_awake(True)
            inh.keep_awake(True)
        self.assertEqual(len(calls), 1, "tried once")
        self.assertEqual(len([m for m in said.output if "cannot hold" in m]), 1, "and said once")
        self.assertFalse(inh.held())

    def test_a_refused_inhibitor_is_reported_with_its_reason(self):
        # logind refusing (a policy) makes systemd-inhibit exit with the reason. The machine
        # is then NOT protected, and that has to be visible rather than assumed.
        dead = _Child(rc=1, stderr=b"Failed to inhibit: Access denied\n")
        inh = SleepInhibitor(spawn=self._spawner(dead))
        with self.assertLogs("ctrl.power", level="WARNING") as said:
            inh.keep_awake(True)     # starts it
            inh.keep_awake(True)     # notices the death and says why
        text = "\n".join(said.output)
        self.assertIn("rc=1", text)
        self.assertIn("Access denied", text)

    def test_a_refusal_is_not_a_log_storm(self):
        dead = _Child(rc=1, stderr=b"Access denied\n")
        starts = []

        def spawn(cmd, **kwargs):
            starts.append(cmd)
            return dead

        inh = SleepInhibitor(spawn=spawn)
        with self.assertLogs("ctrl.power", level="WARNING") as said:
            for _ in range(5):
                inh.keep_awake(True)
        self.assertEqual(len(starts), 1, "one attempt per serving cycle, not one per poll")
        self.assertEqual(len([m for m in said.output if "sleep inhibitor exited" in m]), 1,
                         "and the same refusal is reported once")

    def test_the_next_serving_cycle_tries_again(self):
        # A parked engine ends the cycle (a human is here), so the next request gets one fresh
        # attempt: a refusal that was really a hiccup heals then, and never mid-cycle.
        dead = _Child(rc=1, stderr=b"Access denied\n")
        starts = []

        def spawn(cmd, **kwargs):
            starts.append(cmd)
            return dead

        inh = SleepInhibitor(spawn=spawn)
        inh.keep_awake(True)          # attempt 1: refused
        inh.keep_awake(True)          # still the same cycle: no second attempt
        self.assertEqual(len(starts), 1)
        inh.keep_awake(False)         # a human arrives: the cycle ends
        inh.keep_awake(True)          # the next serving cycle: one more attempt
        self.assertEqual(len(starts), 2)


if __name__ == "__main__":
    unittest.main()
