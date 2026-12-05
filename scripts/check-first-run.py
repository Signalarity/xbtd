#!/usr/bin/env python3
"""Smoke-test clean installed pruned and archival profiles with disposable storage."""
from dataclasses import replace
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from PyQt5.QtWidgets import QApplication, QDialog


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def main():
    root = Path(sys.argv[1]).resolve()
    sys.path.insert(0, str(root / 'gui'))
    from core import LocalRPC, load_settings, node_arguments, prepare_profile
    from first_run import FirstRunSetup

    app = QApplication([])
    credentials = set()
    with TemporaryDirectory(prefix='xbtd-first-run-') as directory:
        for mode, expected_pruning in (('pruned', 2048), ('full', 0)):
            path = Path(directory) / mode / 'settings.json'
            wizard = FirstRunSetup(path)
            wizard.storage.setCurrentIndex(wizard.storage.findData(mode))
            assert wizard.prune_target.isEnabled() == bool(expected_pruning)
            wizard.accept()
            assert wizard.result() == QDialog.Accepted
            settings = load_settings(path)
            assert settings.network == 'mainnet' and settings.prune_mib == expected_pruning
            assert settings.descriptor_wallets and not settings.external_address and not settings.peers
            assert not settings.connect_only and not settings.public_listen
            assert not (path.parent / 'datum-xbtd.json').exists()
            assert settings.profile.is_relative_to(Path(directory))
            rpc_port, p2p_port = free_port(), free_port()
            while p2p_port == rpc_port:
                p2p_port = free_port()
            settings = replace(settings, rpc_port=rpc_port, p2p_port=p2p_port,
                               listen=False, dns_seed=False)
            _, user, password = prepare_profile(settings)
            credentials.add((user, password))
            rpc = LocalRPC(settings, user, password)
            with (path.parent / 'node-smoke.log').open('w+') as log:
                child = subprocess.Popen([root / 'bin/xbtd', *node_arguments(settings)],
                                         stdout=log, stderr=subprocess.STDOUT)
                try:
                    for _ in range(60):
                        if child.poll() is not None:
                            log.seek(0)
                            detail = log.read().replace(password, '[REDACTED]')
                            raise RuntimeError('Fresh node exited\n' + detail)
                        try:
                            chain = rpc.call('getblockchaininfo')
                            break
                        except (OSError, RuntimeError):
                            time.sleep(0.5)
                    else:
                        raise RuntimeError('Fresh node RPC timed out.')
                    assert chain['chain'] == 'mainnet' and chain['pruned'] is bool(expected_pruning)
                    assert rpc.call('listwalletdir')['wallets'] == []
                    assert rpc.call('listwallets') == []
                    assert not (settings.profile / 'desktop-keys').exists()
                finally:
                    child.terminate()
                    child.wait(timeout=30)
            print(f'Fresh {mode} profile started with no wallets.')
    assert len(credentials) == 2
    del app


if __name__ == '__main__':
    main()
