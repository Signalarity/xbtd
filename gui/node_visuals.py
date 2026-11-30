"""Bounded, locally sampled charts for the node dashboard."""
from collections import deque
from datetime import datetime
from math import ceil, log1p
import re
import time

from core import LocalRPC

from PyQt5.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QPen
from PyQt5.QtWidgets import (QComboBox, QGroupBox, QHBoxLayout, QLabel, QProgressBar, QPushButton,
                             QScrollArea, QVBoxLayout, QWidget)

MINT = '#65e0c3'
GOLD = '#f6be66'
FEE_EDGES = (1, 2, 5, 10, 25, 50)
FEE_LABELS = ('<1', '1–2', '2–5', '5–10', '10–25', '25–50', '50+')
MEMPOOL_LIMIT = 4000
BLOCK_COUNT = 6
FLUSH = '#83baff'
RPC_DELAY = '#fa9a93'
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


def maturity_groups(height, outputs):
    groups = {}
    for output in outputs:
        threshold = output.get('maturity_required')
        if output['status'] != 'immature' or not threshold:
            continue
        # A depth of N permits spending in the block at origin + N.
        unlock = height + 1 + threshold - output['confirmations']
        start = (unlock//144)*144
        value, count, earliest, latest = groups.get(start, (0, 0, unlock, unlock))
        groups[start] = (value+output['amount_sats'], count+1, min(earliest, unlock), max(latest, unlock))
    rows = sorted(groups.values(), key=lambda row: row[2])
    if len(rows) > 12:
        rest = rows[11:]
        rows = rows[:11]+[(sum(r[0] for r in rest), sum(r[1] for r in rest), rest[0][2], rest[-1][3])]
    return rows


class Chart(QWidget):
    def __init__(self, count_axis=False):
        super().__init__()
        self.count_axis = count_axis
        self.setMinimumHeight(112)
        self.series = ()
        self.bars = ()
        self.span = None
        self.hint = 'Waiting for data…'
        self.events = ()

    def show_series(self, values, hint):
        self.series, self.bars, self.span, self.hint = tuple(values), (), None, hint
        self.update()

    def show_bars(self, values, hint):
        self.series, self.bars, self.span, self.hint = (), tuple(values), None, hint
        self.update()

    def show_retention(self, minimum, height):
        self.series, self.bars = (), ()
        self.span = minimum, height
        self.update()

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        plot = QRectF(self.rect()).adjusted(58 if self.count_axis else 12, 10, -12, -24)
        painter.fillRect(plot, QColor('#101820'))
        if self.span is not None:
            minimum, height = self.span
            width = min(plot.width(), max(0, plot.width()*minimum/max(1, height+1)))
            painter.fillRect(plot, QColor(MINT))
            if width:
                painter.fillRect(QRectF(plot.left(), plot.top(), width, plot.height()), QColor('#667582'))
                painter.setPen(QPen(QColor(GOLD), 2))
                edge = min(plot.right()-1, plot.left()+width)
                painter.drawLine(QPointF(edge, plot.top()), QPointF(edge, plot.bottom()))
            painter.setPen(QColor('#b8c6d4'))
            painter.drawText(QRectF(plot.left(), plot.bottom()+3, plot.width(), 20),
                             Qt.AlignLeft, 'Genesis')
            painter.drawText(QRectF(plot.left(), plot.bottom()+3, plot.width(), 20),
                             Qt.AlignRight, f'Tip · {height:,}')
            return
        all_values = [point[1] for point in self.series] or [item[1] for item in self.bars]
        if not all_values:
            painter.setPen(QColor('#a7b0bb'))
            painter.drawText(plot, Qt.AlignCenter, self.hint)
            return
        maximum = max(1, *all_values)
        if self.series:
            start, end = self.series[0][0], self.series[-1][0]
            for stamp, color in self.events:
                if start <= stamp <= end:
                    x = plot.left()+plot.width()*(stamp-start)/max(1, end-start)
                    painter.setPen(QPen(QColor(color), 2, Qt.DashLine))
                    painter.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))
            previous = None
            for timestamp, value, marker in self.series:
                x = plot.left()+plot.width()*(timestamp-start)/max(1, end-start)
                y = plot.bottom()-plot.height()*value/maximum
                point = QPointF(x, y)
                if marker:
                    painter.setPen(QPen(QColor(GOLD), 1, Qt.DashLine))
                    painter.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))
                painter.setPen(QPen(QColor(MINT), 2))
                if previous:
                    painter.drawLine(previous, point)
                previous = point
            painter.setPen(QColor('#b8c6d4'))
            painter.drawText(QRectF(12, plot.bottom()+3, plot.width(), 20), Qt.AlignLeft, self.hint)
        else:
            top = plot.top()+(24 if self.count_axis else 13)
            if self.count_axis:
                step = max(1, ceil(maximum/4))
                maximum = ceil(maximum/step)*step
                painter.setPen(QColor('#b8c6d4'))
                painter.drawText(QRectF(0, plot.top()-5, 52, 18), Qt.AlignRight, 'UTXOs')
                for count in range(0, maximum+1, step):
                    y = plot.bottom()-(plot.bottom()-top)*count/maximum
                    painter.setPen(QColor('#485462'))
                    painter.drawLine(QPointF(plot.left()-4, y), QPointF(plot.right(), y))
                    painter.setPen(QColor('#b8c6d4'))
                    painter.drawText(QRectF(2, y-8, 45, 16), Qt.AlignRight, f'{count:,}')
            width = plot.width()/len(self.bars)
            for i, (label, value, color) in enumerate(self.bars):
                x = plot.left()+i*width
                height = max(1, (plot.bottom()-top)*value/maximum)
                painter.fillRect(QRectF(x+4, plot.bottom()-height, max(1, width-8), height), QColor(color))
                painter.setPen(QColor('#dce5ef'))
                area = QRectF(x, plot.bottom()+3, width, 20)
                shown = painter.fontMetrics().elidedText(label, Qt.ElideRight, int(width)-4)
                painter.drawText(area, Qt.AlignHCenter, shown)


def group(layout, title):
    box = QGroupBox(title)
    inner = QVBoxLayout(box)
    layout.addWidget(box)
    return inner


class NodeActivity(QScrollArea):
    relayPeerSelected = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        page = QWidget()
        layout = QVBoxLayout(page)
        self.setWidget(page)
        panel = group(layout, 'Inbound peer discovery')
        self.funnel = {}
        for key, label in (('attempts', 'TCP connections'), ('handshakes', 'Handshakes completed'),
                           ('proofs', 'XBT proofs passed'), ('retained', 'Verified peers connected now')):
            bar = QProgressBar()
            bar.setRange(0, 1)
            bar.setFormat(label + ' · —')
            panel.addWidget(bar)
            self.funnel[key] = bar, label
        self.funnel_detail = QLabel()
        self.funnel_detail.setWordWrap(True)
        panel.addWidget(self.funnel_detail)
        panel = group(layout, 'Sync and disk timeline · blocks per minute')
        self.sync = Chart()
        panel.addWidget(self.sync)
        self.sync_detail = QLabel('Gold lines mark changes in the active sync peer.')
        self.sync_detail.setWordWrap(True)
        panel.addWidget(self.sync_detail)
        self.sync_events = QLabel()
        self.sync_events.setWordWrap(True)
        self.sync_events.setTextFormat(Qt.PlainText)
        panel.addWidget(self.sync_events)
        panel = group(layout, 'Local block retention')
        self.prune = Chart()
        self.prune.setMinimumHeight(75)
        panel.addWidget(self.prune)
        self.prune_detail = QLabel()
        self.prune_detail.setWordWrap(True)
        panel.addWidget(self.prune_detail)
        panel = group(layout, 'Recent blocks')
        row = QHBoxLayout()
        self.block_buttons = []
        for _ in range(BLOCK_COUNT):
            button = QPushButton('—')
            button.setMinimumHeight(34)
            button.clicked.connect(lambda checked, b=button: self.select_block(b.property('block')))
            self.block_buttons.append(button)
            row.addWidget(button, 1)
        panel.addLayout(row)
        self.block_detail = QLabel('Open Activity while connected to load recent blocks.')
        self.block_detail.setTextFormat(Qt.PlainText)
        self.block_detail.setWordWrap(True)
        panel.addWidget(self.block_detail)
        panel = group(layout, 'Block relay')
        row = QHBoxLayout()
        self.relay_blocks = QComboBox()
        self.relay_blocks.currentIndexChanged.connect(self.show_relay)
        row.addWidget(self.relay_blocks, 1)
        self.relay_map = QPushButton('Show source on map')
        self.relay_map.clicked.connect(self.show_relay_peer)
        row.addWidget(self.relay_map)
        panel.addLayout(row)
        self.relay_detail = QLabel()
        self.relay_detail.setTextFormat(Qt.PlainText)
        self.relay_detail.setWordWrap(True)
        panel.addWidget(self.relay_detail)
        panel = group(layout, 'Mempool skyline · fee bands in sats/vB')
        self.fees = Chart()
        panel.addWidget(self.fees)
        self.fee_detail = QLabel()
        self.fee_detail.setWordWrap(True)
        panel.addWidget(self.fee_detail)
        layout.addStretch()
        self.samples = deque(maxlen=180)
        self.rates = deque(maxlen=180)
        self.tip = None
        self.minimum = None
        self.mempool_size = 0
        self.peer = None
        self.inspected_hash = None
        self.rpc_events = deque(maxlen=18)
        self.reset()

    def reset(self):
        self.samples.clear()
        self.rates.clear()
        self.tip = None
        self.minimum = None
        self.peer = None
        self.rpc_events.clear()
        self.disk_events = []
        self.relay = {}
        self.sync.events = ()
        self.sync_events.clear()
        self.show_funnel({}, ())
        self.update_relay({})
        self.sync.show_series((), 'Waiting for sync samples…')
        self.prune.show_bars((), 'Waiting for chain data…')
        self.prune_detail.clear()
        self.show_blocks(())
        self.show_fees(None, 'Waiting for mempool data…')

    def record(self, chain, peers, mempool, eta, now=None):
        now = time.monotonic() if now is None else now
        height = int(chain['blocks'])
        self.tip = chain['bestblockhash']
        self.mempool_size = int(mempool.get('size', 0))
        self.minimum = chain.get('pruneheight') if chain.get('pruned') else 0
        if self.samples and height < self.samples[-1][1]:
            self.samples.clear()
            self.rates.clear()
        while len(self.samples) > 1 and self.samples[1][0] <= now-60:
            self.samples.popleft()
        peer = next((p.get('id') for p in peers if p.get('syncnode')), None)
        changed = bool(self.samples) and peer != self.peer
        self.peer = peer
        self.samples.append((now, height))
        elapsed = now-self.samples[0][0]
        if elapsed >= 2:
            rate = max(0, height-self.samples[0][1])*60/elapsed
            self.rates.append((now, rate, changed))
            self.sync.show_series(self.rates, f'{rate:,.1f} blocks/min · rolling 60 s')
        self.sync_detail.setText((eta+' · ' if eta else '')+'Gold: sync peer · Blue: UTXO cache write · Red: RPC timeout.')
        self.update_timeline()
        if self.minimum is None:
            self.prune.show_bars((), 'Prune boundary unavailable')
            self.prune_detail.setText('The node has not reported the oldest locally retained block.')
        else:
            retained = max(0, height-int(self.minimum)+1)
            self.prune.show_retention(self.minimum, height)
            if self.minimum:
                self.prune_detail.setText(f'Gray area is pruned · Oldest retained block {self.minimum:,} · {retained:,} blocks available for local wallet rescans')
            else:
                self.prune_detail.setText(f'Genesis through block {height:,} available for local wallet rescans.')

    def show_funnel(self, traffic, peers):
        data = traffic.get('inboundactivity')
        values = {}
        if data is not None:
            values = dict(data, handshakes=data['v1handshakes']+data['v2handshakes'],
                          retained=sum(p.get('inbound', False) and p.get('xbtverified', False) for p in peers))
        scale = max(1, values.get('attempts', 0))
        for key, (bar, label) in self.funnel.items():
            count = values.get(key)
            bar.setMaximum(1000)
            bar.setValue(round(1000 * count / scale) if count is not None else 0)
            bar.setFormat(f'{label} · {count:,}' if count is not None else label + ' · —')
        self.funnel_detail.setText(
            f'Since node start · {data["v1handshakes"]:,} v1 · {data["v2handshakes"]:,} v2 · '
            f'{data["timeouts"]:,} proof timeouts · {data["conflicts"]:,} conflicts · '
            f'{traffic.get("reconnectsblocked", 0):,} cooldown blocks'
            if data is not None else 'Inbound counters are unavailable from this node.')

    def record_rpc_failure(self, error):
        if 'timed out' in error.lower() or 'timeout' in error.lower():
            self.rpc_events.append((time.time(), 'Local RPC timed out', RPC_DELAY))
            self.update_timeline()

    def update_timeline(self):
        events = sorted([*self.disk_events, *self.rpc_events])
        offset = time.monotonic()-time.time()
        self.sync.events = tuple((stamp+offset, color) for stamp, _, color in events)
        self.sync.update()
        self.sync_events.setText('\n'.join(
            f'{datetime.fromtimestamp(stamp):%H:%M:%S}  {message}' for stamp, message, _ in events[-6:]))

    def update_log(self, events, relay):
        self.disk_events = events
        self.update_timeline()
        self.update_relay(relay)

    def update_relay(self, relay):
        current = self.relay_blocks.currentData()
        if relay != self.relay or not relay:
            self.relay = relay
            self.relay_blocks.blockSignals(True)
            self.relay_blocks.clear()
            for block, row in sorted(relay.items(), key=lambda item: item[1][-1], reverse=True):
                self.relay_blocks.addItem(f'Block {row[0]:,} · {block[:12]}…', block)
            index = self.relay_blocks.findData(current)
            self.relay_blocks.setCurrentIndex(max(0, index) if relay else -1)
            self.relay_blocks.blockSignals(False)
        self.show_relay()

    def show_relay(self, _=None):
        row = self.relay.get(self.relay_blocks.currentData())
        self.relay_map.setEnabled(row is not None)
        if row is None:
            self.relay_detail.setText('Waiting for a newly validated block received from a peer.')
            return
        _, announced, announcer, received, source, started, validated = row
        stamp = lambda ms: datetime.fromtimestamp(ms/1000).strftime('%H:%M:%S.%f')[:-3]
        first = f'{stamp(announced)}  Announced by {announcer}' if announced else 'Announcement peer not observed'
        elapsed = f' · {max(0, received-announced):,} ms after announcement' if announced else ''
        self.relay_detail.setText(f'{first}\n{stamp(received)}  Received from {source}{elapsed}\n'
                                 f'{stamp(validated)}  Validated · {max(0, validated-started):,} ms processing')

    def show_relay_peer(self):
        row = self.relay.get(self.relay_blocks.currentData())
        if row:
            self.relayPeerSelected.emit(row[4])

    def show_blocks(self, blocks):
        for i, button in enumerate(self.block_buttons):
            block = blocks[i] if i < len(blocks) else None
            button.setProperty('block', block)
            button.setEnabled(block is not None)
            button.setText(f'{block["height"]:,}' if block else '—')
            weight = block.get('total_weight') if block else None
            button.setMinimumHeight(34+int(min(1, weight/4_000_000)*19) if weight else 34)
            button.setToolTip(f'{weight:,} WU' if weight else '')
        current = next((block for block in blocks if block['hash'] == self.inspected_hash), None)
        self.select_block(current or (blocks[0] if blocks else None))

    def select_block(self, block):
        self.inspected_hash = block['hash'] if block else None
        if block is None:
            self.block_detail.setText('Recent block data unavailable.')
            return
        when = datetime.fromtimestamp(block['time']).strftime('%Y-%m-%d %H:%M:%S')
        seconds = max(0, int(time.time())-block['time'])
        age = f'{seconds//86400:,}d ago' if seconds >= 86400 else f'{seconds//3600}h {(seconds//60)%60}m ago' if seconds >= 3600 else f'{seconds//60}m ago'
        values = [f'Block {block["height"]:,}', f'{when} ({age})', block['hash']]
        for key, label in (('txs', 'transactions'), ('total_weight', 'WU'), ('totalfee', 'sats fees')):
            if key in block:
                values.insert(-1, f'{block[key]:,} {label}')
        percentiles = block.get('feerate_percentiles')
        if percentiles and len(percentiles) >= 3:
            values.insert(-1, f'{percentiles[2]:,} sats/vB median fee rate')
        self.block_detail.setText(' · '.join(values))

    def show_fees(self, counts, note=''):
        if counts is None or not any(counts):
            self.fees.show_bars((), note or 'Mempool empty')
        else:
            self.fees.show_bars([(f'{band} · {count:,}', log1p(count), MINT) for band, count in zip(FEE_LABELS, counts)], '')
        self.fee_detail.setText(note or 'Number of transactions per band. Bar heights are logarithmic.')

class ActivityClient:
    def __init__(self, rpc, descriptor_wallets, tip, minimum, mempool_size, blocks, refresh_fees, log_path=None):
        self.rpc = rpc
        self.descriptor_wallets = descriptor_wallets
        self.tip = tip
        self.minimum = minimum
        self.mempool_size = mempool_size
        self.cached = {block['hash']: block for block in blocks}
        self.refresh_fees = refresh_fees
        self.log_path = log_path

    def snapshot(self):
        blocks = []
        block_hash = self.tip
        for _ in range(BLOCK_COUNT):
            if not block_hash or block_hash == '0'*64:
                break
            try:
                block = self.cached.get(block_hash)
                if block is None:
                    block = self.rpc.call('getblockheader', block_hash)
                    height = block['height']
                    if self.minimum is not None and height < self.minimum:
                        break
                    try:
                        if isinstance(self.rpc, LocalRPC):
                            stats = (self.rpc._call('/wallet/xbtd-desktop', 'getblockstats', (height,), 2)
                                     if self.descriptor_wallets else {})
                        else:
                            stats = self.rpc.call('getblockstats', height, ['blockhash', 'txs', 'total_weight', 'totalfee'])
                        if stats.get('blockhash') == block_hash:
                            block.update(stats)
                    except (OSError, ValueError, RuntimeError):
                        pass
                if self.minimum is not None and block['height'] < self.minimum:
                    break
                blocks.append(block)
                block_hash = block.get('previousblockhash')
            except (OSError, ValueError, RuntimeError):
                break

        fees = None
        if self.refresh_fees:
            if self.mempool_size > MEMPOOL_LIMIT:
                fees = None, f'Mempool has {self.mempool_size:,} transactions. Fee sampling pauses above {MEMPOOL_LIMIT:,}.'
            elif self.mempool_size == 0:
                fees = [0]*len(FEE_LABELS), ''
            else:
                try:
                    fees = fee_bands(self.rpc.call('getrawmempool', True)), ''
                except (OSError, ValueError, RuntimeError) as error:
                    fees = None, f'Fee data unavailable · {error}'
        return blocks, fees, read_activity_log(self.log_path)


class MiningPulse:
    SHARE_FIELDS = ('Local Shares Accepted', 'Local Shares Rejected', 'Pool Shares Accepted', 'Pool Shares Rejected')

    def __init__(self):
        self.previous = {}
        self.events = deque(maxlen=18)

    def record(self, snapshot):
        if not snapshot:
            self.previous = {}
            return
        if not self.previous:
            self.previous = snapshot
            return
        timestamp = datetime.now().strftime('%H:%M:%S')
        job = snapshot.get('Job ID')
        if job and job != self.previous.get('Job ID') and snapshot.get('Block Height', '').isdigit():
            self.events.appendleft(f'{timestamp}    New template for block {int(snapshot["Block Height"]):,}')
        for field in self.SHARE_FIELDS:
            old = self.previous.get(field, '').split()
            new = snapshot.get(field, '').split()
            if old and new and old[0].isdigit() and new[0].isdigit():
                delta = int(new[0])-int(old[0])
                if delta > 0:
                    self.events.appendleft(f'{timestamp}    +{delta:,} {field.lower()}')
        status = snapshot.get('Status')
        if status and status != self.previous.get('Status'):
            self.events.appendleft(f'{timestamp}    Gateway · {status}')
        self.previous = snapshot
