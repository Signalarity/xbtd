"""Manage the archival profile's local Electrum service."""

import json
import sys

from PyQt5.QtCore import QProcess, QTimer
from PyQt5.QtWidgets import (
    QApplication, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QVBoxLayout, QWidget,
)

from core import ROOT

UNIT = 'xbtd-electrum.service'
RUNNER = ROOT / 'scripts/run-electrum.py'
ENDPOINT = 'tcp://127.0.0.1:50001'


class ElectrumPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.operation = QProcess(self)
        self.operation.finished.connect(self.operation_finished)
        self.operation.errorOccurred.connect(self.operation_error)
        self.query = QProcess(self)
        self.query.finished.connect(self.status_finished)
        self.timer = QTimer(self)
        self.timer.setInterval(8000)
        self.timer.timeout.connect(self.refresh)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.state = QLabel('Checking service…')
        self.state.setWordWrap(True)
        form.addRow('Server', self.state)
        endpoint = QLineEdit(ENDPOINT)
        endpoint.setReadOnly(True)
        form.addRow('Local endpoint', endpoint)
        self.height = QLabel('—')
        form.addRow('Indexed blocks', self.height)
        layout.addLayout(form)

        controls = QHBoxLayout()
        self.start = QPushButton('Start server')
        self.start.setObjectName('Primary')
        self.start.setEnabled(False)
        self.start.clicked.connect(self.start_service)
        controls.addWidget(self.start)
        self.stop = QPushButton('Stop server')
        self.stop.setEnabled(False)
        self.stop.clicked.connect(self.stop_service)
        controls.addWidget(self.stop)
        copy = QPushButton('Copy endpoint')
        copy.clicked.connect(lambda: QApplication.clipboard().setText(ENDPOINT))
        controls.addWidget(copy)
        controls.addStretch()
        layout.addLayout(controls)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        layout.addWidget(QLabel('Service log'))
        self.logs = QPlainTextEdit()
        self.logs.setReadOnly(True)
        layout.addWidget(self.logs, 1)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def refresh(self):
        if (self.operation.state() == QProcess.NotRunning
                and self.query.state() == QProcess.NotRunning):
            self.query.start(sys.executable, [str(RUNNER), '--status'])

    def status_finished(self, _code, _status):
        try:
            status = json.loads(bytes(self.query.readAllStandardOutput()))
        except (ValueError, TypeError):
            self.state.setText('Unable to read service status.')
            return
        if self.operation.state() != QProcess.NotRunning:
            return
        self.state.setText(status['message'])
        self.height.setText(status['height'])
        self.logs.setPlainText(status['log'])
        self.logs.verticalScrollBar().setValue(self.logs.verticalScrollBar().maximum())
        self.start.setEnabled(status['can_start'])
        self.stop.setEnabled(status['can_stop'])

    def start_service(self):
        self.run_operation('systemd-run', [
            '--user', '--collect', f'--unit={UNIT}', '--description=XBT archival Electrum',
            '--property=Requisite=xbtd-archive.service', '--property=After=xbtd-archive.service',
            '--property=PartOf=xbtd-archive.service', '--property=Nice=10',
            '--property=IOWeight=25', '--property=KillMode=mixed',
            '--property=TimeoutStopSec=120', '--property=Restart=on-failure',
            '--property=RestartSec=20', sys.executable, str(RUNNER),
        ])

    def stop_service(self):
        self.run_operation('systemctl', ['--user', 'stop', UNIT])

    def run_operation(self, command, args):
        self.message.clear()
        self.start.setEnabled(False)
        self.stop.setEnabled(False)
        self.operation.start(command, args)

    def operation_finished(self, code, _status):
        error = bytes(self.operation.readAllStandardError()).decode(errors='replace').strip()
        if code:
            self.message.setText(error or 'Service command failed. See the log.')
        self.refresh()

    def operation_error(self, _error):
        self.message.setText(self.operation.errorString())
        self.refresh()
