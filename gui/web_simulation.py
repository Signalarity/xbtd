"""Browser prototype state backed by read-only chain data and synthetic services."""
from collections import deque
from dataclasses import asdict, replace
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import hashlib
import ipaddress
import time
from threading import Lock

from activity_data import FEE_LABELS, MEMPOOL_LIMIT, fee_bands, read_activity_log
from core import ROOT, Settings

SETTINGS = (
    'network', 'data_root', 'p2p_port', 'rpc_port', 'max_peers', 'max_outbound', 'cache_mib',
    'prune_mib', 'poll_seconds', 'listen', 'public_listen', 'external_address', 'dns_seed',
    'tx_index', 'v2_transport', 'descriptor_wallets', 'connect_only', 'proxy', 'peers',
    'log_level', 'blocks_only', 'reject_nonstandard', 'reject_replacement',
    'reject_fake_outputs', 'reject_dead_branches', 'reject_bare_envelopes',
    'reject_fake_multisig', 'reject_token_messages',
)


def display_xbt(satoshis):
    return f'{Decimal(satoshis) / Decimal(100_000_000):.8f} XBT'


def identifier(value):
    return hashlib.sha256(value.encode()).hexdigest()


class SimWallet:
    """Store only demo identifiers and amounts. No key or transaction RPCs."""

    def __init__(self):
        self.wallets = {}
        self.selected = None
        self.transactions = {}
        self.receive_count = 0

    def view(self):
        current = self.wallets.get(self.selected)
        if current is None:
            return {'names': list(self.wallets), 'wallet': None}
        amounts = {status: sum(out['sats'] for out in current['outputs'] if out['status'] == status)
                   for status in ('confirmed', 'pending', 'immature')}
        return {
            'names': list(self.wallets), 'selected': self.selected,
            'wallet': {
                **{name: display_xbt(amount) for name, amount in amounts.items()},
                'balance': display_xbt(sum(amounts.values())),
                'outputs': [dict(row) for row in current['outputs']],
                'history': [dict(row) for row in current['history']],
                'local': current['local'], 'address': current['address'],
                'descriptors': current['descriptors'],
            },
        }

    def action(self, values, height):
        action = values.get('action')
        if action in ('create', 'watch', 'restore'):
            name = values.get('name')
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40:
                raise ValueError('Enter a demo wallet name.')
            name = name.strip()
            if name in self.wallets or len(self.wallets) >= 20:
                raise ValueError('Choose a unique name. The demo supports up to 20 wallets.')
            outputs, history = [], []
            if action == 'restore' or values.get('funded') is True:
                now = int(time.time())
                for i, (amount, status, confirmations) in enumerate(
                        [(18000000, 'confirmed', 20), (5500000, 'confirmed', 5),
                         (1000000, 'pending', 0), (312500000, 'immature', 30)]):
                    txid = identifier(f'{name}:{i}')
                    outputs.append({'outpoint': txid + ':0', 'sats': amount, 'status': status,
                                    'confirmations': confirmations, 'maturity': height + 70 if i == 3 else None})
                    history.append({'txid': txid, 'time': now - i*600, 'category': 'Mining reward' if i == 3 else 'Received',
                                    'amount': display_xbt(amount), 'confirmations': confirmations, 'immature': i == 3})
            self.wallets[name] = {'local': action != 'watch', 'outputs': outputs,
                                  'history': history, 'address': '', 'descriptors': 1 if action == 'watch' else 2}
            self.selected = name
            return self.view()
        if action == 'select':
            name = values.get('name')
            if not isinstance(name, str) or name not in self.wallets:
                raise ValueError('Choose a demo wallet.')
            self.selected = name
            return self.view()
        current = self.wallets.get(self.selected)
        if current is None:
            raise ValueError('Create or open a demo wallet first.')
        if action == 'attach':
            current['local'] = True
        elif action == 'import':
            current['descriptors'] = min(64, current['descriptors'] + 1)
        elif action == 'receive':
            self.receive_count += 1
            current['address'] = f'demo-xbt-receive-{self.receive_count:04d}'
        elif action == 'prepare':
            recipient = values.get('recipient')
            if not isinstance(recipient, str) or not recipient.startswith('demo-xbt-') or len(recipient) > 100:
                raise ValueError('Use a demo-xbt recipient.')
            try:
                amount = Decimal(str(values['amount'])) * 100_000_000
                if not amount.is_finite() or not 0 < amount <= 21_000_000*100_000_000 or amount != int(amount):
                    raise ValueError
                rate = int(values['fee_rate'])
                if not 1 <= rate <= 1000:
                    raise ValueError
            except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError):
                raise ValueError('Enter an amount in XBT and a fee rate from 1 to 1000 sat/vB.') from None
            selected = values.get('outputs', [])
            if not isinstance(selected, list) or any(not isinstance(value, str) for value in selected):
                raise ValueError('Invalid output selection.')
            spendable = [out for out in current['outputs'] if out['status'] == 'confirmed']
            inputs = [out for out in spendable if out['outpoint'] in selected] if selected else spendable
            total = sum(out['sats'] for out in inputs)
            fee = (10 + 68*len(inputs) + 62) * rate
            if total < amount + fee:
                raise ValueError('Insufficient confirmed demo funds for the amount and fee.')
            transaction = {
                'id': identifier(f'{self.selected}:{time.monotonic_ns()}'),
                'recipient': recipient, 'amount': int(amount), 'fee': fee, 'change': total-int(amount)-fee,
                'inputs': [out['outpoint'] for out in inputs], 'wallet': self.selected, 'state': 'prepared',
            }
            if len(self.transactions) >= 80:
                self.transactions.pop(next(iter(self.transactions)))
            self.transactions[transaction['id']] = transaction
            return {**self.view(), 'transaction': dict(transaction)}
        elif action in ('sign', 'import-signed', 'relay'):
            txid = values.get('id')
            transaction = self.transactions.get(txid) if isinstance(txid, str) else None
            if not transaction or transaction['wallet'] != self.selected:
                raise ValueError('Choose a prepared demo transaction.')
            if action != 'relay':
                if transaction['state'] != 'prepared' or (action == 'sign' and not current['local']):
                    raise ValueError('Use the available demo signing method for this wallet.')
                transaction['state'] = 'signed'
            else:
                if transaction['state'] != 'signed':
                    raise ValueError('Review a signed demo transaction before relay.')
                inputs = set(transaction['inputs'])
                if not inputs.issubset(out['outpoint'] for out in current['outputs']):
                    raise ValueError('Those demo outputs were already spent.')
                current['outputs'] = [out for out in current['outputs'] if out['outpoint'] not in inputs]
                if transaction['change']:
                    current['outputs'].append({'outpoint': txid+':1', 'sats': transaction['change'],
                                               'status': 'pending', 'confirmations': 0, 'maturity': None})
                current['history'].insert(0, {'txid': txid, 'time': int(time.time()), 'category': 'Sent',
                                              'amount': display_xbt(-transaction['amount']-transaction['fee']),
                                              'confirmations': 0, 'immature': False})
                transaction['state'] = 'relayed'
            return {**self.view(), 'transaction': dict(transaction)}
        else:
            raise ValueError('Unknown wallet action.')
        return self.view()


class SimulationDashboard:
    def __init__(self, reference, geoip=None):
        self.reference = reference
        self.geoip = None
        if geoip and geoip.is_file():
            try:
                import maxminddb
                self.geoip = maxminddb.open_database(str(geoip))
            except (ImportError, OSError, ValueError):
                pass
        self.lock = Lock()
        self.settings = replace(Settings(), network='mainnet', p2p_port=8333,
                                rpc_port=28336, descriptor_wallets=True, data_root='/demo/xbtd/profiles')
        self.configured = True
        self.running = True
        self.gateway = True
        self.sim_wallet = SimWallet()
        self.tip = 0
        self.sync_peer = None
        self.logs = deque(maxlen=80)
        self.events = deque(maxlen=30)
        self.samples = deque(maxlen=90)
        self.fee_sample = (0, {})
        self.datum_settings = {'pool_host': 'pool.example', 'pool_port': 28915, 'pool_pubkey': '',
                               'mining_tag': 'xbtd demo', 'payout': 'demo-xbt-mining',
                               'stratum_address': '0.0.0.0', 'stratum_port': 23334,
                               'dashboard_address': '127.0.0.1', 'dashboard_port': 7152, 'pooled_only': True}
        self.note('Node', 'Archival simulation started from the live archive tip.')

    def note(self, kind, message):
        stamp = int(time.time())
        self.logs.append((stamp, message))
        self.events.appendleft({'time': stamp, 'kind': kind, 'message': message})

    def read(self):
        reference = self.reference.read()
        with self.lock:
            node = reference.get('node')
            if node:
                height = node['chain']['blocks']
                if self.tip and height != self.tip:
                    self.note('Block', f'Archive advanced to block {height:,}.')
                self.tip = height
                if not self.samples or self.samples[-1]['time'] != reference['sampled_at']:
                    self.samples.append({'time': reference['sampled_at'], 'height': height,
                                         'peers': len(node['peers']), 'mempool': node['mempool']['size']})
                node = {**node, 'chain': {**node['chain'], 'pruned': bool(self.settings.prune_mib)}}
            return {**reference, 'node': node if self.running else None,
                    'reference_tip': {'height': self.tip, 'hash': node['chain'].get('bestblockhash') if node else None},
                    'simulation': True, 'datum': {
                        'Status': 'Connected and Ready', 'Pool Host': self.datum_settings['pool_host'] or 'Solo',
                        'Estimated Hashrate': '2.44 Th/sec', 'Total Connections': '4',
                        'Pool Shares Accepted': '8 (demo)', 'Job ID': f'demo-{self.tip + 1}',
                        'Block Height': str(self.tip + 1), 'Secondary/Miner Tag': self.datum_settings['mining_tag'],
                    } if self.gateway and self.running else None,
                    'managed': {'configured': self.configured, 'status': 'running' if self.running else 'stopped',
                                'mode': 'pruned' if self.settings.prune_mib else 'archival',
                                'peer_port': self.settings.p2p_port, 'error': ''}}

    def action(self, operation, values):
        with self.lock:
            if operation == 'setup':
                mode = values.get('mode')
                target = values.get('prune_mib')
                if mode not in ('pruned', 'archival') or (mode == 'pruned' and
                        (type(target) is not int or not 1536 <= target <= 10000000)):
                    raise ValueError('Choose a valid storage mode and prune target.')
                self.settings = replace(self.settings, prune_mib=target if mode == 'pruned' else 0,
                                        p2p_port=values.get('p2p_port', 8333),
                                        public_listen=values.get('public_listen', False),
                                        external_address=values.get('external_address', '')).validate()
                self.configured = True
            self.running = operation != 'stop'
            labels = {'stop': 'stopped', 'restart': 'restarted', 'start': 'started', 'setup': 'started'}
            self.note('Node', f'Simulated node {labels[operation]}.')

    def wallet(self, _name):
        with self.lock:
            return self.sim_wallet.view()

    def log(self):
        with self.lock:
            return '\n'.join(f'{time.strftime("%H:%M:%S", time.localtime(stamp))}  {message}'
                             for stamp, message in self.logs)

    @lru_cache(maxsize=1024)
    def location(self, endpoint):
        if self.geoip is None:
            return None
        try:
            address = ipaddress.ip_address(endpoint.rpartition(':')[0].strip('[]'))
            if not address.is_global:
                return None
            entry = self.geoip.get(str(address)) or {}
            coordinates = entry.get('location', {})
            return {'lat': coordinates['latitude'], 'lon': coordinates['longitude'],
                    'name': ', '.join(entry.get(field, {}).get('names', {}).get('en', '')
                                      for field in ('city', 'country')).strip(', ')}
        except (OSError, KeyError, ValueError):
            return None

    def recent_blocks(self, chain):
        rpc = self.reference.rpc()
        blocks = []
        block_hash = chain.get('bestblockhash')
        height = chain.get('blocks', 0)
        for index in range(6):
            if not block_hash or height < index:
                break
            try:
                header = rpc.call('getblockheader', block_hash)
                blocks.append({'height': height-index, 'hash': block_hash, 'time': header['time']})
            except (OSError, ValueError, RuntimeError, KeyError):
                break
            block_hash = header.get('previousblockhash')
        return blocks

    def activity(self):
        node = self.reference.read().get('node') or {}
        now = time.monotonic()
        with self.lock:
            sampled_at, fees = self.fee_sample
        if now - sampled_at > 20:
            fees = {}
            if node.get('mempool', {}).get('size', MEMPOOL_LIMIT+1) <= MEMPOOL_LIMIT:
                try:
                    fees = dict(zip(FEE_LABELS, fee_bands(self.reference.rpc().call('getrawmempool', True))))
                except (OSError, ValueError, RuntimeError):
                    pass
            with self.lock:
                self.fee_sample = (now, fees)
        chain = node.get('chain', {})
        try:
            blocks = self.recent_blocks(chain)
        except (OSError, ValueError):
            blocks = []
        settings = self.reference.settings
        disk, relay = read_activity_log(settings.profile/'logs'/settings.network/'xbtd.log')
        with self.lock:
            return {'samples': list(self.samples), 'tip': self.tip, 'disk': disk, 'relay': relay, 'fees': fees,
                    'discovery': node.get('traffic', {}).get('inboundactivity', {}), 'blocks': blocks}

    def data(self, name, query):
        if name == 'qr':
            value = query.get('value', [''])[0]
            if not value.startswith(('demo-xbt-', 'demo-psbt-')) or len(value) > 150:
                raise ValueError('Only demo data can be encoded here.')
            import qrcode
            qr = qrcode.QRCode(border=4)
            qr.add_data(value)
            return {'matrix': qr.get_matrix()}
        if name == 'map':
            node = self.reference.read().get('node') or {}
            return {'peers': [{**peer, 'location': self.location(peer['addr'])} for peer in node.get('peers', [])],
                    'geoip': self.geoip is not None,
                    'stencil': (ROOT/'assets/peer-globe.txt').read_text().splitlines()[1:]}
        if name == 'activity':
            return self.activity()
        with self.lock:
            if name == 'settings':
                values = asdict(self.settings)
                return {'values': {field: values[field] for field in SETTINGS},
                        'sync_peer': self.sync_peer}
            if name == 'datum':
                return {'running': self.gateway, 'values': dict(self.datum_settings),
                        'miners': [{'name': f'Demo ASIC {i+1}', 'hashrate': rate,
                                    'host': f'198.51.100.{i+10}', 'age': 8 + i*3}
                                   for i, rate in enumerate((0.94, 0.72, 0.51, 0.27))] if self.gateway else [],
                        'outputs': [{'address': self.datum_settings['payout'], 'amount': '3.12500000 XBT'}]
                                   if self.gateway else []}
            if name == 'recorder':
                return {'events': list(self.events), 'job': f'demo-{self.tip + 1}',
                        'payout': self.datum_settings['payout']}
        raise ValueError('Unknown simulation view.')

    def change(self, name, values):
        with self.lock:
            operation = values.get('action')
            if name == 'wallet':
                return self.sim_wallet.action(values, self.tip)
            if name == 'settings' and operation == 'sync':
                peer = values.get('peer')
                if type(peer) is not int or peer < 0:
                    raise ValueError('Select a peer.')
                self.sync_peer = peer
                self.note('Peer', f'Peer {peer} selected for simulated sync.')
            elif name == 'settings' and operation == 'save':
                fields = values.get('values')
                if not isinstance(fields, dict) or not set(fields).issubset(SETTINGS):
                    raise ValueError('Invalid node settings.')
                self.settings = replace(self.settings, **fields).validate()
                self.note('Settings', 'Demo settings saved.')
            elif name == 'settings' and operation == 'setup':
                self.configured = False
                self.running = False
                self.note('Settings', 'First-run simulation reopened.')
            elif name == 'datum' and operation in ('start', 'stop'):
                self.gateway = operation == 'start'
                self.note('DATUM', f'Demo service {operation} requested.')
            elif name == 'datum' and operation in ('save', 'import'):
                config = values.get('values')
                if not isinstance(config, dict) or not set(config).issubset(self.datum_settings):
                    raise ValueError('Invalid demo gateway settings.')
                for key, value in config.items():
                    original = self.datum_settings[key]
                    if (type(value) is not type(original) or isinstance(value, str) and len(value) > 120
                            or type(value) is int and not 1 <= value <= 65535):
                        raise ValueError(f'Invalid demo value for {key}.')
                self.datum_settings.update(config)
                self.note('DATUM', 'Demo gateway configuration saved.')
            elif name == 'logs' and operation == 'clear':
                self.logs.clear()
            else:
                raise ValueError('Unknown simulation action.')
        return {'ok': True}
