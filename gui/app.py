#!/usr/bin/env python3
"""Native Qt desktop controller for the locally built xbtd executable."""
from __future__ import annotations
import argparse
from dataclasses import replace
from datetime import datetime, timezone
import fcntl
import hashlib
import os
import logging
import json
from pathlib import Path
import sys
import time

from PyQt5.QtCore import QLockFile, QObject, QProcess, QRunnable, QThreadPool, QTimer, Qt, pyqtSignal
from PyQt5.QtGui import QFont, QIcon
from PyQt5.QtNetwork import QLocalServer, QLocalSocket
from PyQt5.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QMainWindow, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSpinBox, QStackedWidget, QTabWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget)

from core import DEFAULT_STATE, LocalRPC, ReadOnlyKnotsRPC, NETWORKS, ROOT, Settings, load_settings, node_arguments, prepare_profile, read_credentials, save_settings

from block_explorer import BlockExplorer, RecentBlocks, read_block_details, read_difficulty_period
from datum_status import DatumStatus, FIELDS as DATUM_FIELDS, SETTINGS as DATUM_SETTINGS, read_config
from electrum_panel import ElectrumPanel
from first_run import FirstRunSetup
from mining_recorder import MiningRecorder, Recorder
from node_visuals import ActivityClient, MiningPulse, NodeActivity
from peer_globe import PeerMap
from peer_rates import PeerRates
from wallet_panel import WalletPanel
from sync_progress import SyncProgress, SyncTarget

SAVED_MINING = ROOT.parent/'build/xbtd-datum-retry/node-settings.json'
MINING_HISTORY = SAVED_MINING.with_name('mining-recorder.sqlite3')
SAVED_ARCHIVE = ROOT.parent/'build/xbtd-archive/node-settings.json'

FILTER_OPTIONS = (
    ('reject_nonstandard', 'Reject nonstandard transactions'),
    ('reject_replacement', 'Reject replace-by-fee (RBF) transactions'),
    ('blocks_only', 'Blocks only · Disable peer transaction relay'),
)
PLUMB_FILTER_OPTIONS = (
    ('reject_fake_outputs', 'Count data disguised as output hashes or keys'),
    ('reject_dead_branches', 'Count data in unreachable script branches'),
    ('reject_bare_envelopes', 'Count bare data envelopes'),
    ('reject_fake_multisig', 'Count unproven multisig keys as data'),
    ('reject_token_messages', 'Reject JSON and Omni token messages'),
)

STYLE = '''
QWidget { background:#161719; color:#dddfe2; font-family:"DejaVu Sans"; font-size:13px; }
QMainWindow { background:#111214; }
QLabel#Title { font-size:29px; font-weight:700; letter-spacing:2px; }
QLabel#Subtle { color:#969ba4; }
QLabel#Warning { background:#27231d; color:#decda9; border:1px solid #564a35; border-radius:7px; padding:12px; }
QLabel#Status { color:#e2e3e5; background:#292c31; border-radius:12px; padding:7px 14px; }
QFrame#Card { background:#202226; border:1px solid #34373d; border-radius:10px; }
QLabel#Metric { background:transparent; font-size:28px; font-weight:700; }
QLabel#MetricTitle { background:transparent; color:#a7acb5; font-size:11px; }
QPushButton { background:#2a2d32; border:1px solid #454a54; border-radius:6px; padding:9px 17px; }
QPushButton:hover { background:#3b3f47; }
QPushButton:disabled { color:#676b73; background:#202226; border-color:#303238; }
QPushButton#Primary { background:#d3d5d9; color:#141517; font-weight:700; }
QPushButton#Primary:hover { background:#f2f2f2; }
QPushButton#Primary:disabled { color:#666; background:#444; }
QTabWidget::pane { border:1px solid #34373d; border-radius:7px; }
QTabBar::tab { background:#1b1d20; color:#9298a2; padding:13px 23px; border-bottom:2px solid transparent; }
QTabBar::tab:selected { color:white; background:#25282d; border-bottom:2px solid #d3d5d9; }
QLineEdit,QSpinBox,QComboBox,QPlainTextEdit { background:#101113; border:1px solid #41454d; border-radius:5px; padding:7px; selection-background-color:#505866; }
QLineEdit:disabled,QSpinBox:disabled,QComboBox:disabled { color:#737882; }
QComboBox QAbstractItemView { background:#24272d; selection-background-color:#454b55; }
QGroupBox { border:1px solid #373b42; border-radius:7px; margin-top:16px; padding:15px; }
QGroupBox::title { subcontrol-origin:margin; left:14px; padding:0 6px; color:#c8ccd3; }
QCheckBox { spacing:9px; padding:5px 0; }
QTableWidget { background:#121315; gridline-color:#2d3036; border:0; alternate-background-color:#1d1f23; }
QHeaderView::section { background:#26292e; color:#b9bec7; border:0; padding:10px; }
QScrollArea { border:0; }
QToolTip { background:#292d34; color:white; border:1px solid #707784; padding:8px; }
'''


def human_bytes(value):
    amount = float(value or 0)
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if amount < 1024 or unit == 'TiB':
            return f'{amount:,.1f} {unit}'
        amount /= 1024


class WorkerSignals(QObject):
    done = pyqtSignal(int, object, str)


class RpcTask(QRunnable):
    def __init__(self, generation, rpc, method=None, params=(), *, operation=None):
        super().__init__()
        self.generation, self.rpc, self.method, self.params = generation, rpc, method, params
        self.operation = operation
        self.signals = WorkerSignals()

    def run(self):
        try:
            if self.operation is not None:
                value = self.operation()
            else:
                value = self.rpc.call(self.method, *self.params) if self.method else self.rpc.snapshot()
            self.signals.done.emit(self.generation, value, '')
        except Exception as error:
            self.signals.done.emit(self.generation, None, str(error))


class MainWindow(QMainWindow):
    def __init__(self, state_dir=DEFAULT_STATE, monitor_settings=None, sync_target=None):
        super().__init__()
        self.state_dir = Path(state_dir)
        self.settings_file = monitor_settings or self.state_dir/'settings.json'
        self.monitor_only = monitor_settings is not None
        self.sync_progress = SyncProgress(sync_target)
        error = ''
        try:
            self.settings = load_settings(self.settings_file)
        except Exception as exception:
            self.settings, error = Settings(), str(exception)
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.started.connect(self.started)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.process_error)
        self.rpc = None
        self.attached = False
        self.generation = 0
        self.polling = False
        self.last_snapshot_at = None
        self.snapshot_failed = False
        self.archive_retry_at = 0
        self.archive_poll_failures = 0
        self.stopping = False
        self.close_pending = False
        self.restart_pending = False
        self.monitor_restart = None
        self.migration_dialog = None
        self.mining_monitor = self.monitor_only and self.settings_file.resolve() == SAVED_MINING
        self.service_monitor = self.monitor_only and self.settings_file.resolve() == SAVED_ARCHIVE
        self.archive_monitor = self.monitor_only and (self.service_monitor or sync_target is not None)
        self.datum_polling = False
        self.datum_launching = False
        self.activity_pending = False
        self.explorer_pending = False
        self.explorer_attribution_pending = False
        self.explorer_tip = None
        self.explorer_ibd = False
        self.explorer_difficulty_tip = None
        self.explorer_difficulty_pending = False
        self.explorer_difficulty_retry = 0
        self.activity_checked = float('-inf')
        self.activity_fee_checked = float('-inf')
        self.activity_blocks = []
        self.profile_lock = None
        self.password = ''
        self.started_at = 0
        self.peers = []
        self.peer_rates = PeerRates()
        self.receive_rates = {}
        self.sync_header_height = None
        self.sync_peer_pending = False
        self.thread_pool = QThreadPool(self)
        self.thread_pool.setMaxThreadCount(2)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.setWindowTitle('xbtd Desktop — XBT Node')
        self.setWindowIcon(QIcon(str(ROOT/'assets/xbtd.svg')))
        self.resize(1120, 820)
        self.setMinimumSize(850, 650)
        self.build_ui()
        self.populate_settings()
        self.map.update_peers([], self.settings.network, False, self.peer_brand)
        if self.monitor_only:
            self.start_button.hide()
            self.stop_button.hide()
            if self.service_monitor:
                self.tabs.currentChanged.connect(self.refresh_archive_log)
            else:
                self.tabs.removeTab(self.tabs.indexOf(self.logs_page))
            if not (self.mining_monitor or self.service_monitor):
                self.tabs.removeTab(self.tabs.indexOf(self.settings_page))
                self.build_mining_settings()
            self.setWindowTitle('xbtd Desktop — Archival Node' if self.archive_monitor else 'xbtd Desktop — Mining Node')
            try:
                if error or not self.settings_file.is_file() or self.settings.backend != 'managed':
                    raise ValueError(error or 'Expected saved xbtd node settings.')
                credentials = read_credentials(self.settings.profile/'xbtd.conf')
                self.rpc = LocalRPC(self.settings, *credentials)
                self.attached = True
                self.refresh_button.setEnabled(True)
                self.timer.start(self.settings.poll_seconds * 1000)
                self.poll()
            except Exception as exception:
                self.sync_label.setText(str(exception))
        self.wallet_panel = WalletPanel(self)
        self.tabs.addTab(self.wallet_panel, 'Wallet')
        self.activity = NodeActivity()
        self.activity.relayPeerSelected.connect(self.show_relay_peer_on_map)
        self.tabs.addTab(self.activity, 'Activity')
        self.explorer = BlockExplorer()
        self.explorer.blockSelected.connect(self.poll_block_attribution)
        self.explorer.pageChanged.connect(self.poll_explorer)
        self.tabs.addTab(self.explorer, 'Explorer')
        if self.service_monitor:
            self.tabs.addTab(ElectrumPanel(self), 'Electrum')
        self.tabs.currentChanged.connect(self.wallet_tab_changed)
        self.tabs.currentChanged.connect(self.poll_activity)
        self.tabs.currentChanged.connect(self.poll_explorer)
        if not self.monitor_only or self.mining_monitor or self.service_monitor:
            self.build_datum()
            self.datum_timer = QTimer(self)
            self.datum_timer.timeout.connect(self.poll_datum)
            self.datum_timer.start(5000)
            self.poll_datum()
        if not self.monitor_only or self.mining_monitor or self.service_monitor:
            self.recorder_panel = MiningRecorder()
            self.tabs.addTab(self.recorder_panel, 'Mining Recorder')
            self.recorder = None
            self.recorder_pending = False
            self.recorder_timer = QTimer(self)
            self.recorder_timer.timeout.connect(self.poll_recorder)
            self.recorder_timer.start(5000)
            self.poll_recorder()
        self.update_restart_button()
        if error and not self.monitor_only:
            self.append_log('Settings were not loaded: '+error)
            QTimer.singleShot(0, lambda: QMessageBox.warning(self, 'Settings could not be loaded', error+'\nDefaults are shown.'))
        elif not self.monitor_only and not self.settings_file.exists():
            QTimer.singleShot(0, self.show_first_run_setup)

    def show_first_run_setup(self):
        if self.settings_file.exists() or not self.isVisible():
            return
        dialog = FirstRunSetup(self.settings_file, self)
        if dialog.exec_() != QDialog.Accepted:
            self.tabs.setCurrentWidget(self.settings_page)
            return
        self.settings = dialog.result_settings
        self.populate_settings()
        self.map.update_peers([], self.settings.network, False, self.peer_brand)
        self.sync_label.setText('Setup saved. Choose Start xbtd node when you’re ready to sync.')

    def build_ui(self):
        container = QWidget()
        self.setCentralWidget(container)
        outer = QVBoxLayout(container)
        outer.setContentsMargins(26, 22, 26, 20)
        header = QHBoxLayout()
        title = QLabel('xbtd'); title.setObjectName('Title'); header.addWidget(title)
        subtitle = QLabel('BITCOIN BLAKE2b  /  NODE CONTROL'); subtitle.setObjectName('Subtle'); header.addWidget(subtitle)
        header.addStretch()
        self.datum_badge = QLabel('DATUM · checking…')
        self.datum_badge.setObjectName('Status')
        self.datum_badge.setVisible(self.mining_monitor)
        header.addWidget(self.datum_badge)
        self.status = QLabel('STOPPED'); self.status.setObjectName('Status'); header.addWidget(self.status)
        outer.addLayout(header)
        self.warning = warning = QLabel('Experimental XBT node • Full mainnet validation and complete Knots filter parity remain unverified.')
        warning.setObjectName('Warning'); warning.setWordWrap(True); outer.addWidget(warning)
        controls = QHBoxLayout()
        self.network_label = QLabel(); controls.addWidget(self.network_label); controls.addStretch()
        self.start_button = QPushButton('Start xbtd node'); self.start_button.setObjectName('Primary'); self.start_button.clicked.connect(self.start_node)
        self.stop_button = QPushButton('Stop xbtd node'); self.stop_button.setEnabled(False); self.stop_button.clicked.connect(self.stop_node)
        self.restart_button = QPushButton('Restart node')
        self.restart_button.clicked.connect(self.restart_node)
        self.refresh_button = QPushButton('Refresh')
        self.refresh_button.setEnabled(False)
        self.refresh_button.clicked.connect(lambda: self.poll(force=True))
        for button in (self.start_button, self.stop_button, self.restart_button, self.refresh_button): controls.addWidget(button)
        outer.addLayout(controls)
        self.migrate_button = QPushButton('Migrate to pruned xbtd…')
        self.migrate_button.clicked.connect(self.open_migration)
        controls.addWidget(self.migrate_button)
        outer.addLayout(controls)
        self.tabs = QTabWidget(); outer.addWidget(self.tabs, 1)
        overview = QWidget(); ov = QVBoxLayout(overview); ov.setContentsMargins(22, 22, 22, 22)
        metrics = QGridLayout(); self.metrics = {}
        for index, (key, name) in enumerate([('height', 'VALIDATED BLOCK HEIGHT'), ('peers', 'CONNECTED PEERS'),
                ('mempool', 'MEMPOOL TRANSACTIONS'), ('traffic', 'RECEIVED / SENT')]):
            card = QFrame(); card.setObjectName('Card'); layout = QVBoxLayout(card)
            caption = QLabel(name); caption.setObjectName('MetricTitle'); value = QLabel('—'); value.setObjectName('Metric')
            if key == 'traffic': value.setStyleSheet('font-size:19px;')
            layout.addWidget(caption); layout.addWidget(value); metrics.addWidget(card, index//2, index%2)
            self.metrics[key] = value
        ov.addLayout(metrics)
        self.sync_label = QLabel('Node is stopped.'); self.sync_label.setWordWrap(True); ov.addWidget(self.sync_label)
        info_box = QGroupBox('Chain & runtime'); info = QFormLayout(info_box)
        self.detail = {}
        for key, label in [('hash', 'Best block hash'), ('time', 'Median block time'), ('checkpoint', 'XBT identity'),
                           ('uptime', 'Node / process uptime'), ('data', 'Data profile'), ('rpc', 'RPC access')]:
            value = QLabel('—'); value.setWordWrap(True); value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            info.addRow(label, value); self.detail[key] = value
        ov.addWidget(info_box)
        self.overview_note = QLabel('Sync information comes from your node and connected peers. A peer-reported height is not an independent chain-tip guarantee.'); self.overview_note.setWordWrap(True); self.overview_note.setObjectName('Subtle'); ov.addWidget(self.overview_note)
        ov.addStretch(); self.tabs.addTab(overview, 'Overview')
        self.peers_page = peers_page = QWidget(); pv = QVBoxLayout(peers_page)
        self.spamcoiners_kicked = QLabel('Spamcoiners kicked: —')
        self.spamcoiners_kicked.setToolTip('Inbound peers disconnected for conflicting or missing XBT fork proof since the node started.')
        pv.addWidget(self.spamcoiners_kicked)
        self.reconnects_blocked = QLabel('Reconnects blocked: —')
        pv.addWidget(self.reconnects_blocked)
        note = QLabel('Receive rates show the last 30 seconds of peer traffic. The sync source is the peer currently supplying historical blocks.'); note.setWordWrap(True); note.setObjectName('Subtle'); pv.addWidget(note)
        self.peer_tabs = QTabWidget()
        self.peer_tables = {}
        for inbound, direction in ((True, 'Inbound'), (False, 'Outbound')):
            columns = ['Address', 'Client', 'Height reported', 'Ping', 'Transport', 'Rx rate', 'Sync source']
            if inbound:
                columns.append('XBT proof')
            table = QTableWidget(0, len(columns))
            table.setHorizontalHeaderLabels(columns)
            table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
            table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
            table.setSelectionBehavior(QTableWidget.SelectRows)
            table.setEditTriggers(QTableWidget.NoEditTriggers)
            table.setAlternatingRowColors(True)
            table.itemSelectionChanged.connect(self.table_selected)
            self.peer_tables[inbound] = table
            self.peer_tabs.addTab(table, f'{direction} (0)')
        self.peer_tabs.currentChanged.connect(lambda _: self.table_selected())
        pv.addWidget(self.peer_tabs, 1)
        self.peer_detail = QLabel('No peer selected.'); self.peer_detail.setWordWrap(True); self.peer_detail.setTextFormat(Qt.PlainText); self.peer_detail.setTextInteractionFlags(Qt.TextSelectableByMouse); pv.addWidget(self.peer_detail)
        peer_actions = QHBoxLayout()
        self.sync_peer_button = QPushButton('Use selected peer for sync')
        self.sync_peer_button.setToolTip('Select a connected archival peer with the current header range.')
        self.sync_peer_button.setEnabled(False)
        self.sync_peer_button.setVisible(self.archive_monitor)
        self.sync_peer_button.clicked.connect(self.choose_sync_peer)
        peer_actions.addWidget(self.sync_peer_button)
        self.sync_peer_note = QLabel()
        self.sync_peer_note.setWordWrap(True)
        peer_actions.addWidget(self.sync_peer_note, 1)
        pv.addLayout(peer_actions)
        self.tabs.addTab(peers_page, 'Peers')
        self.map_page = map_page = QWidget(); mv = QVBoxLayout(map_page)
        map_header = QHBoxLayout(); label = QLabel('PEER GLOBE'); label.setObjectName('Subtle'); map_header.addWidget(label); map_header.addStretch()
        reset = QPushButton('Fit map'); reset.clicked.connect(lambda: self.map.reset_view()); map_header.addWidget(reset); mv.addLayout(map_header)
        self.globe_pulses = QComboBox()
        self.globe_pulses.addItem('Pulses off', 'off')
        self.globe_pulses.addItem('Transaction relay pulses', 'relay')
        self.globe_pulses.addItem('All traffic pulses', 'traffic')
        self.globe_pulses.setToolTip('Transaction pulses show peers that received a full transaction since the last refresh.')
        map_header.insertWidget(2, self.globe_pulses)
        self.map = PeerMap(); self.map.peerSelected.connect(self.map_selected); mv.addWidget(self.map, 1)
        self.globe_pulses.currentIndexChanged.connect(
            lambda _: self.map.set_pulse_mode(self.globe_pulses.currentData()))
        if self.mining_monitor:
            self.globe_pulses.setCurrentIndex(self.globe_pulses.findData('relay'))
        self.map_count = QLabel(self.map.summary()); mv.addWidget(self.map_count)
        description = QLabel('Gold · outbound   Mint · inbound   Blue ring · sync peer   Lavender pulse · transaction sent. '
                             'Click a marker for details. Scroll to zoom and drag to pan.')
        description.setWordWrap(True); description.setObjectName('Subtle'); mv.addWidget(description)
        sources = QLabel('Locations are approximate and looked up on this device. Unmapped peers stay in the Peers tab. '
                         '<a href="https://db-ip.com" style="color:#83cbbf">IP Geolocation by DB-IP</a> · Natural Earth coastlines')
        sources.setWordWrap(True); sources.setOpenExternalLinks(True); sources.setObjectName('Subtle'); mv.addWidget(sources)
        self.tabs.addTab(map_page, 'Node map')
        self.build_settings()
        self.logs_page = logs_page = QWidget(); lv = QVBoxLayout(logs_page)
        self.logs = QPlainTextEdit(); self.logs.setReadOnly(True); self.logs.setMaximumBlockCount(2000); self.logs.setFont(QFont('DejaVu Sans Mono', 10)); lv.addWidget(self.logs)
        row = QHBoxLayout(); row.addWidget(QLabel('Latest 2,000 console lines. Node log files remain in the profile.')); row.addStretch()
        clear = QPushButton('Clear view'); clear.clicked.connect(self.logs.clear); row.addWidget(clear); lv.addLayout(row)
        self.tabs.addTab(logs_page, 'Logs')
        status_bar = self.statusBar()
        self.sync_meter = QProgressBar()
        self.sync_meter.setRange(0, 10000)
        self.sync_meter.setMinimumWidth(215)
        self.sync_eta = QLabel()
        status_bar.addPermanentWidget(self.sync_meter)
        status_bar.addPermanentWidget(self.sync_eta)
        self.sync_meter.hide()
        self.sync_eta.hide()
        status_bar.showMessage('Ready. Start a node when you are ready; nothing starts automatically.')

    def build_datum(self):
        self.datum_tabs = QTabWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        page = QWidget()
        scroll.setWidget(page)
        layout = QVBoxLayout(page)
        controls = QHBoxLayout()
        self.datum_start = QPushButton('Start or connect DATUM')
        self.datum_start.clicked.connect(lambda: self.run_datum('start'))
        self.datum_stop = QPushButton('Stop DATUM')
        self.datum_stop.clicked.connect(lambda: self.run_datum('stop'))
        self.datum_configure = QPushButton('Configure DATUM')
        self.datum_configure.clicked.connect(self.configure_datum)
        self.datum_import = QPushButton('Import DATUM configuration')
        self.datum_import.clicked.connect(self.import_datum)
        self.datum_controls = (self.datum_start, self.datum_stop, self.datum_configure, self.datum_import)
        for button in self.datum_controls:
            controls.addWidget(button)
        layout.addLayout(controls)
        self.datum_launch_note = QLabel()
        self.datum_launch_note.setTextFormat(Qt.PlainText)
        self.datum_launch_note.setWordWrap(True)
        layout.addWidget(self.datum_launch_note)
        form = QFormLayout()
        self.datum_fields = {}
        for name in DATUM_FIELDS:
            value = QLabel('—')
            value.setTextFormat(Qt.PlainText)
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.datum_fields[name] = value
            form.addRow(name, value)
        layout.addLayout(form)
        self.datum_note = QLabel()
        self.datum_note.setTextFormat(Qt.PlainText)
        self.datum_note.setWordWrap(True)
        layout.addWidget(self.datum_note)
        self.mining_pulse = MiningPulse()
        layout.addWidget(QLabel('Mining activity · latest observed changes'))
        self.mining_events = QListWidget()
        self.mining_events.setMinimumHeight(135)
        self.mining_events.setMaximumHeight(180)
        layout.addWidget(self.mining_events)
        layout.addStretch()
        self.datum_tabs.addTab(scroll, 'Overview')
        self.datum_miners = self.build_datum_table(
            'Miners', ('Miner', 'Host', 'Hashrate', 'Estimate age', 'Coinbase'), 0,
        )
        self.datum_coinbaser = self.build_datum_table('Coinbaser', ('Amount', 'Payout address'), 1)
        self.datum_detail_pending = False
        self.datum_tabs.currentChanged.connect(self.poll_datum_details)
        self.tabs.addTab(self.datum_tabs, 'DATUM')
        self.tabs.currentChanged.connect(self.poll_datum_details)

    def build_datum_table(self, title, headers, stretch_column):
        page = QWidget()
        layout = QVBoxLayout(page)
        status = QLabel('Waiting for DATUM…')
        status.setTextFormat(Qt.PlainText)
        status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        status.setWordWrap(True)
        status.setStyleSheet('font-size: 17px; padding: 8px;')
        layout.addWidget(status)
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setAlternatingRowColors(True)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(38)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(stretch_column, QHeaderView.Stretch)
        table.horizontalHeader().setStyleSheet('QHeaderView::section { font-size: 15px; }')
        table.setStyleSheet('font-size: 16px;')
        layout.addWidget(table, 1)
        self.datum_tabs.addTab(page, title)
        return status, table

    @property
    def datum_config_path(self):
        return self.settings_file.with_name('datum-xbtd.json')

    def import_datum(self):
        if self.datum_config_path.exists():
            self.datum_launch_note.setText('This profile already has a configuration. Use Configure DATUM to edit it.')
            return
        path, _ = QFileDialog.getOpenFileName(self, 'Import existing DATUM configuration',
                                              '', 'DATUM configuration (*.json)')
        if path:
            self.run_datum('start', ['--datum-config', path])

    @property
    def peer_brand(self):
        return 'Knots' if self.settings.backend == 'existing' else 'xbtd'

    def configure_datum(self):
        try:
            config = read_config(self.datum_config_path)
        except (OSError, ValueError) as error:
            self.datum_launch_note.setText(str(error))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('DATUM settings')
        form = QFormLayout(dialog)
        inputs = []
        for section, key, label, default in DATUM_SETTINGS:
            value = config.get(section, {}).get(key, default)
            if type(default) is bool:
                widget = QCheckBox()
                widget.setChecked(bool(value))
                read = widget.isChecked
            elif type(default) is int:
                widget = QSpinBox()
                widget.setRange(1, 65535)
                widget.setValue(value if type(value) is int else default)
                read = widget.value
            elif key == 'coinbase_tag_secondary':
                widget = QLineEdit(value if isinstance(value, str) else default)
                widget.setToolTip('Secondary coinbase tag for blocks mined by DATUM. Leave blank to omit the tag.')
                read = widget.text
            else:
                widget = QLineEdit(str(value) or str(default))
                read = lambda widget=widget: widget.text().strip()
            form.addRow(label, widget)
            inputs.append((section, key, read))
        form.addRow(QLabel('Leave Pool host blank for solo mining. Stop a running gateway before saving.'))
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec_() == QDialog.Accepted:
            values = {}
            for section, key, read in inputs:
                values.setdefault(section, {})[key] = read()
            self.run_datum('save', values=values)

    def run_datum(self, action, extra=(), values=None):
        if self.settings.backend != 'managed':
            self.datum_launch_note.setText('DATUM requires a managed XBT mainnet node.')
            return
        if not self.settings_file.is_file():
            self.datum_launch_note.setText('Save a managed mainnet node profile first.')
            return
        if action == 'start' and not extra and not self.datum_config_path.is_file():
            self.configure_datum()
            return
        args = [str(ROOT/'scripts/launch-mining.py'), '--component', 'datum',
                '--state', str(self.settings_file.parent), '--settings-file', str(self.settings_file),
                '--datum-action', action, *extra]
        self.datum_launching = True
        for button in self.datum_controls:
            button.setEnabled(False)
        self.datum_launch_note.setText('Working with the DATUM gateway…')
        process = QProcess(self)
        process.setProcessChannelMode(QProcess.MergedChannels)
        process.finished.connect(lambda code, _: self.datum_launch_finished(process, code))
        process.errorOccurred.connect(lambda error: self.datum_launch_finished(process, -1)
                                      if error == QProcess.FailedToStart else None)
        if values is not None:
            def send_settings():
                process.write(json.dumps(values).encode())
                process.closeWriteChannel()
            process.started.connect(send_settings)
        process.start(sys.executable, args)

    def datum_launch_finished(self, process, code):
        output = bytes(process.readAllStandardOutput()).decode(errors='replace').strip()
        self.datum_launching = False
        for button in self.datum_controls:
            button.setEnabled(True)
        self.datum_launch_note.setText(output or ('DATUM gateway checked.' if code == 0 else process.errorString()))
        process.deleteLater()
        self.poll_datum()

    def poll_datum(self):
        self.poll_datum_details()
        if self.datum_polling or self.datum_launching:
            return
        if not self.datum_config_path.is_file():
            self.datum_note.setText('Configure DATUM or import an existing configuration.')
            return
        self.datum_polling = True
        gateway = DatumStatus(self.datum_config_path, self.settings.rpc_port)
        task = RpcTask(0, gateway)
        task.signals.done.connect(self.datum_ready)
        self.thread_pool.start(task)

    def poll_datum_details(self, _=None):
        page = self.datum_tabs.currentIndex()
        if (self.tabs.currentWidget() is not self.datum_tabs or page == 0
                or self.datum_detail_pending or self.datum_launching):
            return
        status, table = self.datum_miners if page == 1 else self.datum_coinbaser
        if not self.datum_config_path.is_file():
            table.setRowCount(0)
            status.setText('Configure DATUM or import an existing configuration.')
            return
        self.datum_detail_pending = True
        gateway = DatumStatus(self.datum_config_path, self.settings.rpc_port)
        task = RpcTask(page, gateway, operation=gateway.miners if page == 1 else gateway.coinbaser)
        task.signals.done.connect(self.datum_details_ready)
        self.thread_pool.start(task)

    def datum_details_ready(self, page, result, error):
        self.datum_detail_pending = False
        status, table = self.datum_miners if page == 1 else self.datum_coinbaser
        rows = []
        if error:
            status.setText(f'DATUM telemetry unavailable · {error}')
        elif page == 1:
            status.setText(f'{len(result):,} connected miner{"s" if len(result) != 1 else ""}')
            for miner in result:
                username = miner.get('worker') or ''
                _, dot, suffix = username.partition('.')
                name = suffix if dot and suffix else username
                rate = miner.get('hashrate_ths')
                rows.append(((name or 'Unauthenticated', miner['host'],
                              f'{rate:,.2f} TH/s' if rate is not None else 'Pending',
                              f'{miner["age_seconds"]:,.0f} s' if rate is not None else '—',
                              miner.get('coinbase') or '—'), username))
        else:
            address, outputs, coinbase_error = result
            active = f'{len(outputs):,} active template outputs' if outputs else 'Waiting for a coinbase template'
            status.setText(f'Configured payout {address or "unavailable"}\n{coinbase_error or active}')
            rows = [(output, '') for output in outputs]
        table.setRowCount(len(rows))
        for row, (values, username) in enumerate(rows):
            for column, value in enumerate(values):
                item = table.item(row, column)
                if item is None:
                    item = QTableWidgetItem()
                    table.setItem(row, column, item)
                item.setText(value)
                item.setToolTip(username if page == 1 and column == 0 else value)
        if page != self.datum_tabs.currentIndex():
            self.poll_datum_details()

    @property
    def mining_history(self):
        if self.mining_monitor or self.service_monitor:
            return MINING_HISTORY
        return self.settings.profile / 'mining-recorder.sqlite3'

    def poll_recorder(self):
        if self.recorder_pending or self.stopping:
            return
        if not isinstance(self.rpc, LocalRPC) or self.settings.network != 'mainnet':
            self.recorder_panel.status.setText('Start a managed XBT mainnet node to record mining activity.')
            return
        if not self.datum_config_path.is_file():
            self.recorder_panel.status.setText('Configure DATUM to record mining activity.')
            return
        if self.recorder is None or self.recorder.rpc is not self.rpc:
            self.recorder = Recorder(
                self.mining_history, self.rpc, self.datum_config_path, self.settings.rpc_port,
                self.settings.profile/'logs'/self.settings.network/'xbtd.log',
            )
        self.recorder_pending = True
        task = RpcTask(self.generation, self.recorder)
        task.signals.done.connect(self.recorder_ready)
        self.thread_pool.start(task)

    def recorder_ready(self, generation, result, error):
        self.recorder_pending = False
        if generation != self.generation:
            return
        self.recorder_panel.update_samples(result, error)
        if not error:
            self.explorer.set_mined_blocks(result[-1])

    def datum_ready(self, _, values, error):
        self.datum_polling = False
        values = values or {}
        status = values.get('Status', 'Gateway unavailable')
        connected = status == 'Connected and Ready'
        self.datum_badge.setText('DATUM · Connected' if connected else 'DATUM · Not connected' if values else 'DATUM · Offline')
        self.datum_badge.setStyleSheet('color: '+('#8de3bb' if connected else '#efba72'))
        self.datum_badge.setToolTip(status)
        for name, label in self.datum_fields.items():
            label.setText(values.get(name, '—'))
        self.datum_note.setText(error or 'Gateway metrics refreshed every 5 seconds.')
        before = tuple(self.mining_pulse.events)
        self.mining_pulse.record(values)
        if tuple(self.mining_pulse.events) != before:
            self.mining_events.clear()
            self.mining_events.addItems(list(self.mining_pulse.events))

    def build_settings(self):
        self.settings_page = page = QWidget(); layout = QVBoxLayout(page)
        self.settings_description = description = QLabel('Settings take effect on the next start. Stop the node before editing. RPC always stays on localhost with TLS. Each network has its own data profile.'); description.setWordWrap(True); layout.addWidget(description)
        scroll = QScrollArea(); scroll.setWidgetResizable(True); self.form_widget = QWidget(); form = QFormLayout(self.form_widget); form.setSpacing(12)
        self.inputs = {}
        backend = QComboBox()
        backend.addItem('Existing Knots node — reuse its synced chain (read-only)', 'existing')
        backend.addItem('Managed xbtd — independent node and database', 'managed')
        self.inputs['backend'] = backend; form.addRow('Node backend', backend)
        existing_dir = QLineEdit(); self.inputs['existing_datadir'] = existing_dir
        form.addRow('Knots data folder', existing_dir)
        existing_port = QSpinBox(); existing_port.setRange(1,65535); self.inputs['existing_rpc_port'] = existing_port
        form.addRow('Knots local RPC port', existing_port)
        network = QComboBox()
        for title, value in [('Local regtest — test coins', 'regtest'), ('XBT mainnet — experimental', 'mainnet'), ('XBT testnet4 — experimental', 'testnet4')]: network.addItem(title, value)
        self.inputs['network'] = network; form.addRow('Network', network)
        path_row = QHBoxLayout(); path = QLineEdit(); self.inputs['data_root'] = path; path_row.addWidget(path)
        self.data_browse = browse = QPushButton('Choose…'); browse.clicked.connect(self.browse_folder); path_row.addWidget(browse); form.addRow('Data root', path_row)
        for key, label, low, high, suffix in [('p2p_port', 'Peer port', 1024, 65535, ''), ('rpc_port', 'Local RPC port', 1024, 65535, ''),
                ('max_peers', 'Maximum connections', 8, 1000, ''), ('max_outbound', 'Automatic outbound peers', 1, 64, ''), ('cache_mib', 'UTXO cache', 64, 4096, ' MiB'),
                ('prune_mib', 'Prune target (0 = disabled)', 0, 10000000, ' MiB'), ('poll_seconds', 'Dashboard refresh', 2, 60, ' sec')]:
            widget = QSpinBox(); widget.setRange(low, high); widget.setSuffix(suffix); self.inputs[key] = widget; form.addRow(label, widget)
        for key, label in [('listen', 'Listen for incoming peers'), ('public_listen', 'Allow connections from outside this computer (IPv4)'),
                ('dns_seed', 'Discover peers using DNS seeds'), ('tx_index', 'Maintain transaction index (incompatible with pruning)'),
                ('v2_transport', 'Enable encrypted v2 peer transport'), ('descriptor_wallets', 'Enable local descriptor wallets'), ('connect_only', 'Connect only to the explicit peers below')]:
            widget = QCheckBox(label); self.inputs[key] = widget; form.addRow('', widget)
        proxy = QLineEdit(); proxy.setPlaceholderText('Optional SOCKS5 host:port, e.g. 127.0.0.1:9050'); self.inputs['proxy'] = proxy; form.addRow('SOCKS5 proxy', proxy)
        address = QLineEdit(); self.inputs['external_address'] = address
        address.setPlaceholderText('Optional public host:port')
        form.addRow('Advertised peer address', address)
        peers = QPlainTextEdit(); peers.setMaximumHeight(105); peers.setPlaceholderText('One host:port per line. Example: 127.0.0.1:8333\nRegtest will only connect to other regtest nodes.'); self.inputs['peers'] = peers; form.addRow('Explicit peers', peers)
        level = QComboBox(); level.addItems(['trace', 'debug', 'info', 'warn', 'error']); self.inputs['log_level'] = level; form.addRow('Log verbosity', level)
        filters, filter_inputs = self.filter_group()
        self.inputs.update(filter_inputs)
        form.addRow(filters)
        scroll.setWidget(self.form_widget); layout.addWidget(scroll, 1)
        footer = QHBoxLayout(); self.settings_note = QLabel(''); footer.addWidget(self.settings_note, 1)
        self.save_button = QPushButton('Save settings'); self.save_button.setObjectName('Primary'); self.save_button.clicked.connect(self.save_options); footer.addWidget(self.save_button); layout.addLayout(footer)
        self.tabs.addTab(page, 'Settings')
        network.currentIndexChanged.connect(self.network_changed)
        backend.currentIndexChanged.connect(self.update_settings_controls)

    def wallet_tab_changed(self, index):
        if self.tabs.widget(index) is self.wallet_panel:
            self.wallet_panel.sync_controls()
            self.wallet_panel.refresh()

    def filter_group(self, include_plumb=True):
        group = QGroupBox('Spam filters')
        layout = QVBoxLayout(group)
        inputs = {}
        for key, label in FILTER_OPTIONS:
            checkbox = QCheckBox(label)
            checkbox.setChecked(getattr(self.settings, key))
            layout.addWidget(checkbox)
            inputs[key] = checkbox
        if include_plumb:
            layout.addWidget(QLabel('Plumb filters'))
            for key, label in PLUMB_FILTER_OPTIONS:
                checkbox = QCheckBox(label)
                checkbox.setChecked(getattr(self.settings, key))
                layout.addWidget(checkbox)
                inputs[key] = checkbox
        note = QLabel(('Plumb filters apply when non-standard transactions are rejected on an XBT network. '
                       if include_plumb else '') +
                      'Blocks-only mode reduces the transactions available for local mining templates.')
        note.setWordWrap(True)
        note.setObjectName('Subtle')
        layout.addWidget(note)
        return group, inputs

    def build_mining_settings(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        group, inputs = self.filter_group(include_plumb=False)
        layout.addWidget(group)
        wallet = QCheckBox('Enable local descriptor wallets')
        wallet.setChecked(self.settings.descriptor_wallets)
        inputs['descriptor_wallets'] = wallet
        layout.addWidget(wallet)
        peers = QGroupBox('Peer connections')
        form = QFormLayout(peers)
        for key, label, low, high in (
            ('max_peers', 'Maximum total peers', 8, 1000),
            ('max_outbound', 'Automatic outbound peers', 1, 64),
        ):
            field = QSpinBox()
            field.setRange(low, high)
            field.setValue(getattr(self.settings, key))
            inputs[key] = field
            form.addRow(label, field)
        layout.addWidget(peers)
        note = QLabel('Changes apply when the mining node next starts.')
        note.setWordWrap(True)
        layout.addWidget(note)
        button = QPushButton('Save for next start')
        button.setEnabled(self.settings_file.is_file() and self.settings.backend == 'managed')

        def save_mining_settings():
            try:
                settings = load_settings(self.settings_file)
                if not self.settings_file.is_file() or settings.backend != 'managed':
                    raise ValueError('Expected saved xbtd node settings.')
                changes = {key: widget.isChecked() if isinstance(widget, QCheckBox) else widget.value()
                           for key, widget in inputs.items()}
                save_settings(self.settings_file, replace(settings, **changes))
                note.setText('Saved. The mining node will use these settings on its next start.')
            except (OSError, ValueError) as error:
                note.setText(f'Could not save filters. {error}')

        button.clicked.connect(save_mining_settings)
        layout.addWidget(button, alignment=Qt.AlignLeft)
        layout.addStretch()
        self.tabs.addTab(page, 'Settings')

    def populate_settings(self):
        self.inputs['network'].blockSignals(True)
        self.inputs['backend'].blockSignals(True)
        for name, widget in self.inputs.items():
            value = getattr(self.settings, name)
            if isinstance(widget, QCheckBox): widget.setChecked(value)
            elif isinstance(widget, QSpinBox): widget.setValue(value)
            elif isinstance(widget, QPlainTextEdit): widget.setPlainText(value)
            elif name in ('network','backend'): widget.setCurrentIndex(widget.findData(value))
            elif isinstance(widget, QComboBox): widget.setCurrentText(value)
            else: widget.setText(value)
        self.inputs['network'].blockSignals(False)
        self.inputs['backend'].blockSignals(False)
        self.update_settings_controls()
        self.update_network_labels(self.settings)

    def network_changed(self):
        network = self.inputs['network'].currentData()
        ports = NETWORKS[network]
        self.inputs['p2p_port'].setValue(ports[0]); self.inputs['rpc_port'].setValue(ports[1])
        self.inputs['existing_rpc_port'].setValue({'mainnet':8332, 'regtest':18443, 'testnet4':48332}[network])
        self.settings_note.setText('Network changed. Save or connect/start to apply.')

    def update_settings_controls(self):
        if self.mining_monitor or self.service_monitor:
            fixed = {'backend', 'existing_datadir', 'existing_rpc_port', 'network', 'data_root', 'rpc_port', 'tx_index'}
            if self.service_monitor:
                fixed.add('prune_mib')
            else:
                self.inputs['prune_mib'].setMinimum(1536)
            for name, widget in self.inputs.items():
                widget.setEnabled(name not in fixed)
            self.data_browse.setEnabled(False)
            self.migrate_button.hide()
            self.settings_description.setText(
                'This dashboard is linked to a managed mainnet database and DATUM RPC port. '
                'Save changes, then use Restart to apply them.')
            self.update_restart_button()
            return
        existing = self.inputs['backend'].currentData() == 'existing'
        active = self.attached or self.process.state() != QProcess.NotRunning
        for name, widget in self.inputs.items():
            external = name in ('existing_datadir','existing_rpc_port')
            shared = name in ('backend','network','poll_seconds')
            widget.setEnabled(not active and (shared or external == existing))
        self.data_browse.setEnabled(not active and not existing)
        self.migrate_button.setVisible(existing)
        self.start_button.setText('Connect to Knots' if existing else 'Start xbtd node')
        self.stop_button.setText('Disconnect' if existing else 'Stop xbtd node')
        self.settings_description.setText(
            'Read-only attachment uses your existing Knots chain and peers. It does not start another node, edit Knots settings, or stop Knots when disconnected. Only the data folder, local RPC port, network and refresh options apply.'
            if existing else 'Managed xbtd uses its own database and requires independent validation. Stop the node to edit settings. RPC stays on localhost with TLS.')
        self.setWindowTitle('xbtd Desktop — Existing Knots' if existing else 'xbtd Desktop — Managed XBT Node')
        self.update_restart_button()
        self.warning.setText(
            'Existing Knots mode · Reuses your node’s validated chain · Read-only dashboard and peer map · No wallet access or second IBD'
            if existing else 'Experimental XBT node · Full mainnet validation and complete Knots filter parity remain unverified.')

    def open_migration(self):
        from migrate_dialog import MigrationDialog
        try:
            source = self.settings if self.attached else self.options()
            if source.backend != 'existing': return
            dialog = MigrationDialog(source, self.state_dir, self)
            self.migration_dialog = dialog
            self.timer.stop(); self.generation += 1; self.polling = False
            self.status.setText('MIGRATION OPEN')
            self.sync_label.setText('Dashboard polling is paused while the migration window is open; the source node remains running.')
            dialog.exec_()
            if dialog.result_settings:
                self.stop_node()  # Disconnects from external Knots; never stops it.
                self.settings = dialog.result_settings
                save_settings(self.settings_file, self.settings)
                self.populate_settings()
                self.sync_label.setText('Migrated pruned xbtd profile is ready. Start xbtd to continue independently; Knots can remain running during checks.')
                self.append_log('Loaded migrated pruned xbtd profile. Historical validation provenance is retained in its database.')
            dialog.cleanup()
            self.migration_dialog = None
            if self.attached:
                self.timer.start(self.settings.poll_seconds*1000); self.poll()
        except Exception as error:
            self.migration_dialog = None
            if self.attached:
                self.timer.start(self.settings.poll_seconds*1000); self.poll()
            QMessageBox.warning(self, 'Migration could not start', str(error))

    def browse_folder(self):
        path = QFileDialog.getExistingDirectory(self, 'Choose data root', self.inputs['data_root'].text())
        if path: self.inputs['data_root'].setText(path)

    def options(self):
        values = {}
        for name, widget in self.inputs.items():
            if isinstance(widget, QCheckBox): values[name] = widget.isChecked()
            elif isinstance(widget, QSpinBox): values[name] = widget.value()
            elif isinstance(widget, QPlainTextEdit): values[name] = widget.toPlainText().strip()
            elif name in ('backend', 'network'): values[name] = widget.currentData()
            elif isinstance(widget, QComboBox): values[name] = widget.currentText()
            else: values[name] = widget.text().strip()
        return replace(self.settings, **values).validate()

    def save_options(self):
        if self.monitor_restart is not None or (not (self.mining_monitor or self.service_monitor) and
                (self.process.state() != QProcess.NotRunning or self.attached)):
            return
        try:
            settings = self.options()
            save_settings(self.settings_file, settings)
            if self.mining_monitor or self.service_monitor:
                self.settings_note.setText('Settings saved. Restart the node to apply them.')
                return
            self.settings = settings
            self.update_network_labels(settings)
            self.settings_note.setText('Settings saved. They will be used on the next start.')
            self.map.update_peers([], settings.network, False, self.peer_brand)
        except Exception as error:
            QMessageBox.warning(self, 'Settings not saved', str(error))

    def update_network_labels(self, settings):
        self.network_label.setText({'regtest': 'LOCAL REGTEST · TEST COINS ONLY', 'mainnet': 'XBT MAINNET · EXISTING KNOTS' if settings.backend == 'existing' else 'XBT MAINNET · EXPERIMENTAL', 'testnet4': 'XBT TESTNET4 · TEST COINS'}[settings.network])
        existing = settings.backend == 'existing'
        self.detail['data'].setText(str(Path(settings.existing_datadir).expanduser())+' · existing Knots data (not opened by xbtd)' if existing else str(settings.profile))
        self.detail['rpc'].setText(f'127.0.0.1:{settings.existing_rpc_port} · loopback HTTP · cookie authentication · read-only' if existing else f'127.0.0.1:{settings.rpc_port} · TLS · local authentication')

    def set_controls(self, running):
        self.start_button.setEnabled(not running)
        self.stop_button.setEnabled(running and not self.stopping)
        self.refresh_button.setEnabled(running and not self.stopping)
        self.form_widget.setEnabled(not running); self.save_button.setEnabled(not running)
        self.update_settings_controls()
        self.update_restart_button()

    def update_restart_button(self):
        supported = self.mining_monitor or self.service_monitor
        managed = self.inputs['backend'].currentData() == 'managed'
        self.restart_button.setVisible(supported or (not self.monitor_only and managed))
        running = self.process.state() == QProcess.Running
        self.restart_button.setEnabled(not self.stopping and self.monitor_restart is None and
                                       (supported or running))

    def restart_node(self):
        if not self.restart_button.isEnabled():
            return
        if self.monitor_only:
            answer = QMessageBox.question(self, 'Restart xbtd?',
                                          'Restart this xbtd node and wait for it to reopen its database?',
                                          QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
            if answer != QMessageBox.Yes:
                return
            process = QProcess(self)
            process.setProcessChannelMode(QProcess.MergedChannels)
            self.monitor_restart = process
            process.finished.connect(self.monitor_restart_finished)
            process.errorOccurred.connect(self.monitor_restart_error)
            self.update_restart_button()
            self.statusBar().showMessage('Restarting xbtd…')
            if self.service_monitor:
                process.start('systemctl', ['--user', 'restart', 'xbtd-archive.service'])
            else:
                process.start(sys.executable, [str(ROOT/'scripts/launch-mining.py'),
                              '--component', 'node', '--state', str(self.settings_file.parent.resolve()), '--restart'])
            return
        self.restart_pending = True
        self.stop_node()

    def monitor_restart_error(self, error):
        if error == QProcess.FailedToStart:
            self.statusBar().showMessage('Could not start the node restart command.')
            self.monitor_restart.deleteLater()
            self.monitor_restart = None
            self.update_restart_button()

    def monitor_restart_finished(self, code, _):
        process = self.monitor_restart
        self.monitor_restart = None
        output = bytes(process.readAllStandardOutput()).decode(errors='replace').strip()
        process.deleteLater()
        self.update_restart_button()
        if code != 0:
            message = output.splitlines()[-1] if output else f'Restart exited with code {code}.'
            self.statusBar().showMessage(message)
            QMessageBox.warning(self, 'Node restart failed', message)
        else:
            if self.mining_monitor or self.service_monitor:
                self.settings = load_settings(self.settings_file)
                self.timer.setInterval(self.settings.poll_seconds * 1000)
            self.archive_retry_at = 0
            self.archive_poll_failures = 0
            self.statusBar().showMessage('Restart requested successfully. Checking node RPC…')
            self.poll()

    def start_node(self):
        if self.process.state() != QProcess.NotRunning or self.attached: return
        try:
            settings = self.options()
            if settings.backend == 'existing':
                rpc = ReadOnlyKnotsRPC(settings)
                save_settings(self.settings_file, settings)
                self.settings = replace(settings)
                self.rpc = rpc
                self.attached = True
                self.generation += 1; self.polling = False; self.stopping = False; self.started_at = time.monotonic()
                self.update_network_labels(settings); self.set_controls(True)
                self.status.setText('CONNECTING')
                self.sync_label.setText('Connecting to existing Knots. No xbtd process or database is started.')
                self.append_log('Connecting to existing Knots via read-only local RPC.')
                self.timer.start(settings.poll_seconds*1000)
                self.poll()
                return
            executable = ROOT/'bin/xbtd'
            if not executable.is_file(): raise ValueError('Build xbtd first with bash scripts/build.sh.')
            directory, user, password = prepare_profile(settings)
            lock = open(directory/'gui.lock', 'a')
            try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                lock.close(); raise ValueError('This profile is already controlled by another GUI.')
            self.profile_lock = lock
            save_settings(self.settings_file, settings)
            self.settings, self.password = replace(settings), password
            self.rpc = LocalRPC(settings, user, password)
            self.generation += 1; self.polling = False; self.stopping = False; self.started_at = time.monotonic()
            self.update_network_labels(settings)
            self.set_controls(True)
            self.status.setText('STARTING')
            self.sync_label.setText('Starting the local node. Loading a large chain can take time.')
            self.map.update_peers([], settings.network, False, self.peer_brand)
            self.append_log(f'Starting {settings.network} node. Data: {directory}')
            self.process.setProgram(str(executable)); self.process.setArguments(node_arguments(settings))
            self.process.setWorkingDirectory(str(ROOT)); self.process.start()
        except Exception as error:
            self.release_lock()
            self.set_controls(False)
            QMessageBox.warning(self, 'Could not start node', str(error))

    def started(self):
        self.update_restart_button()
        self.status.setText('STARTING')
        self.timer.start(self.settings.poll_seconds*1000)
        self.poll()

    def read_output(self):
        output = bytes(self.process.readAllStandardOutput()).decode('utf-8', errors='replace')
        if self.password: output = output.replace(self.password, '[REDACTED]')
        self.logs.moveCursor(self.logs.textCursor().End)
        self.logs.insertPlainText(output)
        self.logs.ensureCursorVisible()

    def append_log(self, value):
        self.logs.appendPlainText(datetime.now().strftime('%H:%M:%S')+'  '+value)

    def refresh_archive_log(self, _=None):
        if self.tabs.currentWidget() is not self.logs_page:
            return
        path = self.settings.profile/'logs'/self.settings.network/'xbtd.log'
        try:
            with path.open('rb') as stream:
                stream.seek(max(0, path.stat().st_size - 64*1024))
                output = stream.read(64*1024).decode(errors='replace').replace('\0', '')
        except OSError as error:
            output = str(error)
        self.logs.setPlainText(output)
        self.logs.moveCursor(self.logs.textCursor().End)

    def poll(self, *, force=False):
        if self.service_monitor:
            self.refresh_archive_log()
        if (self.process.state() != QProcess.Running and not self.attached) or not self.rpc or self.polling or self.stopping: return
        if not force and time.monotonic() < self.archive_retry_at:
            return
        self.polling = True
        task = RpcTask(self.generation, self.rpc)
        task.signals.done.connect(self.snapshot_ready)
        self.thread_pool.start(task)

    def poll_activity(self, _=None):
        if (self.tabs.currentWidget() is not self.activity or self.activity_pending or
                not self.isVisible() or not self.rpc or not self.activity.tip or self.stopping):
            return
        now = time.monotonic()
        if now < self.archive_retry_at:
            return
        if now-self.activity_checked < 15:
            return
        self.activity_checked = now
        refresh_fees = now-self.activity_fee_checked >= 30
        if refresh_fees:
            self.activity_fee_checked = now
        self.activity_pending = True
        client = ActivityClient(self.rpc, self.settings.descriptor_wallets, self.activity.tip,
                                self.activity.minimum, self.activity.mempool_size,
                                self.activity_blocks, refresh_fees,
                                self.settings.profile/'logs'/self.settings.network/'xbtd.log'
                                if isinstance(self.rpc, LocalRPC) else None)
        task = RpcTask(self.generation, client)
        task.signals.done.connect(self.activity_ready)
        self.thread_pool.start(task)

    def activity_ready(self, generation, result, error):
        self.activity_pending = False
        if generation != self.generation or error:
            return
        blocks, fees, log_activity = result
        self.activity.update_log(*log_activity)
        if blocks != self.activity_blocks:
            self.activity_blocks = blocks
            self.activity.show_blocks(blocks)
        if fees is not None:
            self.activity.show_fees(*fees)

    def poll_explorer(self, _=None):
        if time.monotonic() < self.archive_retry_at:
            return
        if (self.tabs.currentWidget() is not self.explorer or self.explorer_pending or
                not self.isVisible() or not self.rpc or not self.explorer_tip or self.stopping):
            return
        self.explorer.refresh_ages()
        self.poll_explorer_difficulty()
        start = self.explorer.anchor or self.explorer_tip
        if start == self.explorer.loaded_tip:
            self.poll_block_attribution()
            return
        self.explorer_pending = True
        client = RecentBlocks(self.rpc, start, self.explorer.blocks, self.mining_history)
        task = RpcTask(self.generation, client)
        task.signals.done.connect(self.explorer_ready)
        self.thread_pool.start(task)

    def poll_explorer_difficulty(self):
        tip, height = self.explorer_tip, self.explorer.tip_height
        now = time.monotonic()
        if (self.explorer_difficulty_pending or tip == self.explorer_difficulty_tip or
                height is None or now < self.explorer_difficulty_retry):
            return
        self.explorer_difficulty_pending = True
        rpc, network = self.rpc, self.settings.network
        task = RpcTask(self.generation, rpc, operation=lambda: read_difficulty_period(rpc, tip, height, network))
        task.signals.done.connect(
            lambda generation, result, error: self.explorer_difficulty_ready(generation, tip, network, result, error)
        )
        self.thread_pool.start(task)

    def explorer_difficulty_ready(self, generation, tip, network, result, error):
        self.explorer_difficulty_pending = False
        if generation != self.generation or self.explorer_tip is None:
            return
        if error or self.archive_monitor:
            self.explorer_difficulty_retry = time.monotonic() + 30
        if not error:
            self.explorer_difficulty_tip = tip
        self.explorer.show_difficulty(result, network)

    def explorer_ready(self, generation, result, error):
        self.explorer_pending = False
        if generation != self.generation or self.explorer_tip is None:
            return
        if error:
            self.explorer.status.setText('Could not read the latest blocks. Retrying on the next refresh.')
            return
        if result[0] != (self.explorer.anchor or self.explorer_tip):
            self.poll_explorer()
            return
        self.explorer.set_blocks(*result)

    def poll_block_attribution(self):
        if (self.explorer_attribution_pending or not self.rpc or self.stopping
                or self.tabs.currentWidget() is not self.explorer
                or self.explorer.loaded_tip != (self.explorer.anchor or self.explorer_tip)
                or time.monotonic() < self.archive_retry_at):
            return
        selected = self.explorer.selected_block()
        pending = selected if selected and 'attribution' not in selected else next(
            (block for block in self.explorer.blocks if 'attribution' not in block), None)
        if pending is None:
            return
        block_hash = pending['hash']
        self.explorer_attribution_pending = True
        rpc = self.rpc
        task = RpcTask(self.generation, rpc, operation=lambda: read_block_details(rpc, block_hash))
        task.signals.done.connect(
            lambda generation, result, error: self.block_attribution_ready(generation, block_hash, result, error)
        )
        self.thread_pool.start(task)

    def block_attribution_ready(self, generation, block_hash, result, error):
        self.explorer_attribution_pending = False
        if generation == self.generation:
            self.explorer.set_block_details(block_hash, None if error else result)
        self.poll_block_attribution()

    def reset_explorer(self):
        self.explorer_tip = None
        self.explorer_ibd = False
        self.explorer_difficulty_tip = None
        self.explorer_difficulty_retry = 0
        self.explorer.reset()

    def update_explorer_tip(self, chain):
        if chain.get('initialblockdownload'):
            if not self.explorer_ibd:
                self.reset_explorer()
                self.explorer_ibd = True
                self.explorer.show_ibd()
            return
        if self.explorer_ibd:
            self.explorer_ibd = False
            self.explorer.status.setText('Loading blocks…')
            self.explorer.difficulty.setText('Waiting for difficulty-period data…')
        self.explorer_tip = chain.get('bestblockhash')
        self.explorer.tip_height = chain.get('blocks')
        self.poll_explorer()

    def snapshot_ready(self, generation, snapshot, error):
        if generation != self.generation: return
        self.polling = False
        if self.stopping or (self.process.state() != QProcess.Running and not self.attached): return
        if error:
            self.sync_header_height = None
            self.sync_peer_button.setEnabled(False)
            retry = None
            if self.archive_monitor:
                self.archive_poll_failures = min(3, self.archive_poll_failures + 1)
                retry = 15 * 2**self.archive_poll_failures
                self.archive_retry_at = time.monotonic() + retry
            if self.monitor_only:
                if not self.snapshot_failed:
                    logging.warning('Dashboard RPC refresh failed (%s)', error)
                if self.last_snapshot_at:
                    self.activity.record_rpc_failure(error)
                    self.snapshot_failed = True
                    checked = self.last_snapshot_at.strftime('%H:%M:%S')
                    self.status.setText('RPC RETRYING')
                    retry_note = f'Retrying local RPC in {retry} seconds.' if retry else 'Retrying local RPC.'
                    self.sync_label.setText(f'Last verified at {checked}. {retry_note}')
                    self.sync_eta.setText('Waiting for RPC')
                    self.map_count.setText(f'{self.map.summary()} · last verified at {checked}')
                    self.statusBar().showMessage('Local RPC: '+error)
                    return
            self.status.setText('RPC UNAVAILABLE')
            if self.monitor_only:
                self.sync_label.setText(f'Retrying local RPC in {retry} seconds.' if retry else
                                        'Waiting for the node’s local RPC.')
            else:
                self.sync_label.setText('Waiting for local RPC. Check Logs if startup does not complete.')
            self.statusBar().showMessage('Local RPC: '+error)
            self.clear_live_data()
            self.activity.record_rpc_failure(error)
            self.map_count.setText('RPC unavailable · live peer data cleared')
            return
        self.archive_retry_at = 0
        self.archive_poll_failures = 0
        self.wallet_panel.sync_controls()
        chain = snapshot['chain']
        if chain.get('chain') != self.settings.network:
            self.clear_live_data()
            self.status.setText('NETWORK MISMATCH')
            self.sync_label.setText('RPC reported a different network. No chain data is displayed; inspect Logs and port settings.')
            self.statusBar().showMessage('Expected '+self.settings.network+', received '+str(chain.get('chain')))
            return
        self.last_snapshot_at = datetime.now()
        self.snapshot_failed = False
        self.status.setText('CONNECTED · KNOTS' if self.attached and not self.monitor_only else 'RUNNING')
        self.receive_rates = self.peer_rates.update(snapshot['peers'], time.monotonic())
        self.peers = sorted(snapshot['peers'], key=lambda peer: (not peer.get('syncnode'), peer.get('id', 0)))
        height = int(chain['blocks'])
        self.sync_header_height = max(height, int(chain.get('headers', height))) if chain.get('initialblockdownload') else None
        self.metrics['height'].setText(f'{height:,}')
        self.metrics['peers'].setText(str(len(self.peers)))
        self.metrics['mempool'].setText(f"{snapshot['mempool'].get('size', 0):,}")
        traffic = snapshot['traffic']
        kicked = traffic.get('spamcoinerskicked')
        self.spamcoiners_kicked.setText('Spamcoiners kicked: —' if kicked is None else f'Spamcoiners kicked: {kicked:,}')
        blocked = traffic.get('reconnectsblocked')
        self.reconnects_blocked.setText('Reconnects blocked: —' if blocked is None else f'Reconnects blocked: {blocked:,}')
        self.metrics['traffic'].setText(human_bytes(traffic.get('totalbytesrecv'))+' / '+human_bytes(traffic.get('totalbytessent')))
        reported = max([int(peer.get('currentheight') or peer.get('startingheight') or 0) for peer in self.peers]+[0])
        sync = self.sync_progress.update(chain, reported, time.monotonic())
        if sync.fraction is None:
            self.sync_meter.setRange(0, 0)
        else:
            self.sync_meter.setRange(0, 10000)
            self.sync_meter.setValue(round(10000*sync.fraction))
        self.sync_meter.setFormat(sync.progress)
        self.sync_meter.setToolTip(sync.progress)
        self.sync_eta.setText(sync.eta)
        self.activity.record(chain, self.peers, snapshot['mempool'], sync.eta)
        self.update_explorer_tip(chain)
        self.activity.show_funnel(snapshot['traffic'], self.peers)
        self.poll_activity()
        self.sync_meter.show()
        self.sync_eta.setVisible(bool(sync.eta))
        if self.attached and 'initialblockdownload' in chain:
            sync_status = 'in progress' if chain['initialblockdownload'] else 'complete'
            message = f'xbtd reports initial sync {sync_status}'
            message += f" · {height:,} blocks / {int(chain.get('headers',height)):,} headers"
            if chain.get('pruned'): message += f" · Pruned (oldest retained height {chain.get('pruneheight','unknown')})"
        elif not self.peers:
            message = 'No connected peers. Sync status is unknown.'
            if self.settings.network == 'regtest': message += ' This is normal for an isolated local test network.'
        elif reported > height:
            message = f'Syncing toward highest peer-reported height {reported:,} · {reported-height:,} blocks behind that report.'
        else:
            message = f'At or above connected peers’ reported height ({reported:,}). This does not independently establish the network tip.'
        self.sync_label.setText(message)
        self.detail['hash'].setText(chain['bestblockhash'])
        median = chain.get('mediantime')
        self.detail['time'].setText(datetime.fromtimestamp(median, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC') if median else '—')
        self.detail['checkpoint'].setText(snapshot.get('checkpoint') or ('XBT mainnet rules; fork checkpoint enforced by xbtd (full IBD not yet independently verified)' if self.settings.network == 'mainnet' else 'Local regtest — no real funds' if self.settings.network == 'regtest' else 'XBT testnet4 — live-history compatibility remains unverified'))
        seconds = int(snapshot.get('node_uptime',time.monotonic()-self.started_at))
        self.detail['uptime'].setText(f'{seconds//3600:02d}:{seconds%3600//60:02d}:{seconds%60:02d}')
        self.render_peers()
        self.map.update_peers(self.peers, self.settings.network,
                              node_label='xbtd')
        self.map_count.setText(self.map.summary())
        self.statusBar().showMessage('Updated '+datetime.now().strftime('%H:%M:%S')+' · authenticated local RPC')

    def clear_live_data(self):
        self.last_snapshot_at = None
        self.snapshot_failed = False
        self.sync_progress.reset()
        self.activity.reset()
        self.reset_explorer()
        self.activity_blocks.clear()
        self.activity_checked = self.activity_fee_checked = float('-inf')
        self.sync_meter.hide()
        self.sync_eta.hide()
        self.wallet_panel.sync_controls()
        self.peers = []
        self.peer_rates.reset()
        self.receive_rates.clear()
        self.sync_header_height = None
        self.sync_peer_button.setEnabled(False)
        self.render_peers()
        self.spamcoiners_kicked.setText('Spamcoiners kicked: —')
        self.reconnects_blocked.setText('Reconnects blocked: —')
        self.peer_detail.setText('No live peer data.')
        self.map.update_peers([], self.settings.network, False, self.peer_brand)
        for metric in self.metrics.values(): metric.setText('—')
        for key in ('hash', 'time', 'checkpoint', 'uptime'): self.detail[key].setText('—')

    def current_peer(self):
        peer_id = self.selected_peer_id(self.peer_tabs.currentWidget())
        return next((peer for peer in self.peers if peer.get('id') == peer_id), None) if peer_id is not None else None

    @staticmethod
    def selected_peer_id(table):
        rows = table.selectionModel().selectedRows()
        return rows[0].data(Qt.UserRole) if rows else None

    def render_peers(self):
        for inbound, table in self.peer_tables.items():
            selected_id = self.selected_peer_id(table)
            peers = [peer for peer in self.peers if bool(peer.get('inbound')) == inbound]
            table.blockSignals(True)
            table.setRowCount(len(peers))
            table.clearSelection()
            table.setCurrentCell(-1, -1)
            for row, peer in enumerate(peers):
                ping = peer.get('pingtime', 0)
                peer_id = peer.get('id')
                rate = self.receive_rates.get(peer_id)
                values = [peer.get('addr', '?'), peer.get('subver', '?'),
                          str(max(peer.get('currentheight') or 0, peer.get('startingheight') or 0)),
                          f'{ping*1000:.0f} ms' if ping else '—', 'Encrypted v2' if peer.get('v2_connection') else 'v1',
                          f'{human_bytes(rate)}/s' if rate is not None else '—', 'Active' if peer.get('syncnode') else '']
                if inbound:
                    values.append('Verified' if peer.get('xbtverified') else 'Unverified')
                for col, value in enumerate(values):
                    item = QTableWidgetItem(str(value))
                    if col == 0:
                        item.setData(Qt.UserRole, peer_id)
                    table.setItem(row, col, item)
                if selected_id is not None and peer_id == selected_id:
                    table.selectRow(row)
            table.blockSignals(False)
            direction = 'Inbound' if inbound else 'Outbound'
            self.peer_tabs.setTabText(self.peer_tabs.indexOf(table), f'{direction} ({len(peers)})')
        self.table_selected()

    def selectable_sync_peer(self, peer):
        if not self.archive_monitor or self.sync_peer_pending or self.sync_header_height is None or not peer:
            return False
        height = max(peer.get('currentheight') or 0, peer.get('startingheight') or 0)
        return (not peer.get('syncnode') and bool(int(peer.get('services', '0'), 16) & 1)
                and height >= self.sync_header_height)

    def table_selected(self):
        peer = self.current_peer()
        self.sync_peer_button.setEnabled(self.selectable_sync_peer(peer))
        if peer:
            self.show_peer(peer)
        else:
            self.peer_detail.setText('No peer selected.')

    def choose_sync_peer(self):
        peer = self.current_peer()
        if not self.selectable_sync_peer(peer):
            return
        self.sync_peer_pending = True
        self.sync_peer_button.setEnabled(False)
        self.sync_peer_note.setText('Switching the archival sync peer…')
        task = RpcTask(self.generation, self.rpc, 'node', ('sync', str(peer['id'])))

        def finished(generation, _, error):
            self.sync_peer_pending = False
            if generation != self.generation:
                return
            if error:
                self.sync_peer_note.setText(error)
            else:
                self.sync_peer_note.setText(f'Selected peer {peer["id"]}. Check its receive rate as blocks arrive.')
            self.table_selected()
            self.poll()

        task.signals.done.connect(finished)
        self.thread_pool.start(task)

    def show_peer(self, peer):
        services = str(peer.get('services', '0'))
        try: blake = bool(int(services, 16)&(1 << 28))
        except ValueError: blake = False
        location = self.map.locations.lookup(peer.get('addr', ''))
        location_text = location[2] if location else 'Unknown'
        self.peer_detail.setText(f"Peer {peer.get('id', '?')} · {peer.get('addr', '?')}\n{peer.get('subver', '')}\n"
            f"Approximate IP location: {location_text}\n"
            f"Services: {services} · Advertises BLAKE2b: {'yes' if blake else 'no'} · Ban score: {peer.get('banscore', 0)}\n"
            f"Received {human_bytes(peer.get('bytesrecv'))} · Sent {human_bytes(peer.get('bytessent'))} · Sync peer: {'yes' if peer.get('syncnode') else 'no'}")

    def show_relay_peer_on_map(self, address):
        self.tabs.setCurrentWidget(self.map_page)
        if not self.map.highlight_relay(address):
            self.statusBar().showMessage(f'Block source {address} has no current map marker.', 6000)

    def map_selected(self, peer):
        table = self.peer_tables[bool(peer.get('inbound'))]
        self.peer_tabs.setCurrentWidget(table)
        for row in range(table.rowCount()):
            if table.item(row, 0).data(Qt.UserRole) == peer.get('id'):
                table.selectRow(row)
                break
        self.tabs.setCurrentWidget(self.peers_page)

    def stop_node(self):
        if self.attached:
            self.attached = False
            self.timer.stop(); self.generation += 1; self.polling = False; self.rpc = None
            self.clear_live_data(); self.set_controls(False)
            self.status.setText('DISCONNECTED')
            self.sync_label.setText('Disconnected from Knots. Your existing node keeps running.')
            self.map_count.setText('Disconnected · no live peer data')
            self.append_log('Disconnected from Knots. No stop command was sent.')
            self.statusBar().showMessage('Knots is still running independently.')
            return
        if self.process.state() == QProcess.NotRunning or self.stopping: return
        self.stopping = True
        self.timer.stop(); self.generation += 1; self.polling = False
        self.status.setText('STOPPING'); self.set_controls(True)
        self.sync_label.setText('Stopping cleanly and flushing the node database. Please wait.')
        self.append_log('Requested graceful shutdown of the GUI-owned node.')
        # SIGTERM goes only to this QProcess, never a pre-existing/live node.
        self.process.terminate()
        QTimer.singleShot(30000, self.slow_shutdown)

    def slow_shutdown(self):
        if self.stopping and self.process.state() != QProcess.NotRunning:
            self.append_log('Shutdown is still flushing data. Waiting; the node will not be force-killed.')
            self.statusBar().showMessage('Node is still stopping. Large databases may take several minutes.')

    def release_lock(self):
        if self.profile_lock is not None:
            self.profile_lock.close(); self.profile_lock = None

    def finished(self, code, status):
        requested = self.stopping
        restart = self.restart_pending
        self.restart_pending = False
        self.read_output()
        self.timer.stop(); self.generation += 1; self.polling = False; self.stopping = False
        self.rpc = None; self.password = ''; self.release_lock()
        self.activity.reset()
        self.reset_explorer()
        self.activity_blocks.clear()
        self.activity_checked = self.activity_fee_checked = float('-inf')
        self.set_controls(False)
        self.status.setText('STOPPED' if code == 0 else 'EXITED')
        self.sync_label.setText('Node stopped.' if code == 0 else 'Node exited with an error. Inspect Logs for details.')
        self.append_log(f'Node exited with code {code}.')
        self.peers = []; self.render_peers()
        self.map.update_peers([], self.settings.network, False, self.peer_brand); self.map_count.setText('Node stopped · no live connections')
        for value in self.metrics.values(): value.setText('—')
        for key in ('hash', 'time', 'checkpoint', 'uptime'): self.detail[key].setText('—')
        self.statusBar().showMessage('Node stopped cleanly.' if requested and code == 0 else f'Process exited ({code}).')
        if self.close_pending:
            QTimer.singleShot(0, self.close)
        elif restart and code == 0:
            QTimer.singleShot(0, self.start_node)

    def process_error(self, error):
        self.append_log('Process: '+self.process.errorString())
        if error == QProcess.FailedToStart:
            self.release_lock(); self.set_controls(False); self.status.setText('START FAILED')
            self.rpc = None; self.password = ''; self.stopping = False

    def closeEvent(self, event):
        if self.datum_launching:
            self.datum_launch_note.setText('Wait for the DATUM startup check to finish before closing.')
            event.ignore()
            return
        if self.monitor_restart is not None:
            self.statusBar().showMessage('Wait for the node restart command to finish before closing this window.')
            event.ignore()
            return
        if self.migration_dialog is not None and self.migration_dialog.busy:
            self.migration_dialog.raise_()
            event.ignore()
            return
        if self.attached and not self.monitor_only:
            self.stop_node()
        if self.process.state() != QProcess.NotRunning:
            if not self.close_pending:
                answer = QMessageBox.question(self, 'Stop xbtd and close?',
                    'The GUI owns the running node. Close will stop it cleanly and wait for the database to finish flushing.',
                    QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Yes)
                if answer != QMessageBox.Yes: event.ignore(); return
                self.close_pending = True
                self.stop_node()
            event.ignore()
            return
        self.timer.stop(); self.release_lock()
        if hasattr(self, 'datum_timer'):
            self.datum_timer.stop()
        if hasattr(self, 'recorder_timer'):
            self.recorder_timer.stop()
        event.accept()


class NodeWorkspace(QMainWindow):
    def __init__(self, state_dir, profile=None):
        super().__init__()
        self.state_dir = state_dir
        self.views = {}
        self.setWindowTitle('xbtd Desktop')
        self.setWindowIcon(QIcon(str(ROOT/'assets/xbtd.svg')))
        self.resize(1160, 900)
        container = QWidget()
        layout = QVBoxLayout(container)
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel('Node profile'))
        self.selector = QComboBox()
        if SAVED_ARCHIVE.is_file():
            self.selector.addItem('Archival node · Full history', 'archive')
        if SAVED_MINING.is_file() and (not SAVED_ARCHIVE.with_name('datum-xbtd.json').is_file() or profile == 'mining'):
            self.selector.addItem('Mining node · Pruned', 'mining')
        toolbar.addWidget(self.selector)
        toolbar.addStretch()
        layout.addLayout(toolbar)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(container)
        self.selector.currentIndexChanged.connect(self.change_profile)
        self.select_profile(profile)
        self.change_profile()

    def select_profile(self, profile):
        index = self.selector.findData(profile) if profile else -1
        if index >= 0:
            self.selector.setCurrentIndex(index)

    def change_profile(self, _=None):
        profile = self.selector.currentData()
        if profile not in self.views:
            settings = {'mining': SAVED_MINING, 'archive': SAVED_ARCHIVE}.get(profile)
            sync_target = None
            if profile == 'archive':
                try:
                    sync_target = read_sync_target(SAVED_ARCHIVE.with_name('sync-target.json'))
                except (OSError, ValueError, KeyError, TypeError) as error:
                    self.statusBar().showMessage(f'Archival ETA reference unavailable: {error}')
            view = MainWindow(self.state_dir, settings, sync_target)
            view.setWindowFlags(Qt.Widget)
            self.stack.addWidget(view)
            self.views[profile] = view
        self.stack.setCurrentWidget(self.views[profile])

    def closeEvent(self, event):
        for profile, view in self.views.items():
            if (view.datum_launching or view.monitor_restart is not None or view.process.state() != QProcess.NotRunning or
                    (view.migration_dialog is not None and view.migration_dialog.busy)):
                self.select_profile(profile)
                was_closing = view.close_pending
                if not view.close():
                    event.ignore()
                    if view.close_pending and not was_closing:
                        view.process.finished.connect(self.close_after_shutdown)
                    return
        for view in self.views.values():
            view.close()
        event.accept()

    def close_after_shutdown(self, *_):
        QTimer.singleShot(0, self.close)


def read_sync_target(path):
    return SyncTarget.from_reference(json.loads(path.read_text()))


def workspace_server(state_dir, profile):
    identity = str(state_dir.resolve()).encode()
    name = f'xbtd-desktop-{os.getuid()}-{hashlib.sha256(identity).hexdigest()[:16]}'
    directory = Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
    lock = QLockFile(str(directory/(name+'.lock')))
    if not lock.tryLock(2000):
        raise RuntimeError('Could not acquire the desktop workspace lock.')
    try:
        client = QLocalSocket()
        client.connectToServer(name)
        if client.waitForConnected(500):
            client.write((profile or 'current').encode()+b'\n')
            client.flush()
            if client.bytesToWrite():
                client.waitForBytesWritten(500)
            client.disconnectFromServer()
            return None
        server = QLocalServer()
        server.setSocketOptions(QLocalServer.UserAccessOption)
        if not server.listen(name):
            QLocalServer.removeServer(name)
            if not server.listen(name):
                raise RuntimeError(server.errorString())
        return server
    finally:
        lock.unlock()


def connect_workspace_server(server, window):
    def accept():
        socket = server.nextPendingConnection()
        socket.disconnected.connect(socket.deleteLater)

        def activate():
            if not socket.canReadLine():
                return
            profile = bytes(socket.readLine(32)).decode(errors='replace').strip()
            window.select_profile(profile)
            if window.isMinimized():
                window.showNormal()
            window.raise_()
            window.activateWindow()
            socket.disconnectFromServer()

        socket.readyRead.connect(activate)
        activate()

    server.newConnection.connect(accept)


def main():
    parser = argparse.ArgumentParser(description='xbtd native desktop GUI')
    parser.add_argument('--state-dir', type=Path,
                        help='Open an independent desktop state directory unless a workspace profile is selected')
    parser.add_argument('--monitor-settings', type=Path, help='Show a running xbtd profile without managing its process')
    parser.add_argument('--workspace-profile', choices=('mining', 'archive'),
                        help='Select a profile in the shared desktop workspace')
    parser.add_argument('--sync-target', type=Path, help='Verified chain transaction reference for IBD estimates')
    args = parser.parse_args()
    sync_target = None
    if args.sync_target:
        try:
            sync_target = read_sync_target(args.sync_target)
        except (OSError, ValueError, KeyError, TypeError) as error:
            parser.error(f'could not load sync reference: {error}')
    app = QApplication(sys.argv[:1])
    app.setApplicationName('xbtd Desktop'); app.setOrganizationName('xbtd')
    app.setStyle('Fusion'); app.setStyleSheet(STYLE)
    state_dir = args.state_dir or DEFAULT_STATE
    standalone = args.state_dir is not None and args.workspace_profile is None
    if args.monitor_settings or standalone or not (SAVED_MINING.is_file() or SAVED_ARCHIVE.is_file()):
        window = MainWindow(state_dir, args.monitor_settings, sync_target)
    else:
        try:
            server = workspace_server(state_dir, args.workspace_profile)
        except RuntimeError as error:
            QMessageBox.warning(None, 'xbtd Desktop', str(error))
            return
        if server is None:
            return
        window = NodeWorkspace(state_dir, args.workspace_profile)
        connect_workspace_server(server, window)
    window.show()
    sys.exit(app.exec_())

if __name__ == '__main__':
    main()
