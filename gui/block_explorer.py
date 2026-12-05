"""Browse a bounded window of the node's active chain."""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import re
import time

from PyQt5.QtCore import QAbstractTableModel, QEvent, QModelIndex, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (
    QAbstractItemView, QApplication, QHeaderView, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QSizePolicy, QTableView, QVBoxLayout, QWidget,
)

from core import LocalRPC, RETARGET_BLOCKS
from mining_recorder import read_mined_blocks

RECENT_BLOCKS = 10
VISIBLE_BLOCKS = 5
CARD_SPACING = 8
CARD_HEIGHT = 170
TARGET_PERIOD_SECONDS = RETARGET_BLOCKS * 600
POOL_TAGS = {
    b'/poolin.com/': 'Poolin', b'/poolin/': 'Poolin', b'/f2pool/': 'F2Pool',
    b'/antpool/': 'AntPool', b'/viabtc/': 'ViaBTC', b'/btc.com/': 'BTC.com',
    b'/slush/': 'Slush Pool', b'/braiins/': 'Braiins Pool',
    b'/foundry usa pool/': 'Foundry USA', b'/luxor/': 'Luxor',
}
LOGO_DIR = Path(__file__).resolve().parents[1] / 'assets/pool-logos'
POOL_LOGOS = {
    'convoy': 'convoy', 'poolin': 'poolin', 'f2pool': 'f2pool', 'antpool': 'antpool',
    'viabtc': 'viabtc', 'btc.com': 'btccom', 'slush pool': 'slushpool',
    'braiins pool': 'braiinspool', 'foundry usa': 'foundryusa', 'luxor': 'luxor',
}


def block_age(timestamp, now):
    elapsed = max(0, int(now - timestamp))
    for seconds, unit in ((365*86400, 'year'), (30*86400, 'month'), (86400, 'day'),
                          (3600, 'hour'), (60, 'minute')):
        if elapsed >= seconds:
            count = elapsed // seconds
            return f'{count:,} {unit}{"s" if count != 1 else ""} ago'
    return 'Just now'


def read_difficulty_period(rpc, tip, height, network):
    first_height = height - height % RETARGET_BLOCKS
    intervals = height - first_height
    if network == 'regtest' or not intervals:
        return first_height, intervals, None, None
    first_hash = rpc.call('getblockhash', first_height)
    first = rpc.call('getblockheader', first_hash)
    last = rpc.call('getblockheader', tip)
    elapsed = last['time'] - first['time']
    if elapsed <= 0:
        return first_height, intervals, None, None
    average = elapsed / intervals
    change = None
    if network == 'mainnet':
        bits = int(last['bits'], 16)
        mantissa = bits & 0x7fffff
        exponent = (bits >> 24) - 3
        target = mantissa << (8 * exponent) if exponent >= 0 else mantissa >> (-8 * exponent)
        projected = elapsed * (RETARGET_BLOCKS - 1) // intervals
        timespan = max(TARGET_PERIOD_SECONDS // 4, min(projected, TARGET_PERIOD_SECONDS * 4))
        next_target = min((1 << 224) - 1, target * timespan // TARGET_PERIOD_SECONDS)
        if next_target:
            change = (target / next_target - 1) * 100
    return first_height, intervals, average, change


def coinbase_attribution(coinbase):
    inputs = coinbase.get('vin', [])
    script = bytes.fromhex(inputs[0].get('coinbase', '')) if inputs else b''
    if not script:
        raise ValueError('Coinbase input unavailable.')
    miner = coinbase_tag = ''
    pool = next((name for token, name in POOL_TAGS.items() if token in script.lower()), '')

    # DATUM puts a tag push after the BIP34 height, followed by its gateway ID.
    height_size = script[0]
    offset = height_size + 1
    if 1 <= height_size <= 5 and offset < len(script):
        size = script[offset]
        offset += 1
        if size == 76 and offset < len(script):
            size = script[offset]
            offset += 1
        end = offset + size
        tag = script[offset:end]
        if (0 < size <= 94 and end < len(script) and tag.endswith(b'\0')
                and script[end] in (3, 11) and len(script) > end + script[end]):
            primary, separator, secondary = tag[:-1].partition(b'\x0f')
            primary = primary.decode('utf-8', errors='replace')
            secondary = secondary.decode('utf-8', errors='replace')
            if (not primary or primary.isprintable()) and (not secondary or secondary.isprintable()):
                if separator:
                    miner = secondary
                if script[end] == 11 and primary and primary != 'DATUM Gateway':
                    pool = primary
                elif primary and primary != 'DATUM Gateway':
                    coinbase_tag = primary
    if not miner and not pool and not coinbase_tag:
        match = re.search(rb'/([A-Za-z][A-Za-z0-9 ._+-]{1,40})/', script)
        if match:
            coinbase_tag = match[1].decode('ascii')

    payouts = [output for output in coinbase.get('vout', []) if output.get('value', 0) > 0]
    address = ''
    if len(payouts) == 1:
        destination = payouts[0].get('scriptPubKey', {})
        addresses = destination.get('addresses', [])
        address = destination.get('address') or (addresses[0] if len(addresses) == 1 else '')
    total = sum((Decimal(str(output['value'])) for output in payouts), Decimal())
    return miner, pool, coinbase_tag, address, len(payouts), total


@dataclass(frozen=True, slots=True)
class TransactionSummary:
    txid: str
    total: Decimal | None = None
    inputs: int | None = None
    outputs: int | None = None
    size: int | None = None
    vsize: int | None = None
    fee: Decimal | None = None
    coinbase: bool = False


class TransactionTable(QAbstractTableModel):
    headers = ('Transaction ID', 'Total out (XBT)', 'Inputs', 'Outputs', 'Size', 'Fee (XBT)')

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = ()

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.headers[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        column = index.column()
        tx = self.rows[index.row()]
        if role == Qt.TextAlignmentRole and column:
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.ToolTipRole:
            if column == 1:
                return 'Total paid to all outputs, including any change.'
            if column == 4 and tx.vsize is not None:
                return f'{tx.vsize:,} virtual bytes'
            if column == 5 and tx.fee is None:
                return 'Block reward transaction' if tx.coinbase else 'Fee unavailable from the node'
        if role in (Qt.DisplayRole, Qt.ToolTipRole):
            return (
                tx.txid, f'{tx.total:,.8f}' if tx.total is not None else '—',
                'Coinbase' if tx.coinbase else f'{tx.inputs:,}' if tx.inputs is not None else '—',
                f'{tx.outputs:,}' if tx.outputs is not None else '—',
                f'{tx.size:,} B' if tx.size is not None else '—',
                f'{tx.fee:,.8f}' if tx.fee is not None else '—',
            )[column]
        return None


def read_block_details(rpc, block_hash):
    block = rpc.call('getblock', block_hash, 2)
    transactions = block.get('rawtx') or block.get('tx') or []
    if not transactions or not isinstance(transactions[0], dict):
        raise ValueError('Coinbase transaction unavailable.')
    summaries = []
    for tx in transactions:
        inputs, outputs = tx.get('vin', []), tx.get('vout', [])
        amounts = [output['value'] for output in outputs if 'value' in output]
        total = sum((Decimal(str(amount)) for amount in amounts), Decimal())
        fee = tx.get('fee')
        summaries.append(TransactionSummary(
            tx['txid'], total if len(amounts) == len(outputs) else None, len(inputs), len(outputs),
            tx.get('size'), tx.get('vsize'), Decimal(str(fee)) if fee is not None else None,
            bool(inputs and 'coinbase' in inputs[0]),
        ))
    return coinbase_attribution(transactions[0]), tuple(summaries)


class RecentBlocks:
    def __init__(self, rpc, tip, cached, mining_history=None):
        self.rpc = rpc
        self.tip = tip
        self.cached = {item['hash']: item for item in cached}
        self.mining_history = mining_history

    def snapshot(self):
        block_hash = self.tip
        blocks = []
        mined_hashes = read_mined_blocks(self.mining_history) if self.mining_history else None
        for _ in range(RECENT_BLOCKS):
            if not block_hash or block_hash == '0' * 64:
                break
            try:
                block = self.cached.get(block_hash) or self.read_block(block_hash)
            except (OSError, ValueError, RuntimeError):
                return self.tip, blocks, 'Some recent blocks could not be read. Retrying on the next refresh.'
            if mined_hashes is not None:
                block = dict(block, locally_mined=block_hash in mined_hashes)
            blocks.append(block)
            block_hash = block.get('previousblockhash')
        return self.tip, blocks, ''

    def read_block(self, block_hash):
        try:
            block = self.rpc.call('getblock', block_hash, 1)
            return dict(block, tx_count=len(block.get('tx', [])))
        except (OSError, ValueError, RuntimeError):
            pass
        block = self.rpc.call('getblockheader', block_hash)
        if isinstance(self.rpc, LocalRPC):
            return block
        try:
            stats = self.rpc.call('getblockstats', block_hash, ['txs', 'total_size'])
            block.update(tx_count=stats['txs'], size=stats['total_size'])
        except (OSError, ValueError, RuntimeError, KeyError):
            pass
        return block


class BlockCard(QPushButton):
    def __init__(self, block):
        super().__init__()
        self.setObjectName('ExplorerBlock')
        self.setCheckable(True)
        self.setCursor(Qt.OpenHandCursor)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setFixedHeight(CARD_HEIGHT)
        self.setAccessibleName(f"Block {block['height']:,}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 8, 11, 12)
        layout.setSpacing(3)
        header = QHBoxLayout()
        height = self.make_label(f"#{block['height']:,}", 'font-size: 20px; font-weight: bold; color: #edf5ff;')
        self.logo = self.make_label('')
        self.logo.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.logo.hide()
        header.addWidget(height, 1)
        header.addWidget(self.logo)
        layout.addLayout(header)
        layout.addWidget(self.make_label(datetime.fromtimestamp(block['time']).strftime('%b %d · %H:%M:%S')))
        size = f"{block['size']/1000:,.1f} kB" if 'size' in block else 'Size unavailable'
        count = f"{block['tx_count']:,} tx" if 'tx_count' in block else 'Tx count unavailable'
        layout.addWidget(self.make_label(f'{count} · {size}'))
        self.reward = self.make_label('', 'font-size: 14px; font-weight: bold; color: #8de3bb;')
        layout.addWidget(self.reward)
        self.miner = self.make_label('')
        self.pool = self.make_label('')
        layout.addWidget(self.miner)
        layout.addWidget(self.pool)
        self.timestamp = block['time']
        self.age = self.make_label('', 'font-size: 14px; color: #becddd;')
        layout.addWidget(self.age)
        self.refresh_age(time.time())
        self.set_mined(bool(block.get('locally_mined')))
        self.set_attribution(block)

    def refresh_age(self, now):
        self.age.setText(block_age(self.timestamp, now))

    def make_label(self, text, style=''):
        label = QLabel(text, self)
        label.setTextFormat(Qt.PlainText)
        label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        label.setAttribute(Qt.WA_TransparentForMouseEvents)
        label.setStyleSheet('background: transparent; font-size: 13px; ' + style)
        return label

    def set_attribution(self, block):
        attribution = block.get('attribution')
        if attribution:
            miner, pool, _, _, _, total = attribution
            self.reward.setText(f'{total:,.8f} XBT')
            self.miner.setText('Miner ' + (miner or 'unknown'))
            self.pool.setText(pool or 'Pool unknown')
            filename = POOL_LOGOS.get(pool.casefold())
            if filename:
                icon = QIcon(str(LOGO_DIR / (filename + '.svg'))).pixmap(QSize(25, 25))
                if not icon.isNull():
                    self.logo.setFixedSize(25, 25)
                    self.logo.setPixmap(icon)
                    self.logo.show()
        else:
            self.reward.setText('Coinbase unavailable' if 'attribution' in block else 'Loading coinbase…')
            self.miner.clear()
            self.pool.clear()
        self.update_tooltip()

    def set_mined(self, mined):
        if self.property('locallyMined') == mined:
            return
        self.setProperty('locallyMined', mined)
        color = '#ffda81' if mined else '#8de3bb'
        self.reward.setStyleSheet(f'background: transparent; font-size: 14px; font-weight: bold; color: {color};')
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()
        self.update_tooltip()

    def update_tooltip(self):
        title = self.accessibleName()
        if self.property('locallyMined'):
            title += ' · Found by your DATUM gateway'
        self.setToolTip('\n'.join((title, self.reward.text(), self.miner.text(), self.pool.text())).rstrip())


class BlockStrip(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFixedHeight(CARD_HEIGHT + 6)
        strip = QWidget()
        self.cards = QHBoxLayout(strip)
        self.cards.setContentsMargins(0, 2, 0, 4)
        self.cards.setSpacing(CARD_SPACING)
        self.cards.setAlignment(Qt.AlignLeft)
        self.setWidget(strip)
        self.press_x = None
        self.press_offset = 0
        self.dragging = False

    def add_card(self, card):
        self.cards.addWidget(card)
        card.installEventFilter(self)

    def clear_cards(self):
        self.press_x = None
        self.dragging = False
        while self.cards.count():
            card = self.cards.takeAt(0).widget()
            card.hide()
            card.deleteLater()

    def resize_cards(self):
        width = self.viewport().width()
        usable = max(VISIBLE_BLOCKS, width - CARD_SPACING * (VISIBLE_BLOCKS - 1))
        base, extra = divmod(usable, VISIBLE_BLOCKS)
        for index in range(self.cards.count()):
            self.cards.itemAt(index).widget().setFixedWidth(base + (index % VISIBLE_BLOCKS < extra))
        self.cards.activate()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resize_cards()

    def eventFilter(self, card, event):
        kind = event.type()
        scroll = self.horizontalScrollBar()
        if kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self.press_x = event.globalX()
            self.press_offset = scroll.value()
            self.dragging = False
        elif kind == QEvent.MouseMove and self.press_x is not None and event.buttons() & Qt.LeftButton:
            delta = event.globalX() - self.press_x
            if self.dragging or abs(delta) >= QApplication.startDragDistance():
                self.dragging = True
                card.setDown(False)
                card.setCursor(Qt.ClosedHandCursor)
                scroll.setValue(self.press_offset - delta)
                return True
        elif kind == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
            self.press_x = None
            if self.dragging:
                self.dragging = False
                card.setCursor(Qt.OpenHandCursor)
                return True
        return super().eventFilter(card, event)


class BlockExplorer(QWidget):
    pageChanged = pyqtSignal()
    blockSelected = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.blocks = []
        self.cards = {}
        self.anchor = None
        self.history = []
        self.loaded_tip = None
        self.selected_hash = None
        self.tip_height = None
        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        heading = QLabel('Blocks')
        heading.setStyleSheet('font-size: 23px; font-weight: bold;')
        header.addWidget(heading)
        header.addStretch()
        self.newer = QPushButton('← Newer')
        self.older = QPushButton('Older →')
        self.newer.clicked.connect(self.previous_page)
        self.older.clicked.connect(self.next_page)
        header.addWidget(self.newer)
        header.addWidget(self.older)
        layout.addLayout(header)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.strip = BlockStrip()
        layout.addWidget(self.strip)
        self.setStyleSheet("""
            QPushButton#ExplorerBlock {
                background: #202d3a;
                border: 1px solid #3e5570;
                border-bottom: 5px solid #141d26;
                border-radius: 8px;
                padding: 0;
            }
            QPushButton#ExplorerBlock:hover { background: #2b3d50; }
            QPushButton#ExplorerBlock:checked, QPushButton#ExplorerBlock:focus {
                background: #2c4053;
                border-color: #82b4e4;
                border-bottom-color: #456c90;
            }
            QPushButton#ExplorerBlock[locallyMined="true"] {
                background: #514019;
                border-color: #d8aa48;
                border-bottom-color: #8c6726;
            }
            QPushButton#ExplorerBlock[locallyMined="true"]:hover,
            QPushButton#ExplorerBlock[locallyMined="true"]:checked,
            QPushButton#ExplorerBlock[locallyMined="true"]:focus {
                background: #685320;
                border-color: #ffdc83;
                border-bottom-color: #c18d32;
            }
        """)

        self.difficulty = QLabel()
        self.difficulty.setTextFormat(Qt.PlainText)
        self.difficulty.setWordWrap(True)
        self.difficulty.setToolTip('The estimate projects the observed block pace through the end of the local difficulty period.')
        self.difficulty.setStyleSheet('font-size: 17px; font-weight: bold; padding: 8px; background: #202d3a;')
        self.detail = QLabel()
        self.detail.setStyleSheet('font-size: 16px;')
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.detail)
        self.attribution = QLabel()
        self.attribution.setTextFormat(Qt.PlainText)
        self.attribution.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.attribution.setWordWrap(True)
        self.attribution.setStyleSheet('font-size: 17px; padding: 6px;')
        layout.addWidget(self.attribution)
        layout.addWidget(self.difficulty)
        search_row = QHBoxLayout()
        transactions_label = QLabel('Transactions')
        transactions_label.setStyleSheet('font-size: 16px; font-weight: bold;')
        search_row.addWidget(transactions_label)
        self.transaction_search = QLineEdit()
        self.transaction_search.setPlaceholderText('Search transaction IDs in this block')
        self.transaction_search.setAccessibleName('Search transaction IDs in the selected block')
        self.transaction_search.setClearButtonEnabled(True)
        search_row.addWidget(self.transaction_search, 1)
        self.transaction_matches = QLabel()
        search_row.addWidget(self.transaction_matches)
        layout.addLayout(search_row)
        self.transactions = QTableView()
        self.transaction_model = TransactionTable(self.transactions)
        self.transactions.setModel(self.transaction_model)
        self.transactions.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.transactions.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.transactions.setAlternatingRowColors(True)
        self.transactions.setStyleSheet('''
            QTableView {
                background-color: #15181c;
                alternate-background-color: #20252b;
                selection-background-color: #354d67;
                selection-color: #f4f8ff;
            }
        ''')
        self.transactions.verticalHeader().hide()
        self.transactions.verticalHeader().setDefaultSectionSize(30)
        tx_header = self.transactions.horizontalHeader()
        tx_header.setSectionResizeMode(QHeaderView.ResizeToContents)
        tx_header.setSectionResizeMode(0, QHeaderView.Stretch)
        tx_header.setResizeContentsPrecision(50)
        self.transactions.setMinimumHeight(94)
        layout.addWidget(self.transactions, 1)
        self.transaction_rows = ()
        self.transaction_search.textChanged.connect(self.filter_transactions)
        self.age_timer = QTimer(self)
        self.age_timer.timeout.connect(self.refresh_ages)
        self.age_timer.start(15000)
        self.reset()

    def reset(self):
        self.anchor = None
        self.history.clear()
        self.tip_height = None
        self.strip.horizontalScrollBar().setValue(0)
        self.set_blocks(None, [])
        self.status.setText('Waiting for the node’s current block.')
        self.difficulty.setText('Waiting for difficulty-period data…')

    def show_ibd(self):
        self.status.setText('Explorer is paused during initial block download.')
        self.detail.clear()
        self.difficulty.clear()

    def refresh_ages(self):
        if self.isVisible():
            now = time.time()
            for card in self.cards.values():
                card.refresh_age(now)

    def show_difficulty(self, result, network):
        if network == 'regtest':
            self.difficulty.setText('Regtest · Difficulty stays fixed')
        elif result is None:
            self.difficulty.setText('Difficulty-period data unavailable')
        else:
            start, intervals, average, change = result
            pace = 'Waiting for elapsed block time'
            if average is not None:
                minutes, seconds = divmod(round(average), 60)
                pace = f'Average block time  {minutes:,}m {seconds:02d}s'
            projected = 'Projection unavailable'
            if change is not None:
                magnitude = abs(change)
                projected = ('No change projected' if magnitude < 0.005 else
                             f'Projected difficulty  {change:+.2f}% {"increase" if change > 0 else "decrease"}')
            self.difficulty.setText(f'{pace}   ·   {projected}\n'
                                    f'Local difficulty period  {start:,}–{start + RETARGET_BLOCKS - 1:,}'
                                    f'   ·   {intervals:,} block intervals observed')

    def next_page(self):
        self.history.append(self.anchor)
        self.anchor = self.blocks[-1]['previousblockhash']
        self.change_page()

    def previous_page(self):
        self.anchor = self.history.pop()
        self.change_page()

    def change_page(self):
        self.loaded_tip = None
        self.strip.horizontalScrollBar().setValue(0)
        self.newer.setEnabled(False)
        self.older.setEnabled(False)
        self.status.setText('Loading blocks…')
        self.pageChanged.emit()

    def set_blocks(self, tip, blocks, warning=''):
        same_cards = [block['hash'] for block in blocks] == [block['hash'] for block in self.blocks]
        self.blocks = blocks
        self.loaded_tip = None if warning else tip
        self.newer.setEnabled(bool(self.history))
        previous = blocks[-1].get('previousblockhash') if blocks else None
        self.older.setEnabled(bool(previous and previous != '0' * 64))
        summary = 'No blocks available.'
        if blocks:
            summary = '  ·  '.join((f"{blocks[0]['height']:,}–{blocks[-1]['height']:,}",
                                    'Drag to slide', 'Local time', 'Coinbase totals include fees'))
        self.status.setText(warning or summary)
        if not same_cards:
            self.strip.clear_cards()
            self.cards.clear()
            for block in blocks:
                card = BlockCard(block)
                block_hash = block['hash']
                card.clicked.connect(lambda _, h=block_hash: self.select_block(h))
                self.strip.add_card(card)
                self.cards[block_hash] = card
            self.strip.resize_cards()
        else:
            for block in blocks:
                self.cards[block['hash']].set_mined(bool(block.get('locally_mined')))
        selected = self.selected_hash if self.selected_hash in self.cards else blocks[0]['hash'] if blocks else None
        self.select_block(selected)

    def select_block(self, block_hash):
        self.selected_hash = block_hash
        for hash_value, card in self.cards.items():
            card.setChecked(hash_value == block_hash)
        self.show_selection()
        self.blockSelected.emit()

    def selected_block(self):
        return next((block for block in self.blocks if block['hash'] == self.selected_hash), None)

    def set_mined_blocks(self, hashes):
        selected_changed = False
        for block in self.blocks:
            block_hash = block['hash']
            mined = block_hash in hashes
            if bool(block.get('locally_mined')) == mined:
                continue
            block['locally_mined'] = mined
            self.cards[block_hash].set_mined(mined)
            selected_changed |= block_hash == self.selected_hash
        if selected_changed:
            self.show_attribution(self.selected_block())

    def show_selection(self):
        block = self.selected_block()
        rows = ()
        if block:
            rows = block.get('transaction_details') or tuple(TransactionSummary(txid) for txid in block.get('tx', ()))
        if rows != self.transaction_rows:
            self.transaction_rows = rows
            self.filter_transactions()
        self.transaction_search.setEnabled(bool(rows))
        if block is None:
            self.detail.setText('Select a block to see its details.')
            self.attribution.clear()
            return
        confirmations = self.tip_height - block['height'] + 1 if self.tip_height is not None else block.get('confirmations')
        summary = f"Block {block['height']:,}"
        if confirmations is not None and confirmations > 0:
            summary += f' · {confirmations:,} confirmation' + ('s' if confirmations != 1 else '')
        summary += ' · ' + datetime.fromtimestamp(block['time']).strftime('%Y-%m-%d %H:%M:%S')
        self.detail.setText(f'{summary} · {len(rows):,} transactions' if rows else f'{summary} · Transaction IDs unavailable')
        self.show_attribution(block)

    def filter_transactions(self):
        query = self.transaction_search.text().strip().lower()
        matches = [tx for tx in self.transaction_rows if query in tx.txid.lower()]
        self.transaction_model.set_rows(matches)
        self.transaction_matches.setText(f'{len(matches):,} of {len(self.transaction_rows):,}' if query else '')

    def set_block_details(self, block_hash, details):
        for block in self.blocks:
            if block['hash'] == block_hash:
                block['attribution'], block['transaction_details'] = details if details else (None, ())
                self.cards[block_hash].set_attribution(block)
                if block_hash == self.selected_hash:
                    self.show_selection()
                break

    def show_attribution(self, block):
        badge = 'Found by your DATUM gateway\n' if block.get('locally_mined') else ''
        if 'attribution' not in block:
            self.attribution.setText(badge + 'Loading miner and pool from coinbase…')
            return
        if block['attribution'] is None:
            self.attribution.setText(badge + 'Miner and pool unavailable · coinbase could not be read.')
            return
        miner, pool, tag, address, outputs, total = block['attribution']
        lines = [f'Miner tag  {miner or "Unknown"}    ·    Pool tag  {pool or "Unknown"}',
                 f'Coinbase incl. fees  {total:,.8f} XBT']
        if tag:
            lines.append(f'Coinbase tag  {tag}')
        if address:
            lines.append(f'Coinbase payout  {address}')
        elif outputs:
            lines.append(f'Coinbase payouts  {outputs:,} outputs')
        self.attribution.setText(badge + '\n'.join(lines))
