import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from node_visuals import FLUSH, MiningPulse, fee_bands, maturity_groups, read_activity_log


class NodeVisualTests(unittest.TestCase):
    def test_reads_cache_writes_and_relay_with_distinct_peers(self):
        block = 'a'*64
        with TemporaryDirectory() as directory:
            path = Path(directory)/'xbtd.log'
            path.write_text('2026-11-29 12:45:00.300 [INF] CHAN: Flushing UTXO cache of 40 MiB with 8 entries to disk. For large sizes\n'
                            '2026-11-29 12:45:01.300 [INF] CHAN: UTXO cache write finished in 1s\n'
                            f'2026-11-29 12:45:02.300 [INF] SYNC: Block relay {block} 42 1000 192.0.2.1:8333 '
                            '1200 [2001:db8::1]:8333 1205 1300\n')
            events, relay = read_activity_log(path)
        self.assertEqual([color for _, _, color in events], [FLUSH, FLUSH])
        self.assertEqual(relay[block], (42, 1000, '192.0.2.1:8333', 1200, '[2001:db8::1]:8333', 1205, 1300))

    def test_maturity_uses_candidate_block_and_groups_payouts(self):
        outputs = [
            dict(status='immature', maturity_required=100, confirmations=98, amount_sats=500),
            dict(status='immature', maturity_required=100, confirmations=99, amount_sats=700),
            dict(status='confirmed', maturity_required=100, confirmations=100, amount_sats=900),
        ]
        self.assertEqual(maturity_groups(200, outputs), [(1200, 2, 202, 203)])

    def test_supports_both_fee_rpc_shapes(self):
        entries = {'first': {'vsize': 100, 'fee': .000001},
                   'second': {'vsize': 100, 'fees': {'base': .000006}},
                   'third': {'vsize': 100, 'fees': {'base': .000055}}}
        self.assertEqual(fee_bands(entries), [0, 1, 0, 1, 0, 0, 1])

    def test_mining_pulse_ignores_counter_resets(self):
        pulse = MiningPulse()
        pulse.record({'Job ID': 'one', 'Block Height': '123', 'Local Shares Accepted': '3 (25 diff)'})
        pulse.record({'Job ID': 'two', 'Block Height': '123', 'Local Shares Accepted': '5 (45 diff)'})
        self.assertTrue(any('New template' in event for event in pulse.events))
        self.assertTrue(any('+2 local shares accepted' in event for event in pulse.events))
        pulse.record({'Job ID': 'two', 'Block Height': '123', 'Local Shares Accepted': '0 (0 diff)'})
        self.assertEqual(len(pulse.events), 2)
