"""Read-only activity data shared by the desktop and browser dashboards."""
from datetime import datetime
import re

FEE_EDGES = (1, 2, 5, 10, 25, 50)
FEE_LABELS = ('<1', '1–2', '2–5', '5–10', '10–25', '25–50', '50+')
MEMPOOL_LIMIT = 4000
FLUSH = '#83baff'
RELAY_RECORD = re.compile(r'Block relay ([0-9a-f]{64}) (\d+) (\d+) (\S+) (\d+) (\S+) (\d+) (\d+)$')


def read_activity_log(path):
    events, relay = [], {}
    if path is None:
        return events, relay
    try:
        with path.open('rb') as stream:
            length = stream.seek(0, 2)
            stream.seek(max(0, length - 512 * 1024))
            lines = stream.read(512 * 1024).decode(errors='replace').splitlines()
    except OSError:
        return events, relay
    for line in lines:
        match = RELAY_RECORD.search(line)
        if match:
            block, height, announced, announcer, received, source, started, validated = match.groups()
            relay[block] = (int(height), int(announced), announcer, int(received), source, int(started), int(validated))
            continue
        if 'Flushing UTXO cache of ' in line or 'UTXO cache write finished in ' in line:
            try:
                when = datetime.strptime(line[:23], '%Y-%m-%d %H:%M:%S.%f').timestamp()
            except ValueError:
                continue
            message = line.rsplit('CHAN: ', 1)[-1].split('. For large sizes', 1)[0]
            events.append((when, message, FLUSH))
    return events[-24:], dict(list(relay.items())[-12:])


def fee_bands(entries):
    counts = [0]*len(FEE_LABELS)
    for entry in entries.values():
        vsize = entry.get('vsize') or entry.get('size')
        fee = entry.get('fees', {}).get('base', entry.get('fee'))
        if fee is None or not vsize:
            continue
        rate = fee*100_000_000/vsize
        counts[sum(rate >= edge for edge in FEE_EDGES)] += 1
    return counts
