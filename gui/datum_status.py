"""Read the DATUM gateway dashboard over loopback."""
from html.parser import HTMLParser
from http.client import HTTPConnection, HTTPException
from ipaddress import IPv4Address
import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

FIELDS = ('Status', 'Pool Host', 'Estimated Hashrate', 'Total Connections',
          'Total Work Subscriptions', 'Local Shares Accepted', 'Local Shares Rejected',
          'Pool Shares Accepted', 'Pool Shares Rejected', 'Block Height', 'Process uptime',
          'Job ID', 'Secondary/Miner Tag')
WEB_FIELDS = FIELDS + (
    'Pool Tag', 'Pool Current MinDiff', 'Pool Pubkey',
    'Active Threads', 'Block Value', 'Previous Block', 'Block Target',
    'Witness Commitment', 'Block Difficulty', 'Version', 'Bits', 'Time',
    'Limits', 'Size', 'Weight', 'Sigops', 'Txn Count',
)

SETTINGS = (
    ('mining', 'pool_address', 'Payout address', ''),
    ('mining', 'coinbase_tag_secondary', 'Mining tag', 'DATUM User'),
    ('datum', 'pool_host', 'Pool host', ''),
    ('datum', 'pool_port', 'Pool port', 28915),
    ('datum', 'pool_pubkey', 'Pool public key', ''),
    ('datum', 'pooled_mining_only', 'Require pool connection', False),
    ('stratum', 'listen_addr', 'Miner bind address', '0.0.0.0'),
    ('stratum', 'listen_port', 'Miner port', 23334),
    ('api', 'listen_addr', 'Dashboard bind address', '127.0.0.1'),
    ('api', 'listen_port', 'Dashboard port', 7152),
)


def read_config(path):
    config = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(config, dict) or any(
            key in config and not isinstance(config[key], dict)
            for key in ('bitcoind', 'mining', 'datum', 'stratum', 'api')):
        raise ValueError('Invalid DATUM configuration structure.')
    return config


def update_config(config, values, rpc_port, user, password):
    for section, key, label, default in SETTINGS:
        if key == 'coinbase_tag_secondary' and key not in values[section]:
            continue
        value = values[section][key]
        if type(value) is not type(default):
            raise ValueError(f'Invalid value for {label.lower()}.')
        if type(value) is int and not 1 <= value <= 65535:
            raise ValueError(f'{label} must be between 1 and 65535.')
        config.setdefault(section, {})[key] = value
    mining, pool, stratum, api = (config[k] for k in ('mining', 'datum', 'stratum', 'api'))
    if not re.fullmatch(r'[A-Za-z0-9]{14,90}', mining['pool_address']):
        raise ValueError('Enter an XBT mainnet payout address.')
    if 'coinbase_tag_secondary' in values['mining']:
        tag = mining['coinbase_tag_secondary']
        primary = mining.get('coinbase_tag_primary', 'DATUM Gateway')
        if not isinstance(primary, str) or '\0' in primary or len(primary.encode('utf-8')) > 60:
            raise ValueError('The configured primary coinbase tag must be valid text of at most 60 UTF-8 bytes.')
        limit = min(60, 88 - len(primary.encode('utf-8')))
        if '\0' in tag or len(tag.encode('utf-8')) > limit:
            raise ValueError(f'Mining tag must be valid text of at most {limit} UTF-8 bytes for this configuration.')
    if pool['pool_host'] and not re.fullmatch(r'[A-Za-z0-9.:-]{1,253}', pool['pool_host']):
        raise ValueError('Enter a pool hostname or IP address without a URL or port.')
    if pool['pool_pubkey'] and not re.fullmatch(r'[0-9a-fA-F]{128}', pool['pool_pubkey']):
        raise ValueError('Pool public keys must contain 128 hexadecimal characters.')
    if not pool['pool_host'] and pool['pooled_mining_only']:
        raise ValueError('Set a pool host or allow solo mining.')
    IPv4Address(stratum['listen_addr'])
    if api['listen_addr'] not in ('0.0.0.0', '127.0.0.1'):
        raise ValueError('Set the dashboard bind address to 127.0.0.1 or 0.0.0.0.')
    if len({stratum['listen_port'], api['listen_port'], rpc_port}) != 3:
        raise ValueError('Miner, dashboard and node RPC ports must be different.')
    rpc = config.setdefault('bitcoind', {})
    rpc.update(rpcurl=f'https://127.0.0.1:{rpc_port}', rpcuser=user, rpcpassword=password)
    rpc.pop('rpccookiefile', None)
    api.setdefault('modify_conf', False)
    return config


def write_config(path, config):
    if path.is_symlink():
        raise ValueError('DATUM configuration cannot be a symbolic link.')
    with NamedTemporaryFile(mode='w', dir=path.parent, prefix='.datum-', delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(config, output, indent=2)
            output.write('\n')
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


class Dashboard(HTMLParser):
    def __init__(self, fields=FIELDS):
        super().__init__()
        self.fields = fields
        self.rows = {}
        self.cells = []
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.cells = []
        elif tag == 'td':
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag == 'td' and self.cell is not None:
            self.cells.append(' '.join(' '.join(self.cell).split()))
            self.cell = None
        elif tag == 'tr' and len(self.cells) == 2:
            key, value = self.cells
            key = key.rstrip(':')
            if key in self.fields:
                self.rows[key] = value[:256]


class DatumStatus:
    def __init__(self, config_path, rpc_port):
        self.config_path = config_path
        self.rpc_port = rpc_port

    def config_and_port(self):
        config = json.loads(self.config_path.read_text())
        if config['bitcoind']['rpcurl'] != f'https://127.0.0.1:{self.rpc_port}':
            raise ValueError('The saved DATUM gateway is configured for a different node.')
        port = config['api']['listen_port']
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('The saved DATUM dashboard has no valid local port.')
        return config, port

    def fetch(self, port, path):
        connection = HTTPConnection('127.0.0.1', port, timeout=2)
        try:
            connection.request('GET', path)
            response = connection.getresponse()
            if response.status != 200:
                raise ValueError(f'DATUM dashboard returned HTTP {response.status}.')
            body = response.read(256*1024+1)
        finally:
            connection.close()
        if len(body) > 256*1024:
            raise ValueError('DATUM dashboard exceeded the expected size.')
        return body.decode('utf-8', errors='replace')

    def coinbaser(self):
        config, port = self.config_and_port()
        address = config.get('mining', {}).get('pool_address', '')
        try:
            page = CoinbaseOutputs()
            page.feed(self.fetch(port, '/coinbaser'))
            if not page.found:
                raise ValueError('Coinbaser table missing from gateway response.')
            return address, page.outputs, ''
        except (OSError, HTTPException, ValueError) as error:
            return address, [], str(error)

    def miners(self):
        _, port = self.config_and_port()
        return json.loads(self.fetch(port, '/local-miners'))['miners']

    def snapshot(self, fields=FIELDS):
        _, port = self.config_and_port()
        dashboard = Dashboard(fields)
        dashboard.feed(self.fetch(port, '/'))
        if not dashboard.rows.get('Status') or 'Total Connections' not in dashboard.rows:
            raise ValueError('DATUM dashboard metrics were unavailable.')
        return dashboard.rows


class CoinbaseOutputs(Dashboard):
    def __init__(self):
        super().__init__(())
        self.found = False
        self.outputs = []

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag != 'tr' or len(self.cells) != 2:
            return
        value, address = self.cells
        if self.cells == ['Value', 'Address']:
            self.found = True
        elif self.found and re.fullmatch(r'\d+\.\d{8} BTC', value) and address:
            self.outputs.append((value.removesuffix(' BTC') + ' XBT', address))
