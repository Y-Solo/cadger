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
    cfg = Config.load({"CADGER_CTRL": tmp,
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
    """The decisions that share the one session question.

    _tick asks "is a human session present?" once. A session in ANY state - active,
    idle, locked, or suspended - parks the engine, keeps the GPU, and NEVER powers
    off; only a logout (no session) clears the hold, and only no session AND the
    idle delay run out powers the host off. Two earlier regressions are pinned too:
    the engine is parked BEFORE the power goes, and an answer being served is never
    cut by the idle delay running out under it.
    """

    def _tick_with_records(self, idle_seconds, inflight=0):
        ctx = _ctx()
        order = []
        ctx.idle = mock.Mock(idle_seconds=lambda: idle_seconds, inflight=lambda: inflight)
        power = mock.Mock()
        power.due.return_value = True
        power.perform.side_effect = lambda: order.append("power")

        def parked(_ctx, *a, **k):
            order.append("park")

        with mock.patch.object(watch, "human_session_present", return_value=False), \
             mock.patch.object(watch, "park_engine", side_effect=parked):
            state = watch._tick(ctx, power, ctx.config.human_clear_polls)
        return order, power, state

    def test_the_engine_is_parked_before_the_power_goes(self):
        order, power, _ = self._tick_with_records(idle_seconds=10 ** 6)
        self.assertEqual(order, ["park", "power"], "park, then power off")
        power.perform.assert_called_once()

    def test_a_machine_that_is_still_busy_is_not_powered_off(self):
        order, power, _ = self._tick_with_records(idle_seconds=1)
        self.assertEqual(order, [], "idle under the limit: nothing happens")
        power.perform.assert_not_called()

    def test_an_answer_being_served_holds_the_power_off(self):
        # The caller's scenario: a generation (or a long prefill, which sends nothing for
        # minutes) outlasting the delay. Powering off here does not just cut that answer -
        # park_engine stops the engine first, so the rest of what the caller was sending
        # dies with it. The hold is said ONCE, for the log.
        order, power, state = self._tick_with_records(idle_seconds=10 ** 6, inflight=1)
        self.assertEqual(order, [], "nothing is parked and nothing is powered off")
        power.perform.assert_not_called()
        self.assertTrue(state[1], "and the hold is reported, once")

    def test_the_hold_lifts_when_the_answer_is_done(self):
        order, power, state = self._tick_with_records(idle_seconds=10 ** 6, inflight=0)
        self.assertEqual(order, ["park", "power"])
        self.assertFalse(state[1], "and the next wait starts fresh")

    def test_a_human_session_cuts_the_llm_without_powering_off(self):
        ctx = _ctx()
        power = mock.Mock()
        power.due.return_value = True
        with mock.patch.object(watch, "human_session_present", return_value=True):
            watch._tick(ctx, power, 0)
        self.assertTrue(os.path.exists(ctx.config.stop_path), "the LLM was cut")
        power.perform.assert_not_called()

    def test_a_session_present_never_powers_off(self):
        # Any state - active, idle, locked, suspended - reaches the loop as "a human
        # is here" (the predicate settles that; the loop must not care WHICH state).
        # Even with the idle delay long expired, a present session parks and never
        # powers off.
        ctx = _ctx()
        ctx.idle = mock.Mock(idle_seconds=lambda: 10 ** 9, inflight=lambda: 0)
        power = mock.Mock()
        power.due.return_value = True
        with mock.patch.object(watch, "human_session_present", return_value=True):
            watch._tick(ctx, power, 0)
        self.assertTrue(os.path.exists(ctx.config.stop_path), "the hold is raised")
        power.perform.assert_not_called()

    def test_no_session_lets_the_engine_run_again(self):
        # A logout is the ONLY thing that hands the GPU back: with no session, the
        # hold is cleared once the clear-polls have passed, so the engine may serve.
        ctx = _ctx()
        ctx.state.ensure_stop()
        power = mock.Mock()
        power.due.return_value = False
        with mock.patch.object(watch, "human_session_present", return_value=False):
            watch._tick(ctx, power, ctx.config.human_clear_polls)
        self.assertFalse(os.path.exists(ctx.config.stop_path), "the hold was cleared")
        power.perform.assert_not_called()

    def test_no_session_and_idle_powers_off(self):
        # cadger's original purpose, intact: no session at all and no request for the
        # timeout -> park the engine so it exits, then power the host off.
        ctx = _ctx()
        ctx.idle = mock.Mock(idle_seconds=lambda: 10 ** 9, inflight=lambda: 0)
        power = mock.Mock()
        power.due.return_value = True
        order = []
        power.perform.side_effect = lambda: order.append("power")
        with mock.patch.object(watch, "human_session_present", return_value=False), \
             mock.patch.object(watch, "park_engine",
                               side_effect=lambda *a, **k: order.append("park")):
            watch._tick(ctx, power, ctx.config.human_clear_polls)
        self.assertEqual(order, ["park", "power"])

    def test_nobody_logged_in_means_the_machine_may_not_nap(self):
        # The machine serves with nobody here, so its only display user is the LOGIN SCREEN -
        # whose own power daemon suspends on a 15-minute timer. A resume is what killed that
        # screen on a real machine (see SleepInhibitor), so while the engine is up cadger holds
        # the machine awake. The idle POWER-OFF is a different request and stays allowed: it is
        # reached here too, and the test above proves the order survives.
        order, power, _ = self._tick_with_records(idle_seconds=1)
        power.keep_awake.assert_called_with(True)

    def test_a_human_session_lets_the_machine_nap_again(self):
        ctx = _ctx()
        power = mock.Mock()
        with mock.patch.object(watch, "human_session_present", return_value=True):
            watch._tick(ctx, power, 0)
        power.keep_awake.assert_called_with(False)


class HoldTests(unittest.TestCase):
    """A caller's request wins over the human check - and ends with the session.

    'cadger try' raises the hold through the API, and the supervisor parks on the stop flag
    alone, so this flag must never be read as a stop: it is the opposite of one.
    """

    def test_a_hold_keeps_the_engine_up_while_a_human_is_here(self):
        # A stale stop from a moment ago is CLEARED, which is what lets the engine start.
        ctx = _ctx()
        ctx.state.ensure_hold()
        ctx.state.ensure_stop()
        power = mock.Mock()
        with mock.patch.object(watch, "human_session_present", return_value=True):
            watch._tick(ctx, power, 0)
        self.assertFalse(os.path.exists(ctx.config.stop_path),
                         "the stop flag was cleared so the engine can run")
        self.assertTrue(ctx.state.hold_requested(), "the hold itself is left alone")
        power.perform.assert_not_called()

    def test_a_human_with_no_hold_still_parks(self):
        # The original promise, unchanged: nobody asked, so the GPU goes back.
        ctx = _ctx()
        power = mock.Mock()
        with mock.patch.object(watch, "human_session_present", return_value=True):
            watch._tick(ctx, power, 0)
        self.assertTrue(os.path.exists(ctx.config.stop_path), "the engine was parked")
        power.keep_awake.assert_called_with(False)

    def test_a_hold_keeps_the_machine_awake_as_well_as_the_engine(self):
        # The engine serves on request while a human sits here, so the machine must not nap
        # either - the suspend that killed the display was requested by the GREETER, which is
        # up whether or not somebody is logged in.
        ctx = _ctx()
        ctx.state.ensure_hold()
        power = mock.Mock()
        with mock.patch.object(watch, "human_session_present", return_value=True):
            watch._tick(ctx, power, 0)
        power.keep_awake.assert_called_with(True)

    def test_every_serving_pass_asks_what_to_do_with_the_settings(self):
        # The other half of the watch loop's job while the engine may serve: the settings in
        # place are noted, and a start the supervisor reports as DIED is answered by putting
        # back the ones that last served (lastgood.py). The loop decides WHAT runs; that
        # module works out whether what is on disk is still startable.
        ctx = _ctx()
        power = mock.Mock()
        with mock.patch.object(watch, "human_session_present", return_value=False), \
             mock.patch.object(watch.lastgood, "keep_or_take_back") as asked:
            watch._tick(ctx, power, ctx.config.human_clear_polls)
        asked.assert_called_with(ctx, listening=watch.engine_listening)

    def test_the_hold_ends_with_the_human_session(self):
        # With nobody here the engine serves anyway, so a hold has no meaning left - and a
        # flag that outlived its session would hold the engine up for nobody.
        ctx = _ctx()
        ctx.state.ensure_hold()
        power = mock.Mock()
        power.due.return_value = False
        with mock.patch.object(watch, "human_session_present", return_value=False):
            watch._tick(ctx, power, ctx.config.human_clear_polls)
        self.assertFalse(ctx.state.hold_requested(), "a hold with nobody to hold it for is dropped")


class ParkedCadenceTests(unittest.TestCase):
    """The loop's period, and the one place it is stretched.

    The watch loop's whole cost is the two forks it makes per pass (one busctl, one
    loginctl), and while a human is parked the engine is already stopped - the only
    event left is them leaving. So the pass is strung out while parked, and ONLY
    then: keeping the full rate everywhere else is what lets a human appearing still
    cut the engine within a poll, and an idle machine still power off within a poll
    of its delay. These tests pin both halves.
    """

    def _loop_waits(self, human):
        ctx = _ctx()
        waits = []
        event = mock.Mock()
        event.is_set.side_effect = [False, True]   # one pass, then stop
        event.wait.side_effect = waits.append
        with mock.patch.object(watch, "human_session_present", return_value=human):
            watch.watch_loop(ctx, mock.Mock(), event)
        return ctx.config.poll_secs, waits

    def test_a_parked_human_stretches_the_period(self):
        base, waits = self._loop_waits(human=True)
        self.assertEqual(waits, [base * watch.PARKED_POLLS])

    def test_the_full_rate_is_kept_when_nobody_is_parked(self):
        # The power-off path lives here: an idle machine must still be checked every
        # base poll, or the idle timeout would stretch with it.
        base, waits = self._loop_waits(human=False)
        self.assertEqual(waits, [base])


if __name__ == "__main__":
    unittest.main()
