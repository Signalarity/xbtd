"""Serve a read-only browser dashboard for a local xbtd profile."""
import argparse
import json
import threading
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from core import DEFAULT_STATE, LocalRPC, load_settings, read_credentials
from datum_status import DatumStatus, WEB_FIELDS

ASSETS = Path(__file__).with_name('web')
ROUTES = {
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/dashboard.css': ('dashboard.css', 'text/css; charset=utf-8'),
    '/dashboard.js': ('dashboard.js', 'text/javascript; charset=utf-8'),
}

RPC_FIELDS = {
    'chain': ('chain', 'blocks', 'headers', 'initialblockdownload', 'pruned', 'size_on_disk'),
    'mempool': ('size', 'bytes'),
    'traffic': ('totalbytesrecv', 'totalbytessent', 'spamcoinerskicked'),
}
PEER_FIELDS = ('id', 'addr', 'subver', 'inbound', 'xbtverified', 'v2_connection',
               'pingtime', 'conntime', 'startingheight', 'lastrecv')
BALANCE_FIELDS = ('confirmed', 'pending', 'immature')


def select_fields(record, fields):
    return {field: record[field] for field in fields if field in record}


def xbt(amount):
    value = format(amount, 'f')
    if '.' in value:
        value = value.rstrip('0').rstrip('.')
    return f'{value if amount else "0"} XBT'


def wallet_summary(summary):
    amounts = {field: Decimal(str(summary[field])) for field in BALANCE_FIELDS}
    groups = {}
    for entry in reversed(summary['transactions']):
        groups.setdefault(entry['txid'], []).append(entry)
    recent = sorted(groups.values(), key=lambda group: (
        group[0]['confirmations'] == 0, group[0].get('time', 0)), reverse=True)
    history = []
    for group in recent[:30]:
        first = group[0]
        categories = {entry['category'] for entry in group}
        if 'send' in categories:
            category = 'Sent'
        elif categories & {'generate', 'immature'}:
            category = 'Mining reward'
        else:
            category = 'Received'
        history.append({
            'txid': first['txid'], 'time': first.get('time'),
            'confirmations': first['confirmations'], 'immature': 'immature' in categories,
            'category': category, 'amount': xbt(sum(Decimal(str(row['amount'])) for row in group)),
        })
    return {
        'balance': xbt(sum(amounts.values())),
        **{key: xbt(value) for key, value in amounts.items()},
        'height': summary['height'], 'descriptors': summary['descriptors'],
        'history': history,
    }


class DashboardSnapshot:
    def __init__(self, settings, datum_config):
        self.settings = settings
        self.datum = DatumStatus(datum_config, settings.rpc_port) if datum_config else None
        self.lock = threading.Lock()
        self.cached = None
        self.expires = 0

    def read(self):
        with self.lock:
            if time.monotonic() >= self.expires:
                self.cached = self.collect()
                self.expires = time.monotonic() + 4
            return self.cached

    def collect(self):
        result = {'network': self.settings.network, 'node': None, 'datum': None}
        try:
            rpc = self.rpc()
            snapshot = rpc.snapshot()
            result['node'] = {
                key: select_fields(snapshot[key], fields)
                for key, fields in RPC_FIELDS.items()
            }
            result['node']['peers'] = [
                select_fields(peer, PEER_FIELDS) for peer in snapshot['peers']
            ]
        except (OSError, ValueError, RuntimeError, KeyError):
            result['node_status'] = 'unavailable'
        if self.datum is not None:
            try:
                result['datum'] = self.datum.snapshot(WEB_FIELDS)
            except (OSError, ValueError, KeyError):
                result['datum_status'] = 'unavailable'
        else:
            result['datum_status'] = 'unconfigured'
        result['sampled_at'] = int(time.time())
        return result

    def rpc(self):
        credentials = read_credentials(self.settings.profile / 'xbtd.conf')
        return LocalRPC(self.settings, *credentials)

    def wallet(self, name):
        rpc = self.rpc()
        names = sorted(rpc.call('listwallets'))
        selected = name if name in names else ('xbtd-desktop' if 'xbtd-desktop' in names else next(iter(names), None))
        if selected is None:
            return {'names': names, 'wallet': None}
        summary = rpc.wallet_call(selected, 'xbtd_walletsummary', timeout=15)
        return {'names': names, 'selected': selected, 'wallet': wallet_summary(summary)}


class DashboardHandler(BaseHTTPRequestHandler):
    def respond(self, status, content_type, body):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy',
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        # The browser UI and API are local. Reject requests directed at a
        # different hostname even if it resolves to this loopback listener.
        port = self.server.server_port
        if self.headers.get('Host') not in (f'127.0.0.1:{port}', f'localhost:{port}'):
            self.respond(403, 'text/plain; charset=utf-8', b'Local dashboard only.\n')
        elif self.path == '/api/status':
            body = json.dumps(self.server.snapshot.read()).encode()
            self.respond(200, 'application/json', body)
        elif urlsplit(self.path).path == '/api/wallet':
            name = parse_qs(urlsplit(self.path).query).get('name', [None])[0]
            try:
                payload = self.server.snapshot.wallet(name)
            except (OSError, ValueError, RuntimeError, KeyError, ArithmeticError):
                payload = {'wallet': None, 'error': 'Wallet data unavailable'}
            self.respond(200, 'application/json', json.dumps(payload).encode())
        elif self.path in ROUTES:
            name, content_type = ROUTES[self.path]
            self.respond(200, content_type, (ASSETS / name).read_bytes())
        else:
            self.respond(404, 'text/plain; charset=utf-8', b'Not found.\n')

    def log_message(self, format, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--settings-file', type=Path, default=DEFAULT_STATE / 'settings.json')
    parser.add_argument('--datum-config', type=Path)
    parser.add_argument('--port', type=int, default=8787)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('--port must be between 1 and 65535')
    settings = load_settings(args.settings_file)
    if settings.backend != 'managed':
        parser.error('Choose a managed xbtd profile.')
    datum_config = args.datum_config
    if datum_config is None:
        adjacent = args.settings_file.with_name('datum-xbtd.json')
        if adjacent.is_file():
            datum_config = adjacent
    with ThreadingHTTPServer(('127.0.0.1', args.port), DashboardHandler) as server:
        server.snapshot = DashboardSnapshot(settings, datum_config)
        print(f'xbtd dashboard running at http://127.0.0.1:{args.port}/', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
