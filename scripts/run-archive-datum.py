#!/usr/bin/env python3
"""Run DATUM using the archival node's pinned loopback RPC certificate."""
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT.parent / 'build/xbtd-archive'
sys.path.insert(0, str(ROOT / 'gui'))
from core import LocalRPC, load_settings, read_credentials
from datum_status import DatumStatus


def main():
    settings = load_settings(STATE / 'node-settings.json')
    if settings.backend != 'managed' or settings.network != 'mainnet' or settings.prune_mib:
        raise SystemExit('Expected a managed archival XBT mainnet profile.')
    user, password = read_credentials(settings.profile / 'xbtd.conf')
    path = STATE / 'datum-xbtd.json'
    config, _ = DatumStatus(path, settings.rpc_port).config_and_port()
    if (config['bitcoind'].get('rpcuser'), config['bitcoind'].get('rpcpassword')) != (user, password):
        raise SystemExit('DATUM credentials differ from the archival node.')
    rpc = LocalRPC(settings, user, password)
    deadline = time.monotonic() + 180
    while True:
        try:
            chain = rpc.call('getblockchaininfo')
            if chain['chain'] == 'mainnet' and not chain['pruned'] and not chain['initialblockdownload']:
                break
        except (OSError, RuntimeError):
            pass
        if time.monotonic() >= deadline:
            raise SystemExit('Waiting for archival node RPC and chain sync.')
        time.sleep(3)
    gateways = (ROOT / 'bin/datum_gateway',
                ROOT.parent / 'build/datum-xbtd-miners/build/datum_gateway',
                ROOT.parent / 'build/datum-xbtd-tls/build/datum_gateway')
    binary = next((path for path in gateways if path.is_file()), None)
    if binary is None:
        raise SystemExit('DATUM gateway binary is missing.')
    os.environ['DATUM_RPC_CA_FILE'] = str(settings.profile / 'rpc.cert')
    os.execv(binary, [str(binary), '-c', str(path)])


if __name__ == '__main__':
    main()
