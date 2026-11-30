import unittest

from sync_progress import SyncProgress, SyncTarget


class SyncProgressTests(unittest.TestCase):
    def report(self, tracker, seconds, blocks, txs, headers=1000, ibd=True):
        return tracker.update({'blocks': blocks, 'headers': headers, 'chain_tx_count': txs,
                               'initialblockdownload': ibd}, 0, seconds)

    def test_tracks_work_instead_of_block_count_for_known_target(self):
        tracker = SyncProgress(SyncTarget(1000, 10000))
        before = self.report(tracker, 0, 100, 500)
        after = self.report(tracker, 120, 500, 2000)
        self.assertEqual(before.fraction, .05)
        self.assertEqual(after.fraction, .2)
        self.assertEqual(after.eta, 'ETA ~11 min at recent rate')

    def test_stall_and_reorg_invalidate_estimate(self):
        tracker = SyncProgress(SyncTarget(1000, 10000))
        self.report(tracker, 0, 100, 500)
        self.report(tracker, 120, 500, 2000)
        self.assertEqual(self.report(tracker, 300, 500, 2000).eta, 'Waiting for block progress')
        self.assertEqual(self.report(tracker, 310, 499, 1950).eta, 'Measuring sync rate')

    def test_height_fallback_and_current_status(self):
        tracker = SyncProgress()
        self.assertEqual(self.report(tracker, 0, 1, 0, headers=1).fraction, None)
        self.assertEqual(self.report(tracker, 120, 200, 0).fraction, .2)
        self.assertEqual(self.report(tracker, 130, 1000, 0, ibd=False).progress, 'Sync current')


if __name__ == '__main__':
    unittest.main()
