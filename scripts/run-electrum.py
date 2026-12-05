#!/usr/bin/env python3
"""Run the archival Electrum indexer behind a local xbtd RPC adapter."""

import base64
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT.parent / 'build'
ARCHIVE = BUILD / 'xbtd-archive/node-settings.json'
BINARY = BUILD / 'xbtd-electrs/release/electrs'
ENDPOINT = ('127.0.0.1', 50001)

sys.path.insert(0, str(ROOT / 'gui'))
from core import LocalRPC, load_settings, read_credentials

NODE_METHODS = {
    'estimatesmartfee', 'getblock', 'getblockchaininfo', 'getblockhash',
    'getblockheader', 'getmempoolentry', 'getmempoolinfo', 'getnetworkinfo',
    'getrawmempool', 'getrawtransaction', 'sendrawtransaction',
}


def authorization(user, password):
    return 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()


class ArchiveRPC:
    def __init__(self, settings):
        self.port = settings.rpc_port
        self.auth = authorization(*read_credentials(settings.profile / 'xbtd.conf'))
        self.context = ssl.create_default_context(cafile=str(settings.profile / 'rpc.cert'))

    def forward(self, body):
        conn = http.client.HTTPSConnection('127.0.0.1', self.port, timeout=40,
                                           context=self.context)
        try:
            conn.request('POST', '/', body, {'Authorization': self.auth,
                                              'Content-Type': 'application/json'})
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def transaction_in_block(self, request):
        txid, verbose, block_hash = request['params']
        block_request = dict(request, method='getblock', params=[block_hash, 2])
        status, body = self.forward(json.dumps(block_request).encode())
        if status != 200:
            return status, body
        reply = json.loads(body)
        if reply.get('error'):
            return status, body
        for tx in reply['result'].get('rawtx', []):
            if tx['txid'] == txid:
                reply['result'] = tx if verbose else tx['hex']
                break
        else:
            reply.pop('result', None)
            reply['error'] = {'code': -5, 'message': 'Transaction is absent from the requested block'}
        return status, json.dumps(reply).encode()


class RPCHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def setup(self):
        super().setup()
        self.connection.settimeout(50)

    def log_message(self, *_):
        pass

    def do_POST(self):
        if self.path != '/':
            self.send_error(404)
            return
        if not hmac.compare_digest(self.headers.get('Authorization', '').encode(),
                                   self.server.auth.encode()):
            self.send_error(401)
            return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 8 * 1024 * 1024:
                raise ValueError
            body = self.rfile.read(size)
            request = json.loads(body)
            calls = request if isinstance(request, list) else [request]
            if not calls or any(not isinstance(call, dict) or
                                call.get('method') not in NODE_METHODS for call in calls):
                raise ValueError
        except (TypeError, ValueError, OSError):
            self.send_error(400)
            return

        try:
            if isinstance(request, dict) and request['method'] == 'getrawtransaction':
                params = request.get('params', [])
                if len(params) == 3 and params[2] is not None:
                    status, body = self.server.archive.transaction_in_block(request)
                else:
                    # xbtd expects numeric verbosity and has no optional block argument.
                    request['params'] = params[:1] + [int(params[1])] if len(params) > 1 else params
                    status, body = self.server.archive.forward(json.dumps(request).encode())
            else:
                status, body = self.server.archive.forward(body)
        except (OSError, http.client.HTTPException, TypeError, ValueError, KeyError):
            self.send_error(502, 'Archive RPC unavailable')
            return
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


def service_status():
    unit = 'xbtd-electrum.service'
    status = subprocess.run(
        ['systemctl', '--user', 'show', '-p', 'ActiveState', '--value', unit],
        capture_output=True, text=True, timeout=3, check=False)
    service = status.stdout.strip()
    can_stop = service in {'active', 'activating', 'reloading'}
    archive_active = subprocess.run(
        ['systemctl', '--user', 'is-active', '--quiet', 'xbtd-archive.service'],
        timeout=3, check=False).returncode == 0
    can_start = BINARY.is_file() and archive_active and service in {'inactive', 'failed'}
    journal = subprocess.run(
        ['journalctl', '--user-unit', unit, '-n', '16', '--no-pager', '-o', 'cat'],
        capture_output=True, text=True, timeout=3, check=False)
    logs = journal.stdout.rstrip()
    height = '—'
    if not BINARY.is_file():
        message = 'Build electrs with scripts/build-electrum.sh.'
    elif service == 'deactivating':
        message = 'Stopping the Electrum server…'
    elif not can_stop:
        message = 'Stopped' if archive_active else 'Start the archival node first.'
    else:
        message = 'Starting Electrum…'
        try:
            settings = load_settings(ARCHIVE)
            rpc = LocalRPC(settings, *read_credentials(settings.profile / 'xbtd.conf'))
            chain = rpc.call('getblockchaininfo')
            archive_height = chain['blocks']
            indexed_heights = re.findall(r'chain updated: tip=[0-9a-f]+, height=(\d+)', logs)
            latest = f'{int(indexed_heights[-1]):,}' if indexed_heights else '—'
            height = f'{latest} / {archive_height:,}'
            if indexed_heights and int(indexed_heights[-1]) < archive_height:
                message = 'Indexing archival blocks'
            else:
                with socket.create_connection(ENDPOINT, timeout=1) as conn:
                    conn.sendall(b'{"id":1,"method":"blockchain.headers.subscribe","params":[]}\n')
                    with conn.makefile('rb') as stream:
                        indexed = json.loads(stream.readline(8192))['result']
                height = f"{indexed['height']:,} / {archive_height:,}"
                if not chain['initialblockdownload'] and indexed['height'] == archive_height and indexed['hex'] == rpc.call(
                        'getblockheader', chain['bestblockhash'], False):
                    message = 'Ready for local wallets'
                else:
                    message = 'Indexing archival blocks'
        except (OSError, RuntimeError, ValueError, TypeError, KeyError):
            if 'blocks to download' in logs:
                message = 'Waiting for the archival node to sync'
            elif 'index' in logs.lower():
                message = 'Indexing archival blocks'
    print(json.dumps(dict(message=message, height=height, log=logs,
                          can_start=can_start, can_stop=can_stop)))


def main():
    os.umask(0o077)
    settings = load_settings(ARCHIVE)
    if settings.backend != 'managed' or settings.network != 'mainnet' or settings.prune_mib:
        raise SystemExit('Electrum requires the managed, unpruned XBT mainnet archive.')
    if not (settings.profile / '.xbtd-desktop').is_file():
        raise SystemExit('The archive profile is unavailable. Check that its storage is mounted.')
    if not BINARY.is_file():
        raise SystemExit('Build the archival Electrum server with scripts/build-electrum.sh.')
    index = settings.profile / 'electrum'
    index.mkdir(mode=0o700, exist_ok=True)
    with ThreadingHTTPServer(('127.0.0.1', 0), RPCHandler) as server:
        server.archive = ArchiveRPC(settings)
        password = secrets.token_hex(32)
        server.auth = authorization('xbtd-electrs', password)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with tempfile.TemporaryDirectory(prefix='xbtd-electrum-') as temp:
                cookie = Path(temp) / 'cookie'
                cookie.write_text(f'xbtd-electrs:{password}')
                args = [
                    str(BINARY), '--skip-default-conf-files', '--network', 'bitcoin',
                    '--db-dir', str(index), '--cookie-file', str(cookie),
                    '--daemon-rpc-addr', f'127.0.0.1:{server.server_port}',
                    '--daemon-p2p-addr', f'127.0.0.1:{settings.p2p_port}',
                    '--electrum-rpc-addr', f'{ENDPOINT[0]}:{ENDPOINT[1]}',
                    '--monitoring-addr', '127.0.0.1:0', '--jsonrpc-timeout-secs', '45',
                    '--log-filters', 'info',
                ]
                process = subprocess.Popen(args)
                def stop(_signal, _frame):
                    if process.poll() is None:
                        process.terminate()
                signal.signal(signal.SIGTERM, stop)
                signal.signal(signal.SIGINT, stop)
                try:
                    return process.wait()
                finally:
                    if process.poll() is None:
                        process.terminate()
                        process.wait()
        finally:
            server.shutdown()
            worker.join()


if __name__ == '__main__':
    if sys.argv[1:] == ['--status']:
        service_status()
    else:
        sys.exit(main())
