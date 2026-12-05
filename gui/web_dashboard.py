"""Serve the local browser dashboard or manage a dedicated xbtd profile."""
import argparse
from collections import deque
from dataclasses import replace
import fcntl
import json
import os
import signal
import subprocess
import threading
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from core import (DEFAULT_STATE, NETWORKS, ROOT, LocalRPC, Settings, load_settings,
                  node_arguments, prepare_profile, read_credentials, save_settings,
                  validate_storage_mode)
from datum_status import DatumStatus, WEB_FIELDS
from web_simulation import SimulationDashboard

ASSETS = Path(__file__).with_name('web')
ROUTES = {
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/dashboard.css': ('dashboard.css', 'text/css; charset=utf-8'),
    '/dashboard.js': ('dashboard.js', 'text/javascript; charset=utf-8'),
    '/simulation.js': ('simulation.js', 'text/javascript; charset=utf-8'),
}

RPC_FIELDS = {
    'chain': ('chain', 'blocks', 'headers', 'initialblockdownload', 'pruned', 'size_on_disk',
              'bestblockhash', 'mediantime'),
    'mempool': ('size', 'bytes'),
    'traffic': ('totalbytesrecv', 'totalbytessent', 'spamcoinerskicked', 'reconnectsblocked', 'inboundactivity'),
}
PEER_FIELDS = ('id', 'addr', 'subver', 'inbound', 'xbtverified', 'v2_connection',
               'pingtime', 'conntime', 'startingheight', 'currentheight', 'lastrecv',
               'bytesrecv', 'bytessent', 'txrelaycount', 'syncnode')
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


class ManagedDashboard:
    """Own one dedicated profile and its node process."""

    def __init__(self, path, binary, peer_port):
        self.path = path
        self.binary = binary
        self.peer_port = peer_port
        self.data_root = path.parent / 'profiles'
        self.settings = load_settings(path) if path.is_file() else None
        if self.settings and (self.settings.backend != 'managed' or self.settings.network != 'mainnet'
                              or self.settings.data_root != str(self.data_root)):
            raise ValueError('Choose a dedicated browser-managed xbtd state directory.')
        self.snapshot = self.make_snapshot() if self.settings else None
        self.process = None
        self.stopping = False
        self.error = ''
        self.lock = threading.Lock()
        self.console = deque(maxlen=80)

    def make_snapshot(self):
        config = self.path.with_name('datum-xbtd.json')
        return DashboardSnapshot(self.settings, config if config.is_file() else None)

    def setup(self, values):
        if self.settings is not None:
            raise ValueError('This node already has a storage mode.')
        mode = values.get('mode')
        if mode not in ('pruned', 'archival'):
            raise ValueError('Choose pruned or full archival storage.')
        target = values.get('prune_mib')
        if mode == 'pruned' and (type(target) is not int or not 1536 <= target <= 10000000):
            raise ValueError('Enter a prune target between 1536 and 10000000 MiB.')
        if self.data_root.exists() and any(self.data_root.iterdir()):
            raise ValueError('The state directory already contains node data.')
        _, rpc_port = NETWORKS['mainnet']
        settings = replace(
            Settings(), network='mainnet', data_root=str(self.data_root),
            prune_mib=target if mode == 'pruned' else 0,
            p2p_port=values.get('p2p_port', self.peer_port), rpc_port=rpc_port,
            public_listen=values.get('public_listen', False), descriptor_wallets=True,
            external_address=values.get('external_address', ''),
        ).validate()
        if settings.external_address and not settings.public_listen:
            raise ValueError('Enable inbound peers to advertise a public address.')
        validate_storage_mode(settings)
        save_settings(self.path, settings)
        self.settings = settings
        self.snapshot = self.make_snapshot()
        self.start()

    def start(self):
        if self.settings is None:
            raise ValueError('Choose a storage mode first.')
        if self.process is not None and self.process.poll() is None:
            raise ValueError('The node is already running or stopping.')
        self.error = ''
        self.stopping = False
        if not self.binary.is_file():
            self.error = 'The xbtd binary is missing.'
            return
        try:
            prepare_profile(self.settings)
            self.process = subprocess.Popen(
                [str(self.binary), *node_arguments(self.settings)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            )
            self.console = deque(maxlen=80)
            threading.Thread(target=self.capture_log, args=(self.process.stdout, self.console),
                             daemon=True).start()
        except (OSError, ValueError) as error:
            self.process = None
            self.error = str(error)
        self.snapshot = self.make_snapshot()

    def stop(self):
        if self.process is not None and self.process.poll() is None and not self.stopping:
            self.stopping = True
            self.process.terminate()

    def action(self, operation, values):
        with self.lock:
            if operation == 'setup':
                self.setup(values)
            elif operation == 'start':
                self.start()
            else:
                self.stop()

    def read(self):
        with self.lock:
            exit_code = self.process.poll() if self.process is not None else None
            running = self.process is not None and exit_code is None
            failure = self.error
            if exit_code not in (None, 0) and not self.stopping:
                failure = f'xbtd exited with status {exit_code}. See Node log.'
            status = 'stopping' if running and self.stopping else 'running' if running else 'stopped'
            settings = self.settings
            snapshot = self.snapshot if status == 'running' else None
        result = (snapshot.read() if snapshot else
                  {'network': 'mainnet', 'node': None, 'datum': None, 'sampled_at': int(time.time())})
        return {
            **result,
            'managed': {
                'configured': settings is not None,
                'status': status,
                'mode': ('pruned' if settings.prune_mib else 'archival') if settings else None,
                'peer_port': self.peer_port,
                'error': failure,
            },
        }

    def wallet(self, name):
        with self.lock:
            snapshot = (self.snapshot if self.process is not None and self.process.poll() is None
                        and not self.stopping else None)
        return snapshot.wallet(name) if snapshot else {'names': [], 'wallet': None}

    def capture_log(self, stream, console):
        with stream:
            while line := stream.readline(4096):
                with self.lock:
                    console.append(line.decode(errors='replace').rstrip('\r\n'))

    def log(self):
        with self.lock:
            output = '\n'.join(self.console)
            settings = self.settings
        if settings:
            try:
                _, password = read_credentials(settings.profile / 'xbtd.conf')
                output = output.replace(password, '[REDACTED]')
            except (OSError, ValueError):
                pass
        return output

    def close(self):
        with self.lock:
            self.stop()
            process = self.process
        if process is not None:
            process.wait()


class DashboardHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(45)

    def local_host(self):
        port = self.server.server_port
        return self.headers.get('Host') in (f'127.0.0.1:{port}', f'localhost:{port}')

    def json_response(self, payload, status=200):
        self.respond(status, 'application/json', json.dumps(payload).encode())

    def respond(self, status, content_type, body):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy',
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        # The browser UI and API are local. Reject requests directed at a
        # different hostname even if it resolves to this loopback listener.
        if not self.local_host():
            self.respond(403, 'text/plain; charset=utf-8', b'Local dashboard only.\n')
        elif self.path == '/api/status':
            self.json_response(self.server.snapshot.read())
        elif self.path == '/api/node/log' and isinstance(self.server.snapshot, (ManagedDashboard, SimulationDashboard)):
            self.json_response({'log': self.server.snapshot.log()})
        elif isinstance(self.server.snapshot, SimulationDashboard) and self.path.startswith('/api/sim/'):
            target = urlsplit(self.path)
            view = target.path.removeprefix('/api/sim/')
            try:
                self.json_response(self.server.snapshot.data(view, parse_qs(target.query)))
            except ValueError as error:
                self.json_response({'error': str(error)}, 400)
        elif urlsplit(self.path).path == '/api/wallet':
            name = parse_qs(urlsplit(self.path).query).get('name', [None])[0]
            try:
                payload = self.server.snapshot.wallet(name)
            except (OSError, ValueError, RuntimeError, KeyError, ArithmeticError):
                payload = {'wallet': None, 'error': 'Wallet data unavailable'}
            self.json_response(payload)
        elif self.path in ROUTES:
            name, content_type = ROUTES[self.path]
            self.respond(200, content_type, (ASSETS / name).read_bytes())
        else:
            self.respond(404, 'text/plain; charset=utf-8', b'Not found.\n')

    def do_POST(self):
        if (not self.local_host()
                or self.headers.get('Origin') != 'http://' + self.headers.get('Host', '')):
            self.json_response({'error': 'Use the local dashboard to control the node.'}, 403)
            return
        dashboard = self.server.snapshot
        operation = self.path.removeprefix('/api/node/')
        node_action = (
            isinstance(dashboard, (ManagedDashboard, SimulationDashboard))
            and self.path.startswith('/api/node/') and operation in ('setup', 'start', 'stop', 'restart')
            and (operation != 'restart' or isinstance(dashboard, SimulationDashboard))
        )
        simulation_action = isinstance(dashboard, SimulationDashboard) and self.path.startswith('/api/sim/')
        if not (node_action or simulation_action):
            self.json_response({'error': 'Unknown dashboard action.'}, 404)
            return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if self.headers.get_content_type() != 'application/json' or not 1 <= size <= 4096:
                raise ValueError('Invalid dashboard request.')
            values = json.loads(self.rfile.read(size))
            if not isinstance(values, dict):
                raise ValueError('Invalid dashboard request.')
            if simulation_action:
                self.json_response(dashboard.change(self.path.removeprefix('/api/sim/'), values))
                return
            dashboard.action(operation, values)
        except (OSError, ValueError) as error:
            self.json_response({'error': str(error)}, 400)
            return
        self.json_response({'ok': True})

    def log_message(self, format, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--settings-file', type=Path)
    parser.add_argument('--datum-config', type=Path)
    parser.add_argument('--port', type=int, default=8787)
    parser.add_argument('--managed', action='store_true', help='Create a dedicated browser-managed node')
    parser.add_argument('--simulate', type=Path, metavar='REFERENCE_SETTINGS',
                        help='Simulate an archival install using a managed node as read-only reference')
    parser.add_argument('--geoip-db', type=Path, help='Local GeoIP database for the simulator peer map')
    parser.add_argument('--node-binary', type=Path, default=ROOT / 'bin/xbtd')
    parser.add_argument('--peer-port', type=int, default=NETWORKS['mainnet'][0],
                        help='Default peer port offered during browser setup')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('--port must be between 1 and 65535')
    if args.simulate:
        if args.managed or not args.simulate.is_file():
            parser.error('--simulate requires an existing reference settings file and its own port')
        reference = load_settings(args.simulate)
        if reference.backend != 'managed' or reference.network != 'mainnet':
            parser.error('Choose a managed mainnet reference node.')
        serve(SimulationDashboard(DashboardSnapshot(reference, None), args.geoip_db), args.port)
        return
    if args.managed:
        if not 1024 <= args.peer_port <= 65535 or args.peer_port == NETWORKS['mainnet'][1]:
            parser.error('--peer-port must be a valid port distinct from mainnet RPC')
        os.umask(0o077)
        path = (args.settings_file or DEFAULT_STATE / 'web-managed/settings.json').resolve()
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with path.with_name('web-managed.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                parser.error('This browser-managed profile is already open.')
            dashboard = ManagedDashboard(path, args.node_binary.resolve(), args.peer_port)
            serve(dashboard, args.port)
        return
    path = args.settings_file or DEFAULT_STATE / 'settings.json'
    settings = load_settings(path)
    if settings.backend != 'managed':
        parser.error('Choose a managed xbtd profile.')
    datum_config = args.datum_config
    if datum_config is None:
        adjacent = path.with_name('datum-xbtd.json')
        if adjacent.is_file():
            datum_config = adjacent
    serve(DashboardSnapshot(settings, datum_config), args.port)


def serve(dashboard, port):
    def interrupt(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    with ThreadingHTTPServer(('127.0.0.1', port), DashboardHandler) as server:
        server.snapshot = dashboard
        print(f'xbtd dashboard running at http://127.0.0.1:{port}/', flush=True)
        try:
            if isinstance(dashboard, ManagedDashboard) and dashboard.settings is not None:
                dashboard.start()
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if isinstance(dashboard, ManagedDashboard):
                dashboard.close()


if __name__ == '__main__':
    main()
