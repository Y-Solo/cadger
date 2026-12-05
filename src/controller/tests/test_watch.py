"""The watch loop's decisions, and the one that cost a caller a wake.

_tick powers the host off when nobody is logged in and nothing has asked for the LLM
for long enough. It used to call power.perform() immediately, which cuts the power under
a LOADED engine: PolyStrata then rebuilds its state at the next start ("did not end
normally ... please wait"), and the next wake - the one a remote client is waiting on -
arrives too late. Seven unclean endings and five "not ready in time" in the caller's log.

So the order matters more than the flag: park the engine, wait for it to exit, then power
off. These tests pin that order and the bound.
"""
import os
import tempfile
import unittest
from unittest import mock

from ctrl.config import Config
from ctrl.context import Context
from ctrl import watch


def _ctx():
    tmp = tempfile.mkdtemp(prefix="cadger-watch-")
    cfg = Config.load({"CADGER_CTRL": tmp, "IDLE_TIMEOUT": "60",
                       "CADGER_POWEROFF_BACKEND": "log"})
    return Context(cfg)


class ParkEngineTests(unittest.TestCase):
    def test_it_stops_the_engine_and_waits_for_the_port_to_close(self):
        ctx = _ctx()
        seen = []

        def listening(_cfg):
            seen.append(1)
            return len(seen) < 3          # closes on the third look

        watch.park_engine(ctx, sleep=lambda _s: None, listening=listening)
        self.assertTrue(os.path.exists(ctx.config.stop_path), "the stop flag was written")
        self.assertEqual(len(seen), 4, "it looked until the port closed, then confirmed")

    def test_it_gives_up_when_the_engine_will_not_die(self):
        ctx = _ctx()
        slept = []
        watch.park_engine(ctx, timeout=2.0, sleep=slept.append,
                          listening=lambda _cfg: True)
        self.assertEqual(round(sum(slept), 1), 2.0, "the wait was bounded by the timeout")

    def test_it_does_not_rewrite_a_flag_that_is_already_there(self):
        ctx = _ctx()
        ctx.state.ensure_stop()
        before = os.stat(ctx.config.stop_path).st_mtime_ns
        watch.park_engine(ctx, sleep=lambda _s: None, listening=lambda _cfg: False)
        self.assertEqual(before, os.stat(ctx.config.stop_path).st_mtime_ns,
                         "an existing flag is left alone")


class EngineListeningTests(unittest.TestCase):
    """The published port outlives the engine inside the container.

    A TCP connect answered "alive" for a server that had stopped two seconds earlier,
    which is why a perfect shutdown reported "engine still listening after 25s".
    """

    def setUp(self):
        self.ctx = _ctx()

    def test_an_http_answer_means_the_engine_is_up(self):
        self.assertTrue(watch.engine_listening(self.ctx.config,
                                              opener=lambda url, timeout: True))

    def test_silence_means_it_is_gone(self):
        self.assertFalse(watch.engine_listening(self.ctx.config,
                                               opener=lambda url, timeout: False))

    def test_a_refused_connection_is_not_an_error(self):
        def refuses(url, timeout):
            raise OSError("connection refused")
        self.assertFalse(watch.engine_listening(self.ctx.config, opener=refuses))

    def test_it_asks_the_engine_endpoint(self):
        seen = []

        def opener(url, timeout):
            seen.append((url, timeout))
            return True

        watch.engine_listening(self.ctx.config, opener=opener)
        self.assertTrue(seen[0][0].endswith("/v1/models"), seen[0][0])
        self.assertLessEqual(seen[0][1], 3.0, "a short timeout: this is a shutdown path")


class TickOrderTests(unittest.TestCase):
    """The regression: the engine must be parked BEFORE the power is cut."""

    def _tick_with_records(self, idle_seconds):
        ctx = _ctx()
        order = []
        ctx.idle = mock.Mock(idle_seconds=lambda: idle_seconds)
        power = mock.Mock()
        power.due.return_value = True
        power.perform.side_effect = lambda: order.append("power")

        def parked(_ctx, *a, **k):
            order.append("park")

        with mock.patch.object(watch, "human_session_present", return_value=False), \
             mock.patch.object(watch, "park_engine", side_effect=parked):
            watch._tick(ctx, power, ctx.config.human_clear_polls)
        return order, power

    def test_the_engine_is_parked_before_the_power_goes(self):
        order, power = self._tick_with_records(idle_seconds=10 ** 6)
        self.assertEqual(order, ["park", "power"], "park, then power off")
        power.perform.assert_called_once()

    def test_a_machine_that_is_still_busy_is_not_powered_off(self):
        order, power = self._tick_with_records(idle_seconds=1)
        self.assertEqual(order, [], "idle under the limit: nothing happens")
        power.perform.assert_not_called()

    def test_a_human_session_cuts_the_llm_without_powering_off(self):
        ctx = _ctx()
        power = mock.Mock()
        power.due.return_value = True
        with mock.patch.object(watch, "human_session_present", return_value=True):
            watch._tick(ctx, power, 0)
        self.assertTrue(os.path.exists(ctx.config.stop_path), "the LLM was cut")
        power.perform.assert_not_called()


if __name__ == "__main__":
    unittest.main()
