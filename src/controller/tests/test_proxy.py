"""The engine going away must not flood the log with the same line.

Between 02:09 and 02:15 one client retried a down engine and the proxy wrote about a
hundred identical "LLM unreachable ...: Connection reset by peer" lines - one per
attempt, all saying the same thing, and the repetition is what buried the diagnosis. The
first line is the one worth keeping (it names the client and the error); the rest only
add a count. Unreachable keeps that count and writes ONE summary, with the total and the
client, when the engine answers again - the same "say it once" shape the watch loop uses
to hold a power-off.
"""
import unittest

from ctrl.proxy import Unreachable

from tests.support import ServerTestCase


class UnreachableLogTests(unittest.TestCase):
    """The mechanism, driven directly: the first full line, the count, one summary."""

    def _failing(self, times=None):
        if times is None:
            return Unreachable()
        clock = iter(times)
        return Unreachable(now=lambda: next(clock))

    def test_repeats_become_one_line_and_a_counted_summary(self):
        box = self._failing()
        with self.assertLogs("ctrl.proxy", level="WARNING") as caught:
            for _ in range(100):
                box.failed("192.168.10.181", "127.0.0.1", 8080,
                           OSError("Connection reset by peer"))
            self.assertEqual(1, len(caught.records), "one line while the run is open")
            box.succeeded()
        messages = [record.getMessage() for record in caught.records]
        self.assertEqual(2, len(messages), "the first line, then one summary")
        self.assertIn("LLM unreachable (192.168.10.181 -> 127.0.0.1:8080)", messages[0])
        self.assertIn("Connection reset", messages[0])
        self.assertIn("LLM reachable again: 100 failed requests from 192.168.10.181",
                      messages[1])

    def test_the_summary_carries_the_span_of_time(self):
        # Four failures across 1.5 s: the summary says how long the run lasted.
        box = self._failing([100.0, 100.5, 101.0, 101.5])
        with self.assertLogs("ctrl.proxy", level="WARNING") as caught:
            for _ in range(4):
                box.failed("10.0.0.5", "127.0.0.1", 8080, OSError("reset"))
            box.succeeded()
        self.assertIn("over 1.5s", caught.records[-1].getMessage())

    def test_one_failure_needs_no_summary(self):
        # A single line already told the whole story; a summary of one would be noise.
        box = self._failing()
        with self.assertLogs("ctrl.proxy", level="WARNING") as caught:
            box.failed("10.0.0.5", "127.0.0.1", 8080, OSError("reset"))
            box.succeeded()
        self.assertEqual(1, len(caught.records), "no 'reachable again' line for a lone failure")

    def test_each_client_is_counted_and_named_on_its_own(self):
        # Folding two clients into one count under the first client's name would make the
        # line lie about who asked.
        box = self._failing()
        with self.assertLogs("ctrl.proxy", level="WARNING") as caught:
            for client in ("10.0.0.1", "10.0.0.2"):
                for _ in range(3):
                    box.failed(client, "127.0.0.1", 8080, OSError("reset"))
            box.succeeded()
        summaries = [r.getMessage() for r in caught.records if "reachable again" in r.getMessage()]
        self.assertEqual(2, len(summaries))
        self.assertIn("3 failed requests from 10.0.0.1", summaries[0])
        self.assertIn("3 failed requests from 10.0.0.2", summaries[1])

    def test_a_new_outage_says_the_first_line_again(self):
        box = self._failing()
        with self.assertLogs("ctrl.proxy", level="WARNING") as caught:
            box.failed("10.0.0.5", "127.0.0.1", 8080, OSError("reset"))
            box.succeeded()
            box.failed("10.0.0.5", "127.0.0.1", 8080, OSError("reset"))
        self.assertEqual(2, len(caught.records),
                         "the second outage's first failure is a full line too")


class ProxySaysItOnceTests(ServerTestCase):
    """Through the real server: the wiring, not just the helper.

    The fake upstream drops a connection for /boom, so every one of those requests is a
    failed relay; a normal request then reaches the engine. This is the client's shape -
    retry, retry, retry - reproduced end to end.
    """

    def test_a_retrying_client_gets_one_line_and_one_summary(self):
        self.start()
        with self.assertLogs("ctrl.proxy", level="WARNING") as caught:
            for _ in range(5):
                status, _, _ = self.request("GET", "/v1/boom")
                self.assertEqual(503, status)
            status, _, _ = self.request("GET", "/v1/models")
            self.assertEqual(200, status)
        messages = [record.getMessage() for record in caught.records]
        unreachable = [m for m in messages if m.startswith("LLM unreachable")]
        self.assertEqual(1, len(unreachable), messages)
        self.assertIn("127.0.0.1", unreachable[0], "and it names the client")
        self.assertTrue(any("LLM reachable again: 5 failed requests" in m for m in messages),
                        messages)


if __name__ == "__main__":
    unittest.main()
