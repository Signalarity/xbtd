"""Estimate initial-sync progress from validated work on the local node."""
from collections import deque
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class SyncTarget:
    height: int
    transactions: int

    @classmethod
    def from_reference(cls, reference):
        height = reference['window_final_block_height']
        count = reference['txcount']
        if type(height) is not int or height < 1 or type(count) is not int or count < height:
            raise ValueError('Invalid sync reference counters')
        return cls(height, count)


@dataclass(frozen=True)
class SyncStatus:
    fraction: float | None
    progress: str
    eta: str


def format_eta(seconds):
    minutes = max(1, math.ceil(seconds / 60))
    if minutes >= 1440:
        hours = math.ceil(minutes / 60)
        days, hours = divmod(hours, 24)
        return f'~{days} d {hours} h'
    if minutes >= 60:
        hours, minutes = divmod(minutes, 60)
        return f'~{hours} h {minutes} min'
    return f'~{minutes} min'


class SyncProgress:
    SAMPLE_WINDOW = 600
    MIN_SAMPLE_TIME = 120
    STALL_AFTER = 180

    def __init__(self, target=None):
        self.target = target
        self.samples = deque()
        self.last_advance = None

    def reset(self):
        self.samples.clear()
        self.last_advance = None

    def update(self, chain, peer_height, now):
        height = int(chain['blocks'])
        headers = max(height, int(chain.get('headers', height)))
        txs = int(chain.get('chain_tx_count') or 0)
        target_height = max(headers, self.target.height if self.target else 0)
        if target_height <= height and chain.get('initialblockdownload'):
            target_height = max(target_height, int(peer_height or 0))
        if not chain.get('initialblockdownload') and height >= target_height:
            self.reset()
            return SyncStatus(1, 'Sync current', '')
        if not self.samples or height < self.samples[-1][1] or txs < self.samples[-1][2]:
            self.reset()
            self.last_advance = now
        elif height > self.samples[-1][1]:
            self.last_advance = now
        self.samples.append((now, height, txs))
        while len(self.samples) > 1 and self.samples[1][0] <= now-self.SAMPLE_WINDOW:
            self.samples.popleft()
        if target_height <= height:
            return SyncStatus(None, 'Finding sync target', 'ETA unavailable')
        eta = 'Measuring sync rate'
        if now-self.last_advance >= self.STALL_AFTER:
            eta = 'Waiting for block progress'
        begin, old_height, old_txs = self.samples[0]
        elapsed = now - begin
        using_transactions = (
            self.target is not None and 0 < txs < self.target.transactions and height < self.target.height
        )
        if using_transactions:
            current, total, change = txs, self.target.transactions, txs-old_txs
            basis = 'validated transactions'
        else:
            current, total, change = height, target_height, height-old_height
            basis = 'validated blocks'
        if elapsed >= self.MIN_SAMPLE_TIME and change > 0 and now-self.last_advance < self.STALL_AFTER:
            eta = f'ETA {format_eta((total-current)*elapsed/change)} at recent rate'
        fraction = min(1.0, current/total)
        return SyncStatus(fraction, f'{fraction:.2%} · {basis}', eta)
