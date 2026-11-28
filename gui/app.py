#!/usr/bin/env python3
"""Native Qt desktop controller for the locally built xbtd executable."""
from __future__ import annotations
import argparse
from dataclasses import replace
from datetime import datetime, timezone
import fcntl
import html
import math
from pathlib import Path
import sys
import time

from PyQt5.QtCore import QObject, QPointF, QProcess, QRunnable, QThreadPool, QTimer, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPolygonF
from PyQt5.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout,
    QFrame, QGraphicsEllipseItem, QGraphicsScene, QGraphicsView, QGridLayout,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPlainTextEdit, QPushButton, QScrollArea, QSpinBox, QTabWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget)

from core import DEFAULT_STATE, LocalRPC, ReadOnlyKnotsRPC, NETWORKS, ROOT, Settings, load_settings, node_arguments, prepare_profile, save_settings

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
    def __init__(self, generation, rpc, method=None, params=()):
        super().__init__()
        self.generation, self.rpc, self.method, self.params = generation, rpc, method, params
        self.signals = WorkerSignals()

    def run(self):
        try:
            value = self.rpc.call(self.method, *self.params) if self.method else self.rpc.snapshot()
            self.signals.done.emit(self.generation, value, '')
        except Exception as error:
            self.signals.done.emit(self.generation, None, str(error))


class PeerDot(QGraphicsEllipseItem):
    def __init__(self, peer, x, y, callback):
        super().__init__(-9, -9, 18, 18)
        self.peer, self.callback = peer, callback
        self.setPos(x, y)
        self.setBrush(QColor('#7a818d' if peer.get('inbound') else '#e0e2e6'))
        self.setPen(QPen(QColor('#121315'), 2))
        self.setCursor(Qt.PointingHandCursor)
        self.setZValue(2)
        transport = 'encrypted v2' if peer.get('v2_connection') else 'v1'
        self.setToolTip(html.escape(f"{peer.get('addr', '?')}\n{peer.get('subver', '')}\n"
            f"{'Inbound' if peer.get('inbound') else 'Outbound'} · {transport}\n"
            f"Received {human_bytes(peer.get('bytesrecv'))}"))

    def mousePressEvent(self, event):
        self.callback(self.peer)
        super().mousePressEvent(event)


class PeerMap(QGraphicsView):
    peerSelected = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.Antialiasing)
        self.setBackgroundBrush(QColor('#111214'))
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setMinimumHeight(340)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.peers, self.network, self.live = [], 'regtest', False
        self.node_label = 'xbtd'

    def update_peers(self, peers, network, live=True, node_label='xbtd'):
        previous = ([(p.get('id'),p.get('addr'),p.get('inbound')) for p in self.peers], self.network, self.live)
        changed = previous != ([(p.get('id'),p.get('addr'),p.get('inbound')) for p in peers], network, live)
        transform, center = self.transform(), self.mapToScene(self.viewport().rect().center())
        self.peers, self.network, self.live = peers, network, live
        self.node_label = node_label
        scene = self.scene()
        scene.clear()
        center = scene.addEllipse(-43, -43, 86, 86, QPen(QColor('#d7dbe1'), 2), QColor('#292d34'))
        center.setToolTip(f'Your local {node_label} node. Only directly connected peers are shown.')
        center.setZValue(3)
        title = scene.addText(node_label, QFont('DejaVu Sans', 16, QFont.Bold))
        title.setDefaultTextColor(QColor('#eff0f2'))
        title.setZValue(4)
        title.setPos(-title.boundingRect().width()/2, -19)
        label = scene.addText(network.upper(), QFont('DejaVu Sans', 8))
        label.setDefaultTextColor(QColor('#a1a8b4'))
        label.setZValue(4)
        label.setPos(-label.boundingRect().width()/2, 49)
        displayed = sorted(peers, key=lambda p: p.get('id', 0))[:120]
        for index, peer in enumerate(displayed):
            ring, slot = divmod(index, 24)
            on_ring = min(24, len(displayed)-ring*24)
            angle = -math.pi/2 + slot*2*math.pi/on_ring + ring*.12
            radius = 180 + ring*115
            x, y = math.cos(angle)*radius, math.sin(angle)*radius
            scene.addLine(0, 0, x, y, QPen(QColor('#444a54'), 1))
            # Arrows describe our connection direction, not peer-to-peer links.
            direction = -1 if peer.get('inbound') else 1
            ux, uy = math.cos(angle)*direction, math.sin(angle)*direction
            ax, ay = x*.58, y*.58
            arrow = QPolygonF([QPointF(ax+ux*7, ay+uy*7),
                QPointF(ax-ux*5-uy*4, ay-uy*5+ux*4), QPointF(ax-ux*5+uy*4, ay-uy*5-ux*4)])
            scene.addPolygon(arrow, QPen(Qt.NoPen), QColor('#828a98'))
            scene.addItem(PeerDot(peer, x, y, self.peerSelected.emit))
            text = scene.addText('Peer '+str(peer.get('id','?')), QFont('DejaVu Sans', 10))
            text.setDefaultTextColor(QColor('#b8bec8'))
            text.setPos(x-text.boundingRect().width()/2, y+12)
        if not displayed:
            message = 'No connected peers' if live else 'Start the node to view live peers'
            text = scene.addText(message, QFont('DejaVu Sans', 11))
            text.setDefaultTextColor(QColor('#969da8'))
            text.setPos(-text.boundingRect().width()/2, 105)
        scene.setSceneRect(scene.itemsBoundingRect().adjusted(-55, -55, 55, 55))
        if changed:
            self.reset_view()
        else:
            self.setTransform(transform)
            self.centerOn(center)

    def reset_view(self):
        self.fitInView(self.sceneRect(), Qt.KeepAspectRatio)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reset_view()

    def wheelEvent(self, event):
        factor = 1.15 if event.angleDelta().y() > 0 else 1/1.15
        scale = self.transform().m11()*factor
        if .15 <= scale <= 6:
            self.scale(factor, factor)


class MainWindow(QMainWindow):
    def __init__(self, state_dir=DEFAULT_STATE):
        super().__init__()
        self.state_dir = Path(state_dir)
        self.settings_file = self.state_dir/'settings.json'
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
        self.stopping = False
        self.close_pending = False
        self.migration_dialog = None
        self.profile_lock = None
        self.password = ''
        self.started_at = 0
        self.peers = []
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
        self.map.update_peers([], self.settings.network, False, 'Knots' if self.settings.backend == 'existing' else 'xbtd')
        if self.settings.backend == 'existing' and self.settings.auto_connect and not error:
            QTimer.singleShot(0, self.start_node)
        if error:
            self.append_log('Settings were not loaded: '+error)
            QTimer.singleShot(0, lambda: QMessageBox.warning(self, 'Settings could not be loaded', error+'\nDefaults are shown.'))

    def build_ui(self):
        container = QWidget()
        self.setCentralWidget(container)
        outer = QVBoxLayout(container)
        outer.setContentsMargins(26, 22, 26, 20)
        header = QHBoxLayout()
        title = QLabel('xbtd'); title.setObjectName('Title'); header.addWidget(title)
        subtitle = QLabel('BITCOIN BLAKE2b  /  NODE CONTROL'); subtitle.setObjectName('Subtle'); header.addWidget(subtitle)
        header.addStretch()
        self.status = QLabel('STOPPED'); self.status.setObjectName('Status'); header.addWidget(self.status)
        outer.addLayout(header)
        self.warning = warning = QLabel('Experimental XBT node • Full mainnet validation and complete Knots filter parity remain unverified. No wallet or signing features.')
        warning.setObjectName('Warning'); warning.setWordWrap(True); outer.addWidget(warning)
        controls = QHBoxLayout()
        self.network_label = QLabel(); controls.addWidget(self.network_label); controls.addStretch()
        self.start_button = QPushButton('Start node'); self.start_button.setObjectName('Primary'); self.start_button.clicked.connect(self.start_node)
        self.stop_button = QPushButton('Stop node'); self.stop_button.setEnabled(False); self.stop_button.clicked.connect(self.stop_node)
        self.refresh_button = QPushButton('Refresh'); self.refresh_button.setEnabled(False); self.refresh_button.clicked.connect(self.poll)
        for button in (self.start_button, self.stop_button, self.refresh_button): controls.addWidget(button)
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
        peers_page = QWidget(); pv = QVBoxLayout(peers_page)
        note = QLabel('Live connections only. Select a peer to inspect it. V2 describes transport encryption, not transaction privacy.'); note.setWordWrap(True); note.setObjectName('Subtle'); pv.addWidget(note)
        self.peer_table = QTableWidget(0, 7)
        self.peer_table.setHorizontalHeaderLabels(['Address', 'Direction', 'Client', 'Height reported', 'Ping', 'Transport', 'Received'])
        self.peer_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.peer_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.peer_table.setSelectionBehavior(QTableWidget.SelectRows); self.peer_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.peer_table.setAlternatingRowColors(True); self.peer_table.itemSelectionChanged.connect(self.table_selected)
        pv.addWidget(self.peer_table, 1)
        self.peer_detail = QLabel('No peer selected.'); self.peer_detail.setWordWrap(True); self.peer_detail.setTextFormat(Qt.PlainText); self.peer_detail.setTextInteractionFlags(Qt.TextSelectableByMouse); pv.addWidget(self.peer_detail)
        self.tabs.addTab(peers_page, 'Peers')
        map_page = QWidget(); mv = QVBoxLayout(map_page)
        map_header = QHBoxLayout(); label = QLabel('LIVE CONNECTION MAP'); label.setObjectName('Subtle'); map_header.addWidget(label); map_header.addStretch()
        reset = QPushButton('Fit map'); reset.clicked.connect(lambda: self.map.reset_view()); map_header.addWidget(reset); mv.addLayout(map_header)
        self.map = PeerMap(); self.map.peerSelected.connect(self.map_selected); mv.addWidget(self.map, 1)
        self.map_count = QLabel(''); mv.addWidget(self.map_count)
        description = QLabel('Your node is at the center. Arrows show inbound/outbound connections. Click a peer for details; scroll to zoom and drag to pan. Hover for addresses. This is a topology map, not a geographic map; no IP addresses are sent to a geolocation service. Connections between remote peers are unknown.'); description.setWordWrap(True); description.setObjectName('Subtle'); mv.addWidget(description)
        self.tabs.addTab(map_page, 'Node map')
        self.build_settings()
        logs_page = QWidget(); lv = QVBoxLayout(logs_page)
        self.logs = QPlainTextEdit(); self.logs.setReadOnly(True); self.logs.setMaximumBlockCount(2000); self.logs.setFont(QFont('DejaVu Sans Mono', 10)); lv.addWidget(self.logs)
        row = QHBoxLayout(); row.addWidget(QLabel('Latest 2,000 console lines. Node log files remain in the profile.')); row.addStretch()
        clear = QPushButton('Clear view'); clear.clicked.connect(self.logs.clear); row.addWidget(clear); lv.addLayout(row)
        self.tabs.addTab(logs_page, 'Logs')
        self.statusBar().showMessage('Ready. Start a node when you are ready; nothing starts automatically.')

    def build_settings(self):
        page = QWidget(); layout = QVBoxLayout(page)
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
        auto = QCheckBox('Automatically reconnect to existing Knots when the GUI opens')
        self.inputs['auto_connect'] = auto; form.addRow('', auto)
        network = QComboBox()
        for title, value in [('Local regtest — test coins', 'regtest'), ('XBT mainnet — experimental', 'mainnet'), ('XBT testnet4 — experimental', 'testnet4')]: network.addItem(title, value)
        self.inputs['network'] = network; form.addRow('Network', network)
        path_row = QHBoxLayout(); path = QLineEdit(); self.inputs['data_root'] = path; path_row.addWidget(path)
        self.data_browse = browse = QPushButton('Choose…'); browse.clicked.connect(self.browse_folder); path_row.addWidget(browse); form.addRow('Data root', path_row)
        for key, label, low, high, suffix in [('p2p_port', 'Peer port', 1024, 65535, ''), ('rpc_port', 'Local RPC port', 1024, 65535, ''),
                ('max_peers', 'Maximum connections', 8, 1000, ''), ('cache_mib', 'UTXO cache', 64, 4096, ' MiB'),
                ('prune_mib', 'Prune target (0 = disabled)', 0, 10000000, ' MiB'), ('poll_seconds', 'Dashboard refresh', 2, 60, ' sec')]:
            widget = QSpinBox(); widget.setRange(low, high); widget.setSuffix(suffix); self.inputs[key] = widget; form.addRow(label, widget)
        for key, label in [('listen', 'Listen for incoming peers'), ('public_listen', 'Bind peer listener to all IPv4 interfaces'),
                ('dns_seed', 'Discover peers using DNS seeds'), ('tx_index', 'Maintain transaction index (incompatible with pruning)'),
                ('blocks_only', 'Blocks only — do not relay transactions'), ('v2_transport', 'Enable encrypted v2 peer transport'),
                ('reject_replacement', 'Reject replacement transactions'), ('connect_only', 'Connect only to the explicit peers below')]:
            widget = QCheckBox(label); self.inputs[key] = widget; form.addRow('', widget)
        proxy = QLineEdit(); proxy.setPlaceholderText('Optional SOCKS5 host:port, e.g. 127.0.0.1:9050'); self.inputs['proxy'] = proxy; form.addRow('SOCKS5 proxy', proxy)
        peers = QPlainTextEdit(); peers.setMaximumHeight(105); peers.setPlaceholderText('One host:port per line. Example: 127.0.0.1:8333\nRegtest will only connect to other regtest nodes.'); self.inputs['peers'] = peers; form.addRow('Explicit peers', peers)
        level = QComboBox(); level.addItems(['trace', 'debug', 'info', 'warn', 'error']); self.inputs['log_level'] = level; form.addRow('Log verbosity', level)
        scroll.setWidget(self.form_widget); layout.addWidget(scroll, 1)
        footer = QHBoxLayout(); self.settings_note = QLabel(''); footer.addWidget(self.settings_note, 1)
        self.save_button = QPushButton('Save settings'); self.save_button.setObjectName('Primary'); self.save_button.clicked.connect(self.save_options); footer.addWidget(self.save_button); layout.addLayout(footer)
        self.tabs.addTab(page, 'Settings')
        network.currentIndexChanged.connect(self.network_changed)
        backend.currentIndexChanged.connect(self.backend_changed)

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
        self.backend_changed()
        self.update_network_labels(self.settings)

    def network_changed(self):
        network = self.inputs['network'].currentData()
        ports = NETWORKS[network]
        self.inputs['p2p_port'].setValue(ports[0]); self.inputs['rpc_port'].setValue(ports[1])
        self.inputs['existing_rpc_port'].setValue({'mainnet':8332, 'regtest':18443, 'testnet4':48332}[network])
        self.settings_note.setText('Network changed. Save or connect/start to apply.')

    def backend_changed(self):
        existing = self.inputs['backend'].currentData() == 'existing'
        active = self.attached or self.process.state() != QProcess.NotRunning
        for name, widget in self.inputs.items():
            external = name in ('existing_datadir','existing_rpc_port','auto_connect')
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
        self.warning.setText(
            'Existing Knots mode · Reuses your node’s validated chain · Read-only dashboard and peer map · No wallet access or second IBD'
            if existing else 'Experimental XBT node · Full mainnet validation and complete Knots filter parity remain unverified. No wallet or signing features.')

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
            elif name in ('network','backend'): values[name] = widget.currentData()
            elif isinstance(widget, QComboBox): values[name] = widget.currentText()
            else: values[name] = widget.text().strip()
        return Settings(**values).validate()

    def save_options(self):
        if self.process.state() != QProcess.NotRunning or self.attached: return
        try:
            settings = self.options()
            save_settings(self.settings_file, settings)
            self.settings = settings
            self.update_network_labels(settings)
            self.settings_note.setText('Settings saved. They will be used on the next start.')
            self.map.update_peers([], settings.network, False, 'Knots' if settings.backend == 'existing' else 'xbtd')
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
        self.backend_changed()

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
            self.map.update_peers([], settings.network, False, 'Knots' if settings.backend == 'existing' else 'xbtd')
            self.append_log(f'Starting {settings.network} node. Data: {directory}')
            self.process.setProgram(str(executable)); self.process.setArguments(node_arguments(settings))
            self.process.setWorkingDirectory(str(ROOT)); self.process.start()
        except Exception as error:
            self.release_lock()
            self.set_controls(False)
            QMessageBox.warning(self, 'Could not start node', str(error))

    def started(self):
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

    def poll(self):
        if (self.process.state() != QProcess.Running and not self.attached) or not self.rpc or self.polling or self.stopping: return
        self.polling = True
        task = RpcTask(self.generation, self.rpc)
        task.signals.done.connect(self.snapshot_ready)
        self.thread_pool.start(task)

    def snapshot_ready(self, generation, snapshot, error):
        if generation != self.generation: return
        self.polling = False
        if self.stopping or (self.process.state() != QProcess.Running and not self.attached): return
        if error:
            self.status.setText('RPC UNAVAILABLE')
            self.sync_label.setText('Cannot read existing Knots RPC. Check its data folder, RPC port, selected network, and whether Knots is running.' if self.attached else 'Waiting for local RPC. Check Logs if startup does not complete.')
            self.statusBar().showMessage('Local RPC: '+error)
            self.clear_live_data()
            self.map_count.setText('RPC unavailable · live peer data cleared')
            return
        chain = snapshot['chain']
        if chain.get('chain') != self.settings.network:
            self.clear_live_data()
            self.status.setText('NETWORK MISMATCH')
            self.sync_label.setText('RPC reported a different network. No chain data is displayed; inspect Logs and port settings.')
            self.statusBar().showMessage('Expected '+self.settings.network+', received '+str(chain.get('chain')))
            return
        self.status.setText('CONNECTED · KNOTS' if self.attached else 'RUNNING')
        self.peers = snapshot['peers']
        height = int(chain['blocks'])
        self.metrics['height'].setText(f'{height:,}')
        self.metrics['peers'].setText(str(len(self.peers)))
        self.metrics['mempool'].setText(f"{snapshot['mempool'].get('size', 0):,}")
        traffic = snapshot['traffic']
        self.metrics['traffic'].setText(human_bytes(traffic.get('totalbytesrecv'))+' / '+human_bytes(traffic.get('totalbytessent')))
        reported = max([int(peer.get('currentheight') or peer.get('startingheight') or 0) for peer in self.peers]+[0])
        if self.attached and 'initialblockdownload' in chain:
            message = ('Knots reports initial sync in progress' if chain['initialblockdownload'] else 'Knots reports initial sync complete')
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
        self.map.update_peers(self.peers, self.settings.network, node_label='Knots' if self.attached else 'xbtd')
        self.map_count.setText(f'{len(self.peers)} connected peers · {min(len(self.peers),120)} displayed · light = outbound, gray = inbound')
        self.statusBar().showMessage('Updated '+datetime.now().strftime('%H:%M:%S')+' · authenticated local RPC')

    def clear_live_data(self):
        self.peers = []
        self.peer_table.setRowCount(0)
        self.peer_detail.setText('No live peer data.')
        self.map.update_peers([], self.settings.network, False, 'Knots' if self.settings.backend == 'existing' else 'xbtd')
        for metric in self.metrics.values(): metric.setText('—')
        for key in ('hash', 'time', 'checkpoint', 'uptime'): self.detail[key].setText('—')

    def render_peers(self):
        selected = self.peer_table.currentRow()
        self.peer_table.blockSignals(True)
        self.peer_table.setRowCount(len(self.peers))
        for row, peer in enumerate(self.peers):
            ping = peer.get('pingtime', 0)
            values = [peer.get('addr', '?'), 'Inbound' if peer.get('inbound') else 'Outbound', peer.get('subver', '?'),
                      str(peer.get('currentheight') or peer.get('startingheight') or 0),
                      f'{ping*1000:.0f} ms' if ping else '—', 'Encrypted v2' if peer.get('v2_connection') else 'v1', human_bytes(peer.get('bytesrecv'))]
            for col, value in enumerate(values): self.peer_table.setItem(row, col, QTableWidgetItem(str(value)))
        if 0 <= selected < len(self.peers): self.peer_table.selectRow(selected)
        self.peer_table.blockSignals(False)
        self.table_selected()

    def table_selected(self):
        row = self.peer_table.currentRow()
        if 0 <= row < len(self.peers): self.show_peer(self.peers[row])
        else: self.peer_detail.setText('No peer selected.')

    def show_peer(self, peer):
        services = str(peer.get('services', '0'))
        try: blake = bool(int(services, 16)&(1 << 28))
        except ValueError: blake = False
        self.peer_detail.setText(f"Peer {peer.get('id', '?')} · {peer.get('addr', '?')}\n{peer.get('subver', '')}\n"
            f"Services: {services} · Advertises BLAKE2b: {'yes' if blake else 'no'} · Ban score: {peer.get('banscore', 0)}\n"
            f"Received {human_bytes(peer.get('bytesrecv'))} · Sent {human_bytes(peer.get('bytessent'))} · Sync peer: {'yes' if peer.get('syncnode') else 'no'}")

    def map_selected(self, peer):
        for row, item in enumerate(self.peers):
            if item.get('id') == peer.get('id'): self.peer_table.selectRow(row); break
        self.show_peer(peer)
        self.tabs.setCurrentIndex(1)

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
        self.read_output()
        self.timer.stop(); self.generation += 1; self.polling = False; self.stopping = False
        self.rpc = None; self.password = ''; self.release_lock()
        self.set_controls(False)
        self.status.setText('STOPPED' if code == 0 else 'EXITED')
        self.sync_label.setText('Node stopped.' if code == 0 else 'Node exited with an error. Inspect Logs for details.')
        self.append_log(f'Node exited with code {code}.')
        self.peers = []; self.peer_table.setRowCount(0); self.peer_detail.setText('No peer selected.')
        self.map.update_peers([], self.settings.network, False, 'Knots' if self.settings.backend == 'existing' else 'xbtd'); self.map_count.setText('Node stopped · no live connections')
        for value in self.metrics.values(): value.setText('—')
        for key in ('hash', 'time', 'checkpoint', 'uptime'): self.detail[key].setText('—')
        self.statusBar().showMessage('Node stopped cleanly.' if requested and code == 0 else f'Process exited ({code}).')
        if self.close_pending: QTimer.singleShot(0, self.close)

    def process_error(self, error):
        self.append_log('Process: '+self.process.errorString())
        if error == QProcess.FailedToStart:
            self.release_lock(); self.set_controls(False); self.status.setText('START FAILED')
            self.rpc = None; self.password = ''; self.stopping = False

    def closeEvent(self, event):
        if self.migration_dialog is not None and self.migration_dialog.busy:
            self.migration_dialog.raise_()
            event.ignore()
            return
        if self.attached:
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
        event.accept()


def main():
    parser = argparse.ArgumentParser(description='xbtd native desktop GUI')
    parser.add_argument('--state-dir', type=Path, default=DEFAULT_STATE)
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    app.setApplicationName('xbtd Desktop'); app.setOrganizationName('xbtd')
    app.setStyle('Fusion'); app.setStyleSheet(STYLE)
    window = MainWindow(args.state_dir); window.show()
    sys.exit(app.exec_())

if __name__ == '__main__':
    main()
