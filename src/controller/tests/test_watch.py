import threading
import unittest

from ctrl.context import IdleClock
from ctrl.controller import engine_listening


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class WatchTests(unittest.TestCase):
    def test_idle_clock_counts_from_the_last_end(self):
        clock = FakeClock()
        idle = IdleClock(now=clock)
        clock.t = 10
        idle.touch()
        clock.t = 15
        self.assertEqual(idle.idle_seconds(), 5)
        idle.begin()
        self.assertEqual(idle.inflight(), 1)
        clock.t = 100
        idle.end()
        self.assertEqual(idle.inflight(), 0)
        self.assertEqual(idle.idle_seconds(), 0)
        clock.t = 103
        self.assertEqual(idle.idle_seconds(), 3)

    def test_engine_listening_asks_for_an_answer(self):
        import types
        cfg = types.SimpleNamespace(llm_host="127.0.0.1", llm_port=8080)
        reply = [True]

        def opener(url, timeout):
            self.assertEqual(url, "http://127.0.0.1:8080/v1/models")
            self.assertTrue(timeout > 0)
            return reply[0]

        self.assertTrue(engine_listening(cfg, opener=opener))
        reply[0] = False
        self.assertFalse(engine_listening(cfg, opener=opener))

    def test_system_host_unit_active_states(self):
        import types
        from ctrl.config import Config
        from ctrl.host import SystemHost

        states = {"active": "active", "deactivating": "deactivating", "activating": "activating",
                  "reloading": "reloading", "inactive": "inactive", "failed": "failed"}

        def runner(cmd, **kwargs):
            unit = cmd[-1]
            return types.SimpleNamespace(returncode=0 if states[unit] in ("active",) else 3,
                                         stdout=states[unit] + "\n", stderr="")

        host = SystemHost(Config.load({}), runner=runner)
        for unit in ("active", "activating", "reloading", "deactivating"):
            self.assertTrue(host.unit_active(unit), unit)
        for unit in ("inactive", "failed"):
            self.assertFalse(host.unit_active(unit), unit)

    def test_watch_loop_calls_tick_until_stopped(self):
        from ctrl import watch

        class FakeController:
            def __init__(self):
                self.ticks = 0

            def tick(self):
                self.ticks += 1
                if self.ticks == 2:
                    stop.set()
                if self.ticks == 1:
                    raise RuntimeError("boom")   # the loop must survive a failing tick

        class Cfg:
            poll_secs = 0

        class Ctx:
            config = Cfg()

        stop = threading.Event()
        ctrl = FakeController()
        watch.watch_loop(Ctx(), ctrl, stop)
        self.assertEqual(ctrl.ticks, 2)


if __name__ == "__main__":
    unittest.main()
