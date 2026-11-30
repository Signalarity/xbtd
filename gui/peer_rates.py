"""Measure recent peer receive rates from consecutive RPC samples."""
from collections import deque


class PeerRates:
    WINDOW = 30

    def __init__(self):
        self.samples = {}

    def update(self, peers, now):
        current = {}
        rates = {}
        for peer in peers:
            peer_id = peer.get('id')
            received = int(peer.get('bytesrecv') or 0)
            key = (peer_id, peer.get('addr'), peer.get('conntime'))
            samples = self.samples.get(key, deque())
            if samples and (received < samples[-1][1] or now-samples[-1][0] > self.WINDOW):
                samples.clear()
            samples.append((now, received))
            while len(samples) > 1 and samples[1][0] <= now-self.WINDOW:
                samples.popleft()
            previous_time, previous_received = samples[0]
            elapsed = now-previous_time
            rates[peer_id] = (received-previous_received)/elapsed if elapsed > 0 else None
            current[key] = samples
        self.samples = current
        return rates

    def reset(self):
        self.samples.clear()
