#!/usr/bin/env python3
"""Exercise the real Qt controller and real temporary nodes on isolated regtest."""
import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'gui'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt5.QtCore import QProcess
from PyQt5.QtWidgets import QApplication, QMessageBox
from unittest.mock import patch
from app import MainWindow, STYLE
from core import ReadOnlyKnotsRPC, Settings, save_settings, load_settings


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0)); return sock.getsockname()[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--knots-bin', type=Path, required=True)
    parser.add_argument('--artifacts', type=Path, default=ROOT.parent/'build/xbtd-gui-artifacts')
    args = parser.parse_args()
    args.artifacts.mkdir(parents=True, exist_ok=True)
    app = QApplication([]); app.setStyle('Fusion'); app.setStyleSheet(STYLE)
    checks = []
    with tempfile.TemporaryDirectory(prefix='xbtd-gui-check-') as tmp:
        base = Path(tmp); knots_dir = base/'knots'; knots_dir.mkdir(); krpc, kp2p = port(), port()
        cli = [str(args.knots_bin/'bitcoin-cli'), '-regtest', f'-datadir={knots_dir}', f'-rpcport={krpc}']
        def knots(method, *params):
            response = subprocess.run(cli+[method]+[str(v) for v in params], capture_output=True, text=True, timeout=10)
            if response.returncode: raise RuntimeError(response.stderr)
            try: return json.loads(response.stdout)
            except json.JSONDecodeError: return response.stdout.strip()
        node_log = (base/'knots.log').open('w')
        node = subprocess.Popen([str(args.knots_bin/'bitcoind'), '-regtest', f'-datadir={knots_dir}',
            f'-rpcport={krpc}', f'-port={kp2p}', f'-bind=127.0.0.1:{kp2p}', '-connect=0',
            '-dnsseed=0', '-discover=0', '-upnp=0', '-natpmp=0', '-listenonion=0', '-onion=0',
            '-testactivationheight=blake2b@20', '-blake2b_headline=xbtd isolated compatibility test',
            '-rdtsexpiry=1819756800'], stdout=node_log, stderr=subprocess.STDOUT)
        settings = Settings(data_root=str(base/'profiles'), p2p_port=port(), rpc_port=port(),
            peers=f'127.0.0.1:{kp2p}', connect_only=True, poll_seconds=2, cache_mib=64)
        state = base/'gui'; save_settings(state/'settings.json', settings)
        window = MainWindow(state); window.show()
        def wait(predicate, label, timeout=45):
            deadline = time.monotonic()+timeout
            while time.monotonic() < deadline:
                app.processEvents()
                try:
                    if predicate(): return
                except Exception: pass
                if node.poll() is not None: raise RuntimeError('Knots exited during '+label)
                time.sleep(.03)
            raise RuntimeError('Timed out: '+label)
        try:
            wait(lambda: knots('getblockcount') == 0, 'Knots startup')
            window.start_node()
            wait(lambda: window.status.text() == 'RUNNING', 'GUI TLS RPC startup')
            assert window.process.state() == QProcess.Running
            assert not window.form_widget.isEnabled()
            assert window.metrics['height'].text() == '0'
            checks.append('GUI starts real xbtd, authenticates TLS RPC, and locks settings while running')
            knots('generatetoaddress', 25, 'mipcBbFg9gMiCh81Kj8tqqdgoZub1ZJRfn')
            wait(lambda: window.metrics['height'].text() == '25' and window.peer_tables[False].rowCount() == 1, 'GUI sync and peer map', 90)
            assert len(window.map.peers) == 1
            assert window.map.peers[0]['addr'] == f'127.0.0.1:{kp2p}'
            checks.append('GUI displays real block height and a live Knots peer after BLAKE2b activation')
            app.processEvents(); window.grab().save(str(args.artifacts/'overview.png'))
            window.tabs.setCurrentIndex(2); app.processEvents(); window.map.reset_view(); app.processEvents()
            window.grab().save(str(args.artifacts/'node-map.png'))
            window.map_selected(window.peers[0]); app.processEvents()
            assert window.tabs.currentWidget() == window.peers_page
            assert window.peer_tabs.currentWidget() == window.peer_tables[False]
            assert '127.0.0.1' in window.peer_detail.text()
            checks.append('Map selection opens real peer details; no synthetic or geolocated nodes')
            # Verify that losing RPC clears previously live data immediately.
            window.snapshot_ready(window.generation, None, 'Connection refused (test)')
            assert not window.map.peers and window.metrics['height'].text() == '—'
            assert window.detail['hash'].text() == '—'
            window.poll()
            wait(lambda: window.metrics['height'].text() == '25', 'RPC recovery')
            checks.append('RPC loss clears stale peer, chain, and metric displays; polling recovers')
            window.stop_node()
            wait(lambda: window.process.state() == QProcess.NotRunning, 'GUI clean stop')
            assert window.form_widget.isEnabled() and not window.map.peers
            assert window.metrics['height'].text() == '—'
            checks.append('GUI stops only its child node and clears stale live metrics')
            # Persist an actual changed option through the form and reload it.
            window.inputs['max_peers'].setValue(24); window.save_options()
            assert load_settings(state/'settings.json').max_peers == 24
            window.start_node()
            wait(lambda: window.metrics['height'].text() == '25', 'GUI persisted restart')
            checks.append('Settings round-trip and restart retain the validated chain')
            old_pid = window.process.processId()
            assert window.restart_button.isEnabled()
            window.restart_button.click()
            wait(lambda: window.process.processId() not in (old_pid, 0) and
                 window.metrics['height'].text() == '25', 'Restart node button')
            checks.append('Restart node gracefully replaces the owned process and recovers TLS RPC')
            with patch('app.QMessageBox.question', return_value=QMessageBox.Yes) as confirm:
                window.close()
                wait(lambda: window.process.state() == QProcess.NotRunning and not window.isVisible(), 'close stops owned node')
                assert confirm.call_count == 1
            checks.append('Closing the GUI waits for graceful shutdown of its owned node')
            window.tabs.setCurrentIndex(3); app.processEvents(); window.grab().save(str(args.artifacts/'settings.png'))
            window.thread_pool.waitForDone(15000)
            # Reuse the same already-synced reference node with no new process,
            # database, or ability to stop the external node.
            external_state = base/'existing-gui'
            external_settings = replace(settings, backend='existing', existing_datadir=str(knots_dir), existing_rpc_port=krpc)
            save_settings(external_state/'settings.json', external_settings)
            external = MainWindow(external_state); external.show(); external.start_node()
            wait(lambda: external.status.text() == 'CONNECTED · KNOTS', 'attach to existing Knots')
            assert external.process.state() == QProcess.NotRunning
            assert external.metrics['height'].text() == '25'
            assert not external_settings.profile.exists() or external_settings.profile == settings.profile
            external.stop_node()
            assert knots('getblockcount') == 25
            external.start_node()
            wait(lambda: external.status.text() == 'CONNECTED · KNOTS', 'reattach')
            external.close(); app.processEvents()
            assert knots('getblockcount') == 25 and node.poll() is None
            external.thread_pool.waitForDone(15000)
            checks.append('Existing Knots attachment reuses synced data without a child process; disconnect/close leave Knots running')
            report = {'network': 'isolated regtest', 'realFundsUsed': False, 'checks': checks}
            (args.artifacts/'result.json').write_text(json.dumps(report, indent=2)+'\n')
            for check in checks: print('PASS: '+check)
        except Exception:
            print(window.logs.toPlainText()[-6000:])
            raise
        finally:
            if window.process.state() != QProcess.NotRunning:
                window.stop_node()
                window.process.waitForFinished(30000)
            window.close_pending = False
            if window.process.state() == QProcess.NotRunning: window.close()
            try: knots('stop')
            except Exception: pass
            try: node.wait(timeout=20)
            except subprocess.TimeoutExpired: node.terminate(); node.wait(timeout=15)
            node_log.close()

if __name__ == '__main__':
    main()
