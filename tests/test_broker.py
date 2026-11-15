import unittest

from hub.broker import Broker, MAX_SUBS_PER_SUBSCRIBER
from link import message as M

A, B, SRC, TOPIC = 0xA, 0xB, 0x5, 0x0100


def online_all(_):
    return True


class BrokerTests(unittest.TestCase):
    def test_exact_match_only(self):
        b = Broker()
        b.subscribe(A, SRC, TOPIC, 0, M.QUEUE_ONLINE_ONLY, 0)
        for src, topic in ((SRC + 1, TOPIC), (SRC, TOPIC + 1)):
            st, outs = b.publish(src, topic, b"x", 0, online_all)
            self.assertEqual((st, outs), (M.ACK_ACCEPTED, []))
        st, outs = b.publish(SRC, TOPIC, b"x", 0, online_all)
        self.assertEqual([(s.subscriber, now) for s, _, now in outs], [(A, True)])

    def test_online_only_drops_when_offline(self):
        b = Broker()
        b.subscribe(A, SRC, TOPIC, 60, M.QUEUE_ONLINE_ONLY, 0)
        st, outs = b.publish(SRC, TOPIC, b"x", 1, lambda n: False)
        self.assertEqual(outs, [])
        self.assertEqual(b.pending(A, 1), [])

    def test_latest_keeps_only_newest_until_acked(self):
        b = Broker()
        b.subscribe(A, SRC, TOPIC, 60, M.QUEUE_LATEST, 0)
        for v in (b"1", b"2", b"3"):
            b.publish(SRC, TOPIC, v, 1, lambda n: False)
        pend = b.pending(A, 2)
        self.assertEqual([it.payload for _, it in pend], [b"3"])
        b.ack(pend[0][0].key, pend[0][1].seq)
        self.assertEqual(b.pending(A, 2), [])

    def test_fifo_bounded_returns_no_capacity_never_drops_silently(self):
        b = Broker(fifo_capacity=3)
        b.subscribe(A, SRC, TOPIC, 60, M.QUEUE_FIFO_BOUNDED, 0)
        sts = [b.publish(SRC, TOPIC, bytes([i]), 1, lambda n: False)[0] for i in range(5)]
        self.assertEqual(sts, [0, 0, 0, M.ACK_NO_CAPACITY, M.ACK_NO_CAPACITY])
        self.assertEqual([it.payload for _, it in b.pending(A, 2)], [b"\x00", b"\x01", b"\x02"])

    def test_lease_expiry(self):
        b = Broker()
        b.subscribe(A, SRC, TOPIC, 10, M.QUEUE_FIFO_BOUNDED, 100)
        b.publish(SRC, TOPIC, b"1", 105, lambda n: False)
        self.assertEqual(len(b.pending(A, 109)), 1)
        self.assertEqual(b.pending(A, 110), [])           # 到期就沒了（含信箱）
        st, outs = b.publish(SRC, TOPIC, b"2", 111, lambda n: False)
        self.assertEqual(outs, [])

    def test_lease_zero_dies_with_link_nonzero_survives(self):
        b = Broker()
        b.subscribe(A, SRC, TOPIC, 0, M.QUEUE_LATEST, 0)
        b.subscribe(A, SRC, TOPIC + 1, 60, M.QUEUE_LATEST, 0)
        b.link_down(A)
        self.assertEqual(sorted(k[2] for k in b.subs), [TOPIC + 1])

    def test_retained_value_goes_to_new_latest_subscriber(self):
        b = Broker()
        b.publish(SRC, TOPIC, b"v", 0, online_all)
        st, first = b.subscribe(A, SRC, TOPIC, 0, M.QUEUE_LATEST, 0)
        self.assertEqual([i.payload for i in first], [b"v"])
        st, first = b.subscribe(B, SRC, TOPIC, 0, M.QUEUE_ONLINE_ONLY, 0)
        self.assertEqual(first, [])

    def test_resubscribe_replaces(self):
        b = Broker()
        b.subscribe(A, SRC, TOPIC, 0, M.QUEUE_ONLINE_ONLY, 0)
        b.subscribe(A, SRC, TOPIC, 0, M.QUEUE_LATEST, 0)
        self.assertEqual(len(b.subs), 1)
        self.assertEqual(b.subs[(A, SRC, TOPIC)].policy, M.QUEUE_LATEST)

    def test_subscription_limit(self):
        b = Broker()
        for t in range(MAX_SUBS_PER_SUBSCRIBER):
            self.assertEqual(b.subscribe(A, SRC, t, 0, 0, 0)[0], 0)
        self.assertEqual(b.subscribe(A, SRC, 9999, 0, 0, 0)[0], M.ACK_NO_CAPACITY)
        self.assertEqual(b.subscribe(A, SRC, 3, 0, 0, 0)[0], 0)       # 取代舊的不算新增
        self.assertEqual(b.subscribe(B, SRC, 9999, 0, 0, 0)[0], 0)

    def test_unsubscribe(self):
        b = Broker()
        b.subscribe(A, SRC, TOPIC, 0, 0, 0)
        self.assertTrue(b.unsubscribe(A, SRC, TOPIC))
        self.assertFalse(b.unsubscribe(A, SRC, TOPIC))


if __name__ == "__main__":
    unittest.main()
