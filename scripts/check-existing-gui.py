#!/usr/bin/env python3
"""Read-only live GUI check. Refuses managed mode; never launches/stops a node."""
import argparse
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'gui'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt5.QtCore import QProcess
from PyQt5.QtWidgets import QApplication
from app import MainWindow, STYLE
from core import DEFAULT_STATE, ReadOnlyKnotsRPC, load_settings


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--state-dir', type=Path, default=DEFAULT_STATE)
    parser.add_argument('--artifacts', type=Path, default=ROOT.parent/'build/xbtd-existing-gui-artifacts')
    args = parser.parse_args()
    settings = load_settings(args.state_dir/'settings.json')
    if settings.backend != 'existing':
        raise SystemExit('Select existing-node mode first. This check will not start a managed node.')
    app = QApplication([]); app.setStyle('Fusion'); app.setStyleSheet(STYLE)
    window = MainWindow(args.state_dir); window.show()
    args.artifacts.mkdir(parents=True, exist_ok=True)
    try:
        if not settings.auto_connect: window.start_node()
        deadline = time.monotonic()+30
        while time.monotonic() < deadline and window.status.text() != 'CONNECTED · KNOTS':
            app.processEvents(); time.sleep(.04)
        if window.status.text() != 'CONNECTED · KNOTS':
            raise RuntimeError('Could not connect: '+window.statusBar().currentMessage())
        assert window.process.state() == QProcess.NotRunning
        assert window.map.node_label == 'Knots'
        assert window.map.peers == window.peers
        report = {'backend':'existing Knots', 'network':settings.network,
                  'blocks':window.metrics['height'].text(), 'peers':len(window.peers),
                  'checkpoint':window.detail['checkpoint'].text(), 'newNodeProcessStarted':False}
        app.processEvents(); window.grab().save(str(args.artifacts/'overview.png'))
        window.tabs.setCurrentIndex(2); app.processEvents(); window.map.reset_view(); app.processEvents()
        window.grab().save(str(args.artifacts/'node-map.png'))
        window.close(); app.processEvents(); window.thread_pool.waitForDone(15000)
        # A successful read after GUI close confirms that no stop RPC was sent.
        status = ReadOnlyKnotsRPC(settings).snapshot()
        report['nodeStillRunningAfterClose'] = bool(status['chain'])
        (args.artifacts/'result.json').write_text(json.dumps(report, indent=2)+'\n')
        print(json.dumps(report, indent=2))
    finally:
        window.close(); window.thread_pool.waitForDone(15000)

if __name__ == '__main__':
    main()
