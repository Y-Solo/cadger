import unittest

from ctrl.context import EventBus


class EventBusTests(unittest.TestCase):
    def test_publish_reaches_subscribers_and_replays_history(self):
        bus = EventBus(history=2)
        q1 = bus.subscribe()
        bus.publish("state", {"phase": "idle"})
        bus.publish("state", {"phase": "starting"})
        self.assertEqual(q1.get_nowait()[1:], ("state", {"phase": "idle"}))
        self.assertEqual(q1.get_nowait()[1:], ("state", {"phase": "starting"}))
        q2 = bus.subscribe()                 # history replayed: last 2 events
        first = q2.get_nowait()
        second = q2.get_nowait()
        self.assertEqual(second[2], {"phase": "starting"})
        self.assertEqual(second[0], first[0] + 1)
        bus.unsubscribe(q1)
        bus.publish("state", {"phase": "serving"})
        self.assertEqual(q2.get_nowait()[2], {"phase": "serving"})

    def test_slow_subscriber_never_blocks_the_publisher(self):
        bus = EventBus(history=0)
        q = bus.subscribe()
        for i in range(100):
            bus.publish("state", {"n": i})
        # bounded queue: the publisher returned, the subscriber has a prefix
        self.assertTrue(q.qsize() <= 32)
        bus.unsubscribe(q)


if __name__ == "__main__":
    unittest.main()
