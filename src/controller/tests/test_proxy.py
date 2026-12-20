import unittest

from ctrl import proxy


class UnavailablePayloadTests(unittest.TestCase):
    def test_human_is_not_retryable(self):
        doc = proxy.unavailable_payload("human")
        self.assertEqual(doc["phase"], "human")
        self.assertEqual(doc["error"]["code"], "human_present")
        self.assertFalse(doc["retryable"])
        self.assertIsNone(doc["retry_after"])
        self.assertIn("human", doc["error"]["message"].lower())

    def test_retired_is_not_retryable(self):
        doc = proxy.unavailable_payload("off")
        self.assertEqual(doc["error"]["code"], "retired")
        self.assertFalse(doc["retryable"])
        self.assertIsNone(doc["retry_after"])

    def test_waiting_phases_are_retryable_with_a_delay(self):
        for phase, delay in (("booting", 3), ("idle", 5), ("starting", 5), ("draining", 5)):
            doc = proxy.unavailable_payload(phase)
            self.assertEqual(doc["phase"], phase)
            self.assertEqual(doc["error"]["code"], "engine_not_ready")
            self.assertTrue(doc["retryable"])
            self.assertEqual(doc["retry_after"], delay)
        doc = proxy.unavailable_payload("benchmarking")
        self.assertEqual(doc["error"]["code"], "benchmarking")
        self.assertTrue(doc["retryable"])
        self.assertEqual(doc["retry_after"], 30)

    def test_powering_off_is_not_retryable(self):
        doc = proxy.unavailable_payload("powering_off")
        self.assertEqual(doc["error"]["code"], "powering_off")
        self.assertFalse(doc["retryable"])

    def test_unreachable_while_serving_is_retryable(self):
        doc = proxy.unavailable_payload("serving", code="engine_unreachable")
        self.assertEqual(doc["error"]["code"], "engine_unreachable")
        self.assertTrue(doc["retryable"])
        self.assertEqual(doc["retry_after"], 5)

    def test_unreachable_counts_runs_per_client(self):
        u = proxy.Unreachable()
        for i in range(5):
            u.failed("192.168.1.5:1234", "127.0.0.1", 8080, "refused")
        u.failed("192.168.1.6:9999", "127.0.0.1", 8080, "refused")
        u.succeeded()
        self.assertEqual(u._runs, {})


if __name__ == "__main__":
    unittest.main()
