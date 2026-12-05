#!/usr/bin/env python3
"""Verify that a retired Knots dashboard profile opens as xbtd-only."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'gui'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt5.QtCore import QProcess
from PyQt5.QtWidgets import QApplication
from app import MainWindow
from core import Settings, save_settings


def main():
    app = QApplication([])
    with TemporaryDirectory() as directory:
        state = Path(directory)
        save_settings(state / 'settings.json', Settings(backend='existing', network='mainnet'))
        window = MainWindow(state)
        window.show()
        app.processEvents()
        assert window.settings.backend == 'managed'
        assert window.start_button.text() == 'Start xbtd node'
        assert not {'backend', 'existing_datadir', 'existing_rpc_port'} & window.inputs.keys()
        assert window.rpc is None and not window.attached and not window.timer.isActive()
        assert window.process.state() == QProcess.NotRunning
        window.close()
    print('Legacy Knots dashboard settings open as xbtd-only without starting or attaching to a node.')


if __name__ == '__main__':
    main()
