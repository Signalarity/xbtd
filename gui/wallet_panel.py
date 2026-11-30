"""Native descriptor and local-signing wallet interface."""
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal

from PyQt5.QtGui import QColor, QPainter, QPixmap
from PyQt5.QtCore import QObject, QRunnable, QTimer, Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
    QSpinBox, QTabBar, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from core import LocalRPC
from node_visuals import Chart, GOLD, maturity_groups
from payment_qr import PaymentScanner
from psbt_qr import psbt_qr_frames
from wallet_keys import (
    key_metadata, key_path, local_wallet_name, make_mnemonic, qr_matrix,
    run_signer, unlock_key, verified_mnemonic, write_key,
)

WALLET_NAME = 'xbtd-desktop'
SEED_ENTRY = '@seed'
BALANCE_CATEGORIES = ('confirmed', 'pending', 'immature')


def format_balance(amount):
    if amount.is_zero():
        return '0 XBT'
    value = format(amount, 'f')
    if '.' in value:
        value = value.rstrip('0').rstrip('.')
    return f'{value} XBT'


def reused_addresses(outputs, transactions):
    observed = defaultdict(set)
    for collection in (outputs, (row for row in transactions if row['category'] in {'receive', 'generate', 'immature'})):
        for row in collection:
            address = row.get('address')
            if address:
                observed[address].add((row['txid'], row['vout']))
    return {address: len(outpoints) for address, outpoints in observed.items() if len(outpoints) > 1}


class WalletSignals(QObject):
    finished = pyqtSignal(object, str)


class WalletRequest(QRunnable):
    def __init__(self, operation):
        super().__init__()
        self.operation = operation
        self.signals = WalletSignals()

    def run(self):
        try:
            result = self.operation()
        except Exception as error:
            self.signals.finished.emit(None, str(error))
        else:
            self.signals.finished.emit(result, '')


class WalletPanel(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.busy = False
        self.bound_rpc = None
        self.wallet_name = WALLET_NAME
        self.local_wallets = {}
        self.node_wallets = set()
        self.history_rows = []
        layout = QVBoxLayout(self)
        self.note = QLabel('Enable descriptor wallets in Settings and start the local xbtd node.')
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.PlainText)
        layout.addWidget(self.note)
        wallets = QHBoxLayout()
        self.wallet_picker = QComboBox()
        self.wallet_picker.activated.connect(self.wallet_selected)
        wallets.addWidget(self.wallet_picker, 1)
        self.new_button = self.button(wallets, 'Create wallet', lambda: self.create_wallet(False))
        self.restore_button = self.button(wallets, 'Open from seed phrase', lambda: self.create_wallet(True))
        layout.addLayout(wallets)
        self.wallet_tabs = QTabBar()
        self.wallet_tabs.setExpanding(False)
        self.wallet_tabs.setTabsClosable(True)
        self.wallet_tabs.currentChanged.connect(self.wallet_tab_selected)
        self.wallet_tabs.tabCloseRequested.connect(self.close_wallet_tab)
        layout.addWidget(self.wallet_tabs)
        self.open_wallet_tab(WALLET_NAME, refresh=False)
        self.balance = QLabel('Balance  —')
        self.balance.setObjectName('Title')
        layout.addWidget(self.balance)
        self.balance_breakdown = QLabel('Confirmed  —     Pending  —     Immature  —')
        self.balance_breakdown.setWordWrap(True)
        layout.addWidget(self.balance_breakdown)
        buttons = QHBoxLayout()
        self.refresh_button = self.button(buttons, 'Refresh', self.refresh)
        self.import_button = self.button(buttons, 'Import wallet data', self.import_descriptor)
        self.receive_button = self.button(buttons, 'New receive address', self.receive)
        self.prepare_button = self.button(buttons, 'Prepare send', lambda: self.prepare_send())
        self.broadcast_button = self.button(buttons, 'Relay signed transaction', self.broadcast)
        buttons.addStretch()
        layout.addLayout(buttons)
        address_row = QHBoxLayout()
        self.address = QLineEdit()
        self.address.setReadOnly(True)
        self.address.setPlaceholderText('New receive address')
        address_row.addWidget(self.address)
        self.copy_button = self.button(address_row, 'Copy address', self.copy_address)
        self.qr_button = self.button(address_row, 'Show QR', self.show_receive_qr)
        layout.addLayout(address_row)
        self.history = QTableWidget(0, 5)
        self.history.setHorizontalHeaderLabels(['Date', 'Type', 'Net XBT', 'Status', 'Transaction ID'])
        self.history.cellDoubleClicked.connect(self.show_history_item)
        self.history.setEditTriggers(QTableWidget.NoEditTriggers)
        self.history.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.history.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.wallet_views = QTabWidget()
        self.wallet_views.addTab(self.history, 'Transaction history')
        outputs_view = QWidget()
        outputs_layout = QVBoxLayout(outputs_view)
        self.outputs_note = QLabel()
        self.outputs_note.setWordWrap(True)
        self.checked_outputs = {}
        self.output_choices = {}
        outputs_layout.addWidget(self.outputs_note)
        self.outputs = QTableWidget(0, 7)
        self.outputs.setHorizontalHeaderLabels(['Select', 'Amount (XBT)', 'Source', 'Status', 'Confirmations', 'Outpoint', 'Address reuse'])
        self.outputs.setEditTriggers(QTableWidget.NoEditTriggers)
        self.outputs.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.outputs.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        self.outputs.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.outputs.setColumnWidth(0, 96)
        self.outputs.verticalHeader().setDefaultSectionSize(34)
        outputs_layout.addWidget(self.outputs)
        coin_control = QHBoxLayout()
        self.selection_label = QLabel()
        coin_control.addWidget(self.selection_label, 1)
        self.send_selected_button = self.button(coin_control, 'Send selected', self.send_selected)
        outputs_layout.addLayout(coin_control)
        self.wallet_views.addTab(outputs_view, 'Unspent outputs')
        maturity_view = QWidget()
        maturity_layout = QVBoxLayout(maturity_view)
        self.maturity_chart = Chart(count_axis=True)
        self.maturity_chart.setMinimumHeight(170)
        maturity_layout.addWidget(self.maturity_chart)
        self.maturity_detail = QLabel()
        self.maturity_detail.setWordWrap(True)
        maturity_layout.addWidget(self.maturity_detail)
        maturity_layout.addStretch()
        self.wallet_views.addTab(maturity_view, 'Maturity timeline')
        layout.addWidget(self.wallet_views, 1)
        self.sync_controls()

    def button(self, row, title, action):
        button = QPushButton(title)
        button.clicked.connect(action)
        row.addWidget(button)
        return button

    def active_rpc(self):
        return self.window.rpc if isinstance(self.window.rpc, LocalRPC) else None

    def wallet_label(self, name):
        if name == WALLET_NAME:
            return 'Watch-only wallet'
        return self.local_wallets.get(name, name)

    def replace_wallet_choices(self):
        rpc = self.active_rpc()
        self.local_wallets = key_metadata(rpc.profile, rpc.network) if rpc else {}
        self.wallet_picker.clear()
        self.wallet_picker.addItem('Open wallet…')
        for name in sorted({WALLET_NAME} | self.local_wallets.keys() | self.node_wallets, key=self.wallet_label):
            self.wallet_picker.addItem(self.wallet_label(name), name)
        self.wallet_picker.insertSeparator(self.wallet_picker.count())
        self.wallet_picker.addItem('Open from seed phrase…', SEED_ENTRY)

    def open_wallet_tab(self, name, refresh=True):
        index = next((i for i in range(self.wallet_tabs.count()) if self.wallet_tabs.tabData(i) == name), -1)
        self.wallet_tabs.blockSignals(True)
        if index < 0:
            index = self.wallet_tabs.addTab(self.wallet_label(name))
            self.wallet_tabs.setTabData(index, name)
            self.wallet_tabs.setTabToolTip(index, name)
        self.wallet_tabs.setCurrentIndex(index)
        self.wallet_tabs.blockSignals(False)
        if refresh:
            self.wallet_tab_selected(index)
        else:
            self.wallet_name = name

    def close_wallet_tab(self, index):
        if self.busy or not 0 <= index < self.wallet_tabs.count():
            return
        if self.wallet_tabs.count() == 1:
            if self.wallet_tabs.tabData(index) == WALLET_NAME:
                return
            self.open_wallet_tab(WALLET_NAME)
        self.wallet_tabs.removeTab(index)

    def wallet_tab_selected(self, index):
        if not self.busy and index >= 0:
            self.wallet_name = self.wallet_tabs.tabData(index)
            self.clear_wallet_data()
            self.sync_controls()
            self.refresh()

    def clear_wallet_data(self):
        self.show_balance(None)
        self.address.clear()
        self.history_rows = []
        self.history.setRowCount(0)
        self.outputs.setRowCount(0)
        self.checked_outputs.clear()
        self.output_choices.clear()
        self.outputs_note.clear()
        self.maturity_chart.show_bars((), 'Waiting for wallet data…')
        self.maturity_detail.clear()

    def wallet_selected(self, index):
        name = self.wallet_picker.itemData(index)
        self.wallet_picker.setCurrentIndex(0)
        if self.busy or name is None:
            return
        if name == SEED_ENTRY:
            self.create_wallet(True)
        else:
            self.open_wallet_tab(name)

    def sync_controls(self):
        rpc = self.active_rpc()
        if rpc is not self.bound_rpc:
            self.bound_rpc = rpc
            self.node_wallets.clear()
            self.replace_wallet_choices()
            self.wallet_tabs.blockSignals(True)
            while self.wallet_tabs.count():
                self.wallet_tabs.removeTab(0)
            self.wallet_tabs.blockSignals(False)
            self.open_wallet_tab(WALLET_NAME, refresh=False)
            self.clear_wallet_data()
            self.note.setText('Create a wallet or import public data to start tracking.'
                              if rpc else 'Enable descriptor wallets in Settings and start the local xbtd node.')
        active = rpc is not None and not self.busy
        for button in (self.refresh_button, self.import_button, self.receive_button, self.prepare_button,
                       self.broadcast_button, self.new_button, self.restore_button, self.wallet_picker, self.wallet_tabs):
            button.setEnabled(active)
        self.import_button.setEnabled(active and self.wallet_name == WALLET_NAME)
        self.update_selection()
        self.copy_button.setEnabled(active and bool(self.address.text()))
        self.qr_button.setEnabled(active and bool(self.address.text()))

    def request(self, operation, completed, message='Reading local xbtd wallet…'):
        rpc = self.active_rpc()
        if rpc is None or self.busy:
            return
        self.busy = True
        self.note.setText(message)
        self.sync_controls()
        task = WalletRequest(lambda: operation(rpc))

        def finished(result, error):
            self.busy = False
            self.sync_controls()
            if self.active_rpc() is not rpc:
                return
            if error:
                self.note.setText(error if 'Method not found' not in error
                                  else 'Enable descriptor wallets in Settings and restart xbtd.')
                return
            completed(result)

        task.signals.finished.connect(finished, Qt.QueuedConnection)
        self.window.thread_pool.start(task)

    def wallet(self, rpc, method, *arguments, wallet_name=None):
        return rpc.wallet_call(wallet_name or self.wallet_name, method, *arguments)

    def refresh(self):
        name = self.wallet_name

        def read(rpc):
            directory = rpc.call('listwalletdir')['wallets']
            names = {item['name'] for item in directory}
            return names, self.summary(rpc, name, names)

        def display(result):
            names, summary = result
            self.node_wallets = names
            self.replace_wallet_choices()
            self.show_summary(summary)

        self.request(read, display)

    def summary(self, rpc, name, directory=None):
        if name not in rpc.call('listwallets'):
            if directory is None:
                directory = {item['name'] for item in rpc.call('listwalletdir')['wallets']}
            if name not in directory:
                return None
            rpc.call('loadwallet', name, True)
        return self.wallet(rpc, 'xbtd_walletsummary', wallet_name=name)

    def show_balance(self, summary):
        if summary is None:
            self.balance.setText('Balance  —')
            amounts = dict.fromkeys(BALANCE_CATEGORIES, '—')
        else:
            balances = {key: Decimal(str(summary[key])) for key in BALANCE_CATEGORIES}
            self.balance.setText(f'Balance  {format_balance(sum(balances.values()))}')
            amounts = {key: format_balance(value) for key, value in balances.items()}
        self.balance_breakdown.setText('     '.join(f'{key.title()}  {amount}' for key, amount in amounts.items()))

    def show_summary(self, summary):
        self.show_balance(summary)
        if summary is None:
            self.note.setText('No watch data saved. Create a wallet, recover one, or import public data.')
            return
        note = f'Wallet checked through block {summary["height"]:,} · {summary["descriptors"]} public descriptor(s)'
        if 'history_start' in summary:
            note += f' · History from block {summary["history_start"]:,}'
        if summary.get('recovered_outputs'):
            note += f' · Includes {summary["recovered_outputs"]} unspent outputs recovered from chainstate'
        self.note.setText(note)
        self.show_outputs(summary.get('outputs'), summary['transactions'])
        self.show_maturity(summary['height'], summary.get('outputs', ()))
        groups = {}
        for row in reversed(summary['transactions']):
            groups.setdefault(row['txid'], []).append(row)
        self.history_rows = sorted(groups.values(), key=lambda rows: (rows[0]['confirmations'] == 0, rows[0].get('time', 0)), reverse=True)
        self.history.setRowCount(len(self.history_rows))
        for index, rows in enumerate(self.history_rows):
            first = rows[0]
            gross = sum((Decimal(str(row['amount'])) for row in rows), Decimal(0))
            categories = {row['category'] for row in rows}
            category = 'Sent' if 'send' in categories else 'Mining reward' if categories & {'generate', 'immature'} else 'Received'
            confirmations = first['confirmations']
            status = 'Immature' if 'immature' in categories else f'{confirmations:,} conf.' if confirmations else 'Pending'
            timestamp = first.get('time')
            date = datetime.fromtimestamp(timestamp).strftime('%Y-%m-%d %H:%M') if timestamp else '—'
            values = date, category, f'{gross:+.8f}', status, first['txid']
            for column, value in enumerate(values):
                self.history.setItem(index, column, QTableWidgetItem(str(value)))

    def show_outputs(self, outputs, transactions):
        reuse = reused_addresses(outputs or (), transactions)
        self.output_choices.clear()
        self.outputs.setRowCount(0)
        if outputs is None:
            self.outputs_note.setText('Unspent output details require an updated xbtd daemon.')
        elif outputs:
            self.outputs_note.setText('Check the outputs you want to use, then choose Send selected.')
        else:
            self.outputs_note.setText('No unspent outputs for this wallet.')
        self.outputs.setRowCount(len(outputs or ()))
        for index, output in enumerate(outputs or ()):
            confirmations = output['confirmations']
            required = output.get('maturity_required')
            coinbase = output['coinbase']
            status = output['status'].capitalize()
            if coinbase and output['status'] == 'confirmed':
                status = 'Mature'
            elif status == 'Immature' and required:
                status = f'Immature · {required-confirmations:,} blocks to current threshold'
            depth = f'{confirmations:,} / {required:,}' if required else f'{confirmations:,}'
            amount = Decimal(output['amount_sats']).scaleb(-8)
            outpoint = f'{output["txid"]}:{output["vout"]}'
            if output.get('selectable'):
                self.output_choices[outpoint] = output['amount_sats']
                check = QCheckBox('Select')
                check.setAccessibleName(f'Select output {outpoint}')
                check.setStyleSheet('QCheckBox { padding: 0 5px; spacing: 7px; }'
                                    'QCheckBox::indicator { width: 21px; height: 21px; }'
                                    'QCheckBox::indicator:unchecked { border: 2px solid #91a9c0; '
                                    'border-radius: 4px; background: #152334; }')
                check.setChecked(outpoint in self.checked_outputs)
                check.toggled.connect(lambda checked, key=outpoint: self.output_checked(key, checked))
                self.outputs.setCellWidget(index, 0, check)
            else:
                unavailable = QTableWidgetItem('—')
                unavailable.setTextAlignment(Qt.AlignCenter)
                unavailable.setToolTip('Sending requires a confirmed, mature native SegWit output with its funding transaction available.')
                self.outputs.setItem(index, 0, unavailable)
            address = output['address']
            count = reuse.get(address)
            values = f'{amount:.8f}', 'Coinbase payout' if coinbase else 'Transaction', status, depth, outpoint, 'Reused' if count else '—'
            for column, value in enumerate(values, 1):
                item = QTableWidgetItem(value)
                item.setToolTip(address if column == 5 else value)
                if column == 6:
                    item.setToolTip(f'{count} distinct outputs paid this address in available wallet data.'
                                    if count else 'Address reuse has not been observed in available wallet data.')
                    if count:
                        item.setForeground(QColor('#f6c76c'))
                self.outputs.setItem(index, column, item)
        self.checked_outputs = {key: amount for key, amount in self.output_choices.items() if key in self.checked_outputs}
        self.update_selection()

    def show_maturity(self, height, outputs):
        rows = maturity_groups(height, outputs)
        bars = [(f'{first:,}' + ('+' if first != last else ''), count, GOLD)
                for _, count, first, last in rows]
        self.maturity_chart.show_bars(bars, 'No immature coinbase payouts with a reported threshold.')
        lines = ['Earliest spend block under the wallet’s current maturity policy. A + marks a range of blocks.']
        for amount, count, first, last in rows:
            blocks = f'{first:,}' if first == last else f'{first:,}–{last:,}'
            value = Decimal(amount).scaleb(-8)
            lines.append(f'{blocks}   ·   {value:.8f} XBT   ·   {count:,} payout(s)')
        self.maturity_detail.setText(chr(10).join(lines) if rows else '')

    def output_checked(self, key, checked):
        if key not in self.output_choices:
            return
        if checked:
            self.checked_outputs[key] = self.output_choices[key]
        else:
            self.checked_outputs.pop(key, None)
        self.update_selection()

    def update_selection(self):
        count = len(self.checked_outputs)
        amount = sum(self.checked_outputs.values())
        self.selection_label.setText(f'{count:,} selected · {amount:,} sats' if count else '')
        self.send_selected_button.setEnabled(bool(self.active_rpc()) and not self.busy and 0 < count <= 250)

    def send_selected(self):
        if self.checked_outputs:
            self.prepare_send(tuple(self.checked_outputs))

    def show_history_item(self, index, _):
        if not 0 <= index < len(self.history_rows):
            return
        rows = self.history_rows[index]
        dialog = QMessageBox(self)
        dialog.setWindowTitle('Wallet transaction')
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(rows[0]['txid'])
        dialog.setDetailedText('\n'.join(
            f'{row["category"]} {row["amount"]:+.8f} XBT  {row.get("address", "")}'
            for row in rows
        ))
        dialog.exec_()

    def create_wallet(self, recover):
        rpc = self.active_rpc()
        if not rpc:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Open from seed phrase' if recover else 'Create a local wallet')
        dialog.resize(620, 300)
        form = QFormLayout(dialog)
        label = QLineEdit('Recovered wallet' if recover else 'Local wallet')
        label.setMaxLength(48)
        form.addRow('Wallet name', label)
        password = QLineEdit()
        password.setEchoMode(QLineEdit.Password)
        password.setMaxLength(256)
        form.addRow('Local password', password)
        repeat = QLineEdit()
        repeat.setEchoMode(QLineEdit.Password)
        repeat.setMaxLength(256)
        form.addRow('Repeat password', repeat)
        phrase_field = QPlainTextEdit()
        birthday_field = QLineEdit()
        if recover:
            phrase_field.setPlaceholderText('English BIP39 recovery phrase')
            form.addRow('Recovery phrase', phrase_field)
            birthday_field.setPlaceholderText('YYYY-MM-DD, or now for an unused account')
            form.addRow('Wallet birthday', birthday_field)
        note = QLabel('At least 12 characters. The local password encrypts the key file. The recovery phrase restores your wallet.')
        note.setWordWrap(True)
        note.setTextFormat(Qt.PlainText)
        form.addRow(note)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        birthday = 'now'
        while dialog.exec_():
            name, passphrase = label.text().strip(), password.text()
            try:
                if not name or len(passphrase) < 12 or passphrase != repeat.text():
                    raise ValueError('Enter a wallet name and matching passwords of at least 12 characters.')
                if recover:
                    phrase = verified_mnemonic(phrase_field.toPlainText())
                    entered = birthday_field.text().strip()
                    if entered != 'now':
                        dt = datetime.strptime(entered, '%Y-%m-%d').replace(tzinfo=timezone.utc)
                        if not 0 <= dt.timestamp() <= datetime.now(timezone.utc).timestamp():
                            raise ValueError('Enter a valid wallet birthday.')
                        birthday = int(dt.timestamp())
                else:
                    phrase = make_mnemonic()
            except ValueError as error:
                note.setText(str(error))
                continue
            break
        else:
            return
        password.clear()
        repeat.clear()
        phrase_field.clear()
        if not recover and not self.confirm_backup(phrase):
            return

        if self.active_rpc() is not rpc:
            return

        def save(server):
            info = run_signer(server.network, phrase, 'descriptor')
            wallet_name = local_wallet_name(info['account'])
            path = key_path(server.profile, wallet_name)
            if path.exists():
                existing, _ = unlock_key(server.profile, wallet_name, server.network, passphrase)
                if existing != phrase:
                    raise ValueError('A different encrypted wallet already uses this account.')
            else:
                write_key(server.profile, server.network, info['account'], name, birthday, phrase, passphrase)
            normalized = self.wallet(server, 'xbtd_walletnormalize', info['descriptor'], wallet_name=wallet_name)
            entries = [dict(desc=item['desc'], internal=item['internal'], timestamp=birthday,
                            active=True, range=[0, 999]) for item in normalized]
            self.ensure_watch_wallet(server, wallet_name)
            imported = self.wallet(server, 'importdescriptors', entries, wallet_name=wallet_name)
            for item in imported:
                if not item['success']:
                    raise RuntimeError(item['error']['message'])
            return wallet_name

        def ready(wallet_name):
            self.replace_wallet_choices()
            self.open_wallet_tab(wallet_name)

        self.request(save, ready, 'Encrypting the local wallet and registering its public descriptors…')

    def ensure_watch_wallet(self, rpc, wallet_name):
        if wallet_name in self.wallet(rpc, 'listwallets', wallet_name=wallet_name):
            return
        directory = self.wallet(rpc, 'listwalletdir', wallet_name=wallet_name)['wallets']
        if any(item['name'] == wallet_name for item in directory):
            self.wallet(rpc, 'loadwallet', wallet_name, True, wallet_name=wallet_name)
        else:
            self.wallet(rpc, 'createwallet', wallet_name, True, True, '', True, True, True, False, wallet_name=wallet_name)

    def confirm_backup(self, phrase):
        dialog = QDialog(self)
        dialog.setWindowTitle('Back up the recovery words')
        dialog.resize(580, 230)
        layout = QVBoxLayout(dialog)
        warning = QLabel('Write these words down in order. They can recover and spend your XBT. The local password only protects this device.')
        warning.setWordWrap(True)
        layout.addWidget(warning)
        words = phrase.split()
        numbered = QLabel('   '.join(f'{i+1}. {word}' + ('\n' if i in (3, 7) else '')
                                    for i, word in enumerate(words)))
        numbered.setTextFormat(Qt.PlainText)
        layout.addWidget(numbered)
        check = QLineEdit()
        check.setPlaceholderText('Enter the 4th and 10th words, separated by a space')
        layout.addWidget(check)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setEnabled(False)
        check.textChanged.connect(lambda text: buttons.button(QDialogButtonBox.Ok).setEnabled(text.lower().split() == [words[3], words[9]]))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        return dialog.exec_() == QDialog.Accepted

    def import_descriptor(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('Import public wallet data')
        dialog.resize(640, 260)
        form = QFormLayout(dialog)
        desc = QPlainTextEdit()
        desc.setPlaceholderText('Public wpkh descriptor, BIP84 account xpub/zpub, or address')
        form.addRow('Public wallet data', desc)
        last = QSpinBox()
        last.setRange(0, 19999)
        last.setValue(999)
        form.addRow('Last derived index', last)
        birth = QLineEdit('now')
        form.addRow('Birthday (“now” or YYYY-MM-DD)', birth)
        change = QCheckBox('Treat a single ranged descriptor as change')
        form.addRow(change)
        note = QLabel('Use “now” for a fresh account. For existing addresses, enter a birthday that predates their transactions.')
        note.setWordWrap(True)
        form.addRow(note)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        while dialog.exec_():
            text = desc.toPlainText().strip()
            birthday = birth.text().strip()
            try:
                if birthday == 'now':
                    timestamp = birthday
                elif birthday.isascii() and birthday.isdecimal():
                    timestamp = int(birthday)
                else:
                    timestamp = int(datetime.strptime(birthday, '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp())
                if isinstance(timestamp, int) and not 0 <= timestamp <= 253402300799:
                    raise ValueError
            except ValueError:
                note.setText('Enter a valid date as YYYY-MM-DD, or use “now” for a fresh account.')
                continue
            if not 1 <= len(text) <= 1024:
                note.setText('Enter one public key, address, or descriptor.')
                continue
            break
        else:
            return
        last_index, is_change = last.value(), change.isChecked()

        def save(rpc):
            normalized = self.wallet(rpc, 'xbtd_walletnormalize', text)
            entries = []
            for item in normalized:
                item = dict(item)
                ranged = item.pop('ranged')
                entry = dict(item, timestamp=timestamp, active=ranged)
                if ranged:
                    entry['range'] = [0, last_index]
                    if len(normalized) == 1:
                        entry['internal'] = is_change
                entries.append(entry)
            self.ensure_watch_wallet(rpc, WALLET_NAME)
            results = self.wallet(rpc, 'importdescriptors', entries, wallet_name=WALLET_NAME)
            failures = [result['error']['message'] for result in results if not result['success']]
            if failures:
                message = failures[0]
                if any(result['success'] for result in results):
                    message = f'Part of the wallet imported. {message}'
                raise RuntimeError(message)
            return self.summary(rpc, WALLET_NAME)

        self.request(save, self.show_summary, 'Importing public descriptor and scanning local blocks…')

    def receive(self):
        def show(address):
            self.address.setText(address)
            self.sync_controls()
            self.note.setText('New address saved. Show QR or copy the address to receive XBT.')

        name = self.wallet_name
        self.request(lambda rpc: self.wallet(rpc, 'getnewaddress', wallet_name=name), show)

    def copy_address(self):
        QApplication.clipboard().setText(self.address.text())

    def show_receive_qr(self):
        address = self.address.text()
        if not address:
            return
        try:
            matrix = qr_matrix('bitcoin:'+address)
        except ImportError:
            self.note.setText('Install the Python qrcode package to show a receive QR.')
            return
        pixmap = self.qr_pixmap(matrix)
        dialog = QDialog(self)
        dialog.setWindowTitle('Receive XBT · '+self.bound_rpc.network)
        layout = QVBoxLayout(dialog)
        code = QLabel()
        code.setPixmap(pixmap)
        code.setAlignment(Qt.AlignCenter)
        layout.addWidget(code)
        text = QLineEdit(address)
        text.setReadOnly(True)
        layout.addWidget(text)
        button = QPushButton('Copy address')
        button.clicked.connect(self.copy_address)
        layout.addWidget(button)
        dialog.exec_()

    @staticmethod
    def qr_pixmap(matrix):
        scale = max(1, 440//len(matrix))
        pixmap = QPixmap(len(matrix)*scale, len(matrix)*scale)
        pixmap.fill(Qt.white)
        painter = QPainter(pixmap)
        for y, row in enumerate(matrix):
            for x, dark in enumerate(row):
                if dark:
                    painter.fillRect(x*scale, y*scale, scale, scale, Qt.black)
        painter.end()
        return pixmap

    def show_psbt_qr(self, parent, encoded):
        try:
            frames = psbt_qr_frames(encoded)
            image = self.qr_pixmap(qr_matrix(frames[0]))
        except (ImportError, ValueError) as error:
            QMessageBox.warning(parent, 'PSBT QR unavailable', str(error))
            return
        dialog = QDialog(parent)
        dialog.setWindowTitle('Scan PSBT with hardware wallet')
        layout = QVBoxLayout(dialog)
        qr = QLabel()
        qr.setAlignment(Qt.AlignCenter)
        qr.setFixedSize(440, 440)
        layout.addWidget(qr, alignment=Qt.AlignCenter)
        label = QLabel()
        label.setAlignment(Qt.AlignCenter)
        layout.addWidget(label)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        qr.setPixmap(image)
        label.setText(f'BBQr · Frame 1 of {len(frames)}')
        timer = QTimer(dialog)
        index = 0

        def advance():
            nonlocal index
            index = (index+1) % len(frames)
            qr.setPixmap(self.qr_pixmap(qr_matrix(frames[index])))
            label.setText(f'BBQr · Frame {index+1} of {len(frames)}')

        if len(frames) > 1:
            timer.timeout.connect(advance)
            timer.start(275)
        dialog.exec_()
        timer.stop()

    def prepare_send(self, selected=()):
        dialog = QDialog(self)
        dialog.setWindowTitle('Prepare a transaction for signing')
        dialog.resize(540, 160)
        form = QFormLayout(dialog)
        destination = QLineEdit()
        address_row = QHBoxLayout()
        address_row.addWidget(destination, 1)
        amount = QLineEdit()

        def scan():
            rpc = self.active_rpc()
            if not rpc:
                return
            scanner = PaymentScanner(dialog, rpc.network)
            try:
                if scanner.exec_():
                    address, sats = scanner.payment
                    destination.setText(address)
                    amount.setText('' if sats is None else str(sats))
            finally:
                scanner.deleteLater()

        self.button(address_row, 'Scan QR', scan)
        form.addRow('Destination address', address_row)
        form.addRow('Amount in sats', amount)
        if selected:
            form.addRow('Inputs', QLabel(f'{len(selected):,} selected outputs · {sum(self.checked_outputs[key] for key in selected):,} sats'))
        rate = QSpinBox()
        rate.setRange(1, 1000)
        rate.setValue(2)
        rate.setSuffix(' sats/vB')
        form.addRow('Fee rate', rate)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if not dialog.exec_():
            return
        value = amount.text().strip()
        if not value.isascii() or not value.isdecimal() or len(value) > 16:
            self.note.setText('Enter the amount as whole satoshis.')
            return

        wallet_name = self.wallet_name

        def show(packet):
            review = QDialog(self)
            review.setWindowTitle('Review the prepared transaction')
            review.resize(630, 290)
            layout = QVBoxLayout(review)
            summary = QLabel(f'{sats:,} sats to {target}\n'
                             f'Fee: {packet["fee_sats"]:,} sats · Change: {packet["change_sats"]:,} sats')
            summary.setWordWrap(True)
            summary.setTextFormat(Qt.PlainText)
            layout.addWidget(summary)
            encoded = QPlainTextEdit()
            encoded.setPlainText(packet['psbt'])
            encoded.setReadOnly(True)
            layout.addWidget(encoded)
            row = QHBoxLayout()
            self.button(row, 'Show PSBT QR', lambda: self.show_psbt_qr(review, packet['psbt']))
            self.button(row, 'Copy PSBT', lambda: QApplication.clipboard().setText(packet['psbt']))
            if wallet_name in self.local_wallets:
                self.button(row, 'Sign locally', lambda: review.done(2))
            self.button(row, 'Close', review.reject)
            row.addStretch()
            layout.addLayout(row)
            if review.exec_() == 2:
                self.sign_locally(wallet_name, packet, target, sats)
            else:
                self.note.setText('You can sign the PSBT externally and relay the signed result here.')

        target, sats, fee_rate = destination.text().strip(), int(value), rate.value()
        method = 'xbtd_walletprepareselected' if selected else 'xbtd_walletprepare'
        inputs = (list(selected),) if selected else ()
        self.request(lambda rpc: self.wallet(rpc, method, target, sats, fee_rate, *inputs,
                                             wallet_name=wallet_name), show)

    def sign_locally(self, wallet_name, packet, target, sats):
        dialog = QDialog(self)
        dialog.setWindowTitle('Unlock for this signature')
        form = QFormLayout(dialog)
        password = QLineEdit()
        password.setMaxLength(256)
        password.setEchoMode(QLineEdit.Password)
        form.addRow('Local password', password)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if not dialog.exec_():
            password.clear()
            return
        passphrase = password.text()
        password.clear()

        def sign(rpc):
            phrase, _ = unlock_key(rpc.profile, wallet_name, rpc.network, passphrase)
            signed = run_signer(rpc.network, phrase, 'sign', psbt=packet['psbt'], address=target,
                                amount_sats=sats, fee_sats=packet['fee_sats'])
            reviewed = self.wallet(rpc, 'xbtd_walletreview', signed['hex'], wallet_name=wallet_name)
            if reviewed['decoded']['txid'] != signed['txid'] or reviewed['fee_sats'] != packet['fee_sats']:
                raise ValueError('The node’s transaction review differs from the locally signed transaction.')
            return signed['hex'], reviewed

        self.request(sign, lambda result: self.review_signed(wallet_name, *result),
                     'Unlocking locally and signing with XBT replay protection…')

    def broadcast(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('Review a signed transaction')
        dialog.resize(620, 230)
        layout = QVBoxLayout(dialog)
        body = QPlainTextEdit()
        body.setPlaceholderText('Paste a replay-protected signed PSBT or signed transaction hex')
        layout.addWidget(body)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if not dialog.exec_():
            return
        raw = ''.join(body.toPlainText().split())

        wallet_name = self.wallet_name
        self.request(lambda rpc: self.wallet(rpc, 'xbtd_walletreview', raw, wallet_name=wallet_name),
                     lambda reviewed: self.review_signed(wallet_name, raw, reviewed))

    def review_signed(self, wallet_name, raw, reviewed):
        decoded = reviewed['decoded']
        fee = reviewed['fee_sats']
        outputs = []
        for output in decoded['vout']:
            script = output['scriptPubKey']
            destination = script.get('address') or ', '.join(script.get('addresses', [])) or script.get('hex', '')
            outputs.append(f'{output["value"]:.8f} XBT to {destination}')
        confirmation = QMessageBox(self)
        confirmation.setWindowTitle('Relay this transaction?')
        confirmation.setTextFormat(Qt.PlainText)
        confirmation.setText('\n'.join(outputs + [f'Network fee: {fee:,} sats']))
        confirmation.setDetailedText(f'Transaction ID: {decoded["txid"]}')
        confirmation.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
        confirmation.setDefaultButton(QMessageBox.Cancel)
        if confirmation.exec_() == QMessageBox.Yes:
            self.request(lambda rpc: self.wallet(rpc, 'xbtd_walletbroadcast', raw, fee, wallet_name=wallet_name),
                         lambda txid: self.note.setText(f'Relayed transaction {txid}'))
        else:
            self.note.setText('Relay canceled.')
