"""Context: the bundle of collaborators the handler and the watch loop share.

The one thing worth pinning here is the ENGINE fallback. It is what GET /models
reports, and it must name the engine a fresh install actually runs - llamacpp,
the same default the supervisor's own reader uses (src/supervisor/lib/conf.sh).
A fallback the supervisor would never start made the API announce an engine the
machine was not serving.
"""
import os
import shutil
import tempfile
import unittest

from ctrl.config import Config
from ctrl.context import Context, IdleClock


class ContextEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cadger-ctx-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = Config.load({"CADGER_CTRL": self.tmp})

    def _write_settings(self, text):
        with open(os.path.join(self.tmp, "settings.conf"), "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_engine_defaults_to_llamacpp(self):
        # No settings.conf at all: the fallback must match the supervisor's own
        # default, or the API would report an engine nothing runs.
        ctx = Context(self.cfg)
        self.assertEqual(ctx.engine(), "llamacpp")

    def test_engine_is_read_from_settings(self):
        self._write_settings("ENGINE=polystrata\n")
        ctx = Context(self.cfg)
        self.assertEqual(ctx.engine(), "polystrata")


class IdleClockTests(unittest.TestCase):
    """When the wait starts, and what holds the power-off.

    The clock used to know only when activity last happened, which made a generation
    longer than the delay look exactly like an idle machine: the timer was rearmed when
    the request ARRIVED and never after, so the host powered off under the answer - and
    the park that comes first stops the engine, so the rest of whatever the caller was
    sending died with it. That is a cut queue, not a sleeping machine.
    """

    def test_an_answer_in_flight_is_visible_even_when_the_clock_looks_idle(self):
        now = [0.0]
        clock = IdleClock(now=lambda: now[0])
        clock.touch()
        clock.begin()
        now[0] = 3600.0                     # an hour of prefill, say
        self.assertEqual(clock.idle_seconds(), 3600.0)
        self.assertEqual(clock.inflight(), 1, "and the box knows a request is being served")

    def test_the_wait_starts_when_the_answer_ends_not_when_it_arrived(self):
        now = [0.0]
        clock = IdleClock(now=lambda: now[0])
        clock.touch()
        clock.begin()
        now[0] = 600.0
        clock.end()                         # the answer finished here
        self.assertEqual(clock.inflight(), 0)
        self.assertEqual(clock.idle_seconds(), 0.0, "the delay runs from the END")
        now[0] = 660.0
        self.assertEqual(clock.idle_seconds(), 60.0)

    def test_requests_are_counted_and_a_stray_end_does_not_go_negative(self):
        clock = IdleClock(now=lambda: 0.0)
        clock.begin()
        clock.begin()
        self.assertEqual(clock.inflight(), 2)
        clock.end()
        clock.end()
        clock.end()                         # one too many: a bug elsewhere, not a tool
        self.assertEqual(clock.inflight(), 0)


if __name__ == "__main__":
    unittest.main()
