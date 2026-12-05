"""Record observations from the local pruned node and DATUM dashboard."""
from contextlib import closing
from datetime import datetime
import os
import re
import sqlite3
import time

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QAbstractItemView, QHeaderView, QLabel, QPlainTextEdit, QSplitter,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from datum_status import DatumStatus, WEB_FIELDS
from node_visuals import FEE_LABELS, MEMPOOL_LIMIT, fee_bands, read_activity_log

REJECTION = re.compile(r'DATUM server rejected our share!\s+Reason code: (\d+) .*?Job ID: (\d+)')
FOUND = re.compile(r'(?:BLOCK FOUND - |revealed a verified BLAKE2b block key for candidate )([0-9a-fA-F]{64})\b')
SUBMITTED = re.compile(r'Block ([0-9a-fA-F]{64}) submitted to upstream node successfully!')
LOG_READ_LIMIT = 1024 * 1024


def mined_blocks(db):
    return {row[0] for row in db.execute('SELECT hash FROM found_blocks WHERE active = 1')}


def read_mined_blocks(path):
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.25)) as db:
            return mined_blocks(db)
    except sqlite3.Error:
        return None


def timestamp(seconds):
    return datetime.fromtimestamp(seconds).strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]


def metric(value):
    match = re.match(r'^[\d,]+', value or '')
    return int(match[0].replace(',', '')) if match else None


class Recorder:
    def __init__(self, path, rpc, datum_config, rpc_port, node_log):
        self.path = path
        self.rpc = rpc
        self.datum_config = datum_config
        self.rpc_port = rpc_port
        self.node_log = node_log
        self.datum_log = datum_config.with_name('launcher-datum.log')
        self.log_position = None
        self.tip = self.mempool = self.gateway = self.block = None
        self.fee_checked = float('-inf')
        self.checked_chain = None

    def snapshot(self):
        now = time.time()
        events = []
        difficulty = chain_tip = None

        def record(kind, summary, lines):
            events.append((time.time(), kind, summary, '\n'.join(lines)))

        try:
            chain = self.rpc.call('getblockchaininfo')
            if chain['chain'] != 'mainnet':
                raise ValueError('Expected XBT mainnet.')
            tip = chain['blocks'], chain['bestblockhash']
            difficulty = chain.get('difficulty')
            chain_tip = tip[1]
            changed = tip != self.tip
            pool = self.rpc.call('getmempoolinfo')
            prior = self.mempool
            sample = prior if prior and not changed else None
            if changed or time.monotonic() - self.fee_checked >= 30:
                bands = None
                note = f'Fee bands paused above {MEMPOOL_LIMIT:,} transactions.'
                if pool['size'] <= MEMPOOL_LIMIT:
                    try:
                        bands = fee_bands(self.rpc.call('getrawmempool', True)) if pool['size'] else [0]*len(FEE_LABELS)
                        note = 'Transactions by fee rate (sat/vB)\n' + '  ·  '.join(
                            f'{label}: {count:,}' for label, count in zip(FEE_LABELS, bands))
                    except Exception as error:
                        note = f'Fee bands unavailable: {error}'
                verified = self.rpc.call('getblockchaininfo')
                if verified['bestblockhash'] != tip[1]:
                    raise ValueError('Tip changed during sampling. Retrying on the next poll.')
                sample = (now, f"{pool['size']:,} transactions · {pool['bytes']:,} bytes\n{note}")
                self.fee_checked = time.monotonic()

            if changed:
                height, block_hash = tip
                lines = [f'Height {height:,}', f'Block hash {block_hash}']
                if self.tip:
                    lines.append(f'Previous observed tip {self.tip[0]:,} · {self.tip[1]}')
                _, relay = read_activity_log(self.node_log)
                row = relay.get(block_hash)
                if row:
                    _, announced, announcer, received, peer, started, validated = row
                    if announced:
                        lines.append(f'Announced {timestamp(announced/1000)} · {announcer}')
                    lines.extend([f'Received {timestamp(received/1000)} · {peer}',
                                  f'Validated {timestamp(validated/1000)} · {validated-started:,} ms processing'])
                else:
                    lines.append('Relay timing unavailable for this block.')
                if prior:
                    lines.append(f'\nBefore tip change · {timestamp(prior[0])}\n{prior[1]}')
                if sample:
                    lines.append(f'\nAt observed tip · {timestamp(sample[0])}\n{sample[1]}')
                record('Block', f'{"New tip" if self.tip else "Initial tip"} · {height:,}', lines)
                self.block = (block_hash, row[-1]/1000 if row else None)
            self.tip, self.mempool = tip, sample
            node_status = f'Node tip {tip[0]:,}  ·  Mempool {pool["size"]:,} tx'
        except Exception as error:
            self.tip = self.mempool = self.block = None
            node_status = f'Node sample unavailable · {error}'

        datum = DatumStatus(self.datum_config, self.rpc_port)
        gateway = {}
        try:
            gateway = datum.snapshot(WEB_FIELDS)
            gateway_status = self.record_gateway(gateway, record)
        except Exception as error:
            self.gateway = None
            gateway_status = f'DATUM sample unavailable · {error}'

        try:
            config, _ = datum.config_and_port()
            address = config.get('mining', {}).get('pool_address')
        except (OSError, ValueError, KeyError, TypeError):
            address = None

        log_events, discoveries = self.read_gateway_log()
        events.extend(log_events)
        events.sort(key=lambda event: event[0])
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS events (observed REAL, kind TEXT, summary TEXT, detail TEXT)')
            db.execute('''CREATE TABLE IF NOT EXISTS found_blocks (
                hash TEXT PRIMARY KEY, found REAL, upstream_ok INTEGER DEFAULT 0,
                height INTEGER, active INTEGER, event_id INTEGER)''')
            banner = self.update_found_blocks(db, discoveries, chain_tip)
            db.executemany('INSERT INTO events VALUES (?, ?, ?, ?)', events)
            if events:
                db.execute('DELETE FROM events WHERE rowid <= (SELECT max(rowid) - 10000 FROM events)')
            rows = db.execute('SELECT rowid, * FROM events ORDER BY observed DESC, rowid DESC LIMIT 300').fetchall()
            confirmed = mined_blocks(db)
        return (node_status, gateway_status, rows, difficulty, gateway.get('Block Difficulty'),
                address, banner, gateway.get('Estimated Hashrate'), confirmed)

    def update_found_blocks(self, db, discoveries, chain_tip):
        for observed, block_hash, submitted in discoveries:
            db.execute('''INSERT INTO found_blocks (hash, found, upstream_ok) VALUES (?, ?, ?)
                ON CONFLICT(hash) DO UPDATE SET upstream_ok = max(upstream_ok, excluded.upstream_ok)''',
                       (block_hash, observed, submitted))
        candidates = db.execute('''SELECT hash, found, upstream_ok, height, active, event_id
            FROM found_blocks ORDER BY found DESC LIMIT 5''').fetchall()
        banner = ''
        for block_hash, found, upstream_ok, height, active, event_id in candidates:
            if chain_tip and (active is None or chain_tip != self.checked_chain):
                try:
                    header = self.rpc.call('getblockheader', block_hash, True)
                    height = header['height']
                    active = int(header['confirmations'] > 0)
                except Exception as error:
                    if 'not in the main chain' in str(error).lower():
                        active = 0
            status = ('On the active chain' if active == 1 else
                      'Upstream submission succeeded · not on the active chain' if upstream_ok and active == 0 else
                      'Upstream submission succeeded · checking active chain' if upstream_ok else
                      'Awaiting active-chain confirmation')
            summary = f'Block found · {height:,}' if height is not None else 'Block found · height pending'
            detail = f'{status}\nHash {block_hash}\nGateway event {timestamp(found)}'
            old = db.execute('SELECT summary, detail FROM events WHERE rowid = ?', (event_id,)).fetchone()
            if old is None:
                event_id = db.execute('INSERT INTO events VALUES (?, ?, ?, ?)',
                                      (found, 'Block found', summary, detail)).lastrowid
            elif old != (summary, detail):
                db.execute('UPDATE events SET summary = ?, detail = ? WHERE rowid = ?', (summary, detail, event_id))
            db.execute('UPDATE found_blocks SET height = ?, active = ?, event_id = ? WHERE hash = ?',
                       (height, active, event_id, block_hash))
            if not banner:
                banner = f'{summary}\n{status}\n{block_hash}'
        self.checked_chain = chain_tip
        return banner

    def read_gateway_log(self):
        try:
            with self.datum_log.open('rb') as stream:
                info = os.fstat(stream.fileno())
                identity = info.st_dev, info.st_ino
                end = stream.seek(0, 2)
                previous = self.log_position
                continuing = previous is not None and previous[0] == identity and previous[1] <= end
                start = max(previous[1] if continuing else 0, end - LOG_READ_LIMIT)
                stream.seek(start)
                data = stream.read(end - start)
        except OSError:
            return [], []
        complete = data.rfind(b'\n') + 1
        self.log_position = identity, start + complete
        lines = data[:complete].decode(errors='replace').splitlines()
        if start and (not continuing or start != previous[1]):
            lines = lines[1:]
        events = []
        discoveries = []
        for line in lines:
            found, submitted = FOUND.search(line), SUBMITTED.search(line)
            rejection = REJECTION.search(line) if continuing else None
            if found or submitted or rejection:
                try:
                    observed = datetime.strptime(line[:23], '%Y-%m-%d %H:%M:%S.%f').timestamp()
                except ValueError:
                    continue
                if found or submitted:
                    discoveries.append((observed, (found or submitted)[1].lower(), int(bool(submitted))))
                    continue
                reason, job_index = rejection.groups()
                events.append((observed, 'Rejection', f'Pool rejected a share · code {reason}',
                               f'Pool reason code {reason}\nDATUM protocol job index {job_index}\n'
                               'Source: DATUM gateway log.'))
        return events, discoveries

    def record_gateway(self, gateway, record):
        previous = self.gateway or {}
        job = gateway.get('Job ID')
        block_hash = ''.join(gateway.get('Previous Block', '').lower().split())
        if job and job != previous.get('Job ID'):
            lines = [f'{name}  {gateway[name]}' for name in (
                'Job ID', 'Block Height', 'Previous Block', 'Txn Count', 'Weight', 'Block Value'
            ) if gateway.get(name)]
            job_time = re.search(r' @ (\d{10}\.\d{3})$', job)
            if job_time:
                created = float(job_time[1])
                lines.append(f'Job created {timestamp(created)}')
                if self.block and block_hash == self.block[0]:
                    validated = self.block[1]
                    if validated is not None and created >= validated:
                        lines.append(f'Created {created-validated:.3f} s after node validation.')
            lines.append('DATUM is sampled every five seconds. The timeline uses the dashboard observation time.')
            record('Job', f'{"Job changed" if previous else "Current job"} · {job.split(" @ ")[0]}', lines)
        lines = [f'{name}  {gateway[name]}' for name in (
            'Status', 'Total Connections', 'Total Work Subscriptions'
        ) if not previous and name in gateway]
        for name in ('Status', 'Total Connections', 'Total Work Subscriptions'):
            if name in previous and previous[name] != gateway.get(name):
                lines.append(f'{name}  {previous[name]} → {gateway.get(name, "unavailable")}')
        if lines:
            record('Gateway', 'Gateway or miner connection count changed' if previous else 'Gateway observed', lines)
        deltas = []
        counters = ('Local Shares Accepted', 'Local Shares Rejected', 'Pool Shares Accepted', 'Pool Shares Rejected')
        for name in counters:
            before, after = metric(previous.get(name)), metric(gateway.get(name))
            if before is not None and after is not None and before != after:
                deltas.append(f'{name}  {before:,} → {after:,} ({after-before:+,})')
        if deltas:
            record('Shares', 'Share counters changed', deltas + [
                f'Job at sample time  {job or "unavailable"}',
                'Counters cover the poll interval. Individual pool rejections appear as separate events when DATUM logs a reason code.',
            ])
        self.gateway = gateway
        return f'DATUM · {gateway["Status"]}  |  Job {job or "unavailable"}'


class MiningRecorder(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        self.status = QLabel('Waiting for mining node and DATUM samples…')
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setStyleSheet('font-size: 17px; font-weight: bold; padding: 8px;')
        layout.addWidget(self.status)
        self.work = QLabel()
        self.work.setTextFormat(Qt.PlainText)
        self.work.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.work.setWordWrap(True)
        self.work.setStyleSheet('font-size: 17px; padding: 6px;')
        layout.addWidget(self.work)
        self.found_banner = QLabel()
        self.found_banner.setTextFormat(Qt.PlainText)
        self.found_banner.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.found_banner.setWordWrap(True)
        self.found_banner.setStyleSheet('font-size: 19px; font-weight: bold; padding: 9px; color: #8de3bb; background: #21362e;')
        self.found_banner.hide()
        layout.addWidget(self.found_banner)
        splitter = QSplitter(Qt.Vertical)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(['Observed (local)', 'Event', 'Summary'])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setStyleSheet('font-size: 16px;')
        splitter.addWidget(self.table)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMinimumHeight(155)
        self.detail.setPlaceholderText('Block relay timings, mempool samples, job details, and share counter changes appear here.')
        self.detail.setStyleSheet('font-size: 17px; padding: 12px;')
        splitter.addWidget(self.detail)
        splitter.setSizes([320, 250])
        layout.addWidget(splitter, 1)
        self.rows = []
        self.table.itemSelectionChanged.connect(self.show_detail)

    def update_samples(self, result, error):
        if error:
            self.status.setText(f'Recorder unavailable · {error}')
            return
        node, gateway, rows, difficulty, job_difficulty, address, banner, total_hashrate, _ = result
        difficulty = f'{difficulty:,.3f}'.rstrip('0').rstrip('.') if difficulty is not None else 'Unavailable'
        self.status.setText(f'{node}\n{gateway}  ·  Total estimate {total_hashrate or "unavailable"}')
        self.work.setText(f'Network difficulty {difficulty}  ·  DATUM job difficulty {job_difficulty or "unavailable"}'
                          f'\nConfigured payout {address or "unavailable"}')
        self.found_banner.setText(banner)
        self.found_banner.setVisible(bool(banner))
        if rows == self.rows:
            return
        index = self.table.currentRow()
        selected = self.rows[index][0] if index >= 0 else None
        follow_latest = index <= 0
        self.rows = rows
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        target = 0
        for index, (row_id, observed, kind, summary, _) in enumerate(rows):
            for column, value in enumerate((timestamp(observed), kind, summary)):
                self.table.setItem(index, column, QTableWidgetItem(value))
            if row_id == selected and not follow_latest:
                target = index
        if rows:
            self.table.selectRow(target)
        self.table.blockSignals(False)
        self.show_detail()

    def show_detail(self):
        index = self.table.currentRow()
        if index < 0 or index >= len(self.rows):
            self.detail.clear()
            return
        _, observed, kind, summary, detail = self.rows[index]
        self.detail.setPlainText(f'{summary}\n{kind} · {timestamp(observed)}\n\n{detail}')
