import unittest

from peer_rates import PeerRates


class PeerRateTests(unittest.TestCase):
    def test_counter_deltas_and_reconnect(self):
        rates = PeerRates()
        peer = {'id': 1, 'addr': 'example:8333', 'conntime': 100, 'bytesrecv': 200}
        self.assertEqual(rates.update([peer], 1), {1: None})
        self.assertEqual(rates.update([dict(peer, bytesrecv=1200)], 6), {1: 200})
        self.assertEqual(rates.update([dict(peer, bytesrecv=1600)], 11), {1: 140})
        self.assertEqual(rates.update([dict(peer, conntime=120, bytesrecv=5000)], 16), {1: None})

    def test_stale_sample_is_discarded(self):
        rates = PeerRates()
        rates.update([{'id': 1, 'bytesrecv': 100}], 1)
        self.assertEqual(rates.update([{'id': 1, 'bytesrecv': 300}], 32), {1: None})


if __name__ == '__main__':
    unittest.main()
