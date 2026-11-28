"""Settings, process arguments and authenticated local RPC for xbtd Desktop.

No wallet API, geolocation provider, or arbitrary command execution is exposed.
"""
from __future__ import annotations
import base64
from dataclasses import asdict, dataclass, fields
import ipaddress
import json
import os
from pathlib import Path
import secrets
import ssl
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE = ROOT.parent / 'build/xbtd-gui'
NETWORKS = {'regtest': (28445, 28446), 'mainnet': (28333, 28336), 'testnet4': (28545, 28546)}
APP_ID = 'xbtd-desktop-v1'

@dataclass
class Settings:
    network: str = 'regtest'
    data_root: str = str(DEFAULT_STATE / 'profiles')
    p2p_port: int = 28445
    rpc_port: int = 28446
    listen: bool = True
    public_listen: bool = False
    dns_seed: bool = True
    max_peers: int = 32
    cache_mib: int = 256
    prune_mib: int = 0
    tx_index: bool = False
    blocks_only: bool = False
    v2_transport: bool = True
    reject_replacement: bool = False
    proxy: str = ''
    peers: str = ''
    connect_only: bool = False
    log_level: str = 'info'
    poll_seconds: int = 5

    @property
    def profile(self) -> Path:
        return Path(self.data_root).expanduser().resolve() / self.network

    def validate(self):
        if self.network not in NETWORKS:
            raise ValueError('Choose XBT mainnet, testnet4, or local regtest.')
        for name in ('p2p_port', 'rpc_port'):
            value = getattr(self, name)
            if type(value) is not int or not 1024 <= value <= 65535:
                raise ValueError('Ports must be integers between 1024 and 65535.')
        if self.rpc_port == self.p2p_port:
            raise ValueError('RPC and P2P must use different ports.')
        for name, low, high in [('max_peers', 8, 1000), ('cache_mib', 64, 4096),
                                ('prune_mib', 0, 10000000), ('poll_seconds', 2, 60)]:
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f'{name} must be between {low} and {high}.')
        for field in fields(self):
            if isinstance(field.default, bool) and type(getattr(self, field.name)) is not bool:
                raise ValueError(f'{field.name} must be true or false.')
        if self.prune_mib and self.prune_mib < 1536:
            raise ValueError('Pruning requires at least 1536 MiB, or zero to disable.')
        if self.tx_index and self.prune_mib:
            raise ValueError('Transaction indexing and pruning cannot be enabled together.')
        if self.log_level not in ('trace', 'debug', 'info', 'warn', 'error'):
            raise ValueError('Invalid log level.')
        if not isinstance(self.data_root, str) or not self.data_root.strip() or '\n' in self.data_root:
            raise ValueError('Choose a valid data folder.')
        if self.proxy:
            validate_endpoint(self.proxy)
        peer_list = self.peer_list()
        if self.connect_only and not peer_list:
            raise ValueError('Connect-only mode requires at least one peer.')
        return self

    def peer_list(self):
        values = list(dict.fromkeys(line.strip() for line in self.peers.splitlines() if line.strip()))
        if len(values) > 64:
            raise ValueError('Use at most 64 explicit peers.')
        for peer in values:
            validate_endpoint(peer)
        return values


def validate_endpoint(value: str):
    if not isinstance(value, str) or len(value) > 300 or any(c.isspace() for c in value) or value.startswith('-'):
        raise ValueError('Peer/proxy addresses must be host:port or [IPv6]:port.')
    host, sep, port = value.rpartition(':')
    if not sep or not host or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError('Peer/proxy addresses must include a valid port.')
    if host.startswith('[') and host.endswith(']'):
        ipaddress.IPv6Address(host[1:-1])
    elif ':' in host or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-' for c in host):
        raise ValueError('Invalid hostname or bracketed IPv6 address.')
    return value


def save_settings(path: Path, settings: Settings):
    settings.validate()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    if path.is_symlink() or temporary.is_symlink():
        raise ValueError('Settings files cannot be symbolic links.')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as output:
        json.dump(asdict(settings), output, indent=2)
        output.write('\n')
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def load_settings(path: Path) -> Settings:
    if not path.exists():
        return Settings()
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError('Settings must be a JSON object.')
    allowed = {field.name for field in fields(Settings)}
    if set(data) - allowed:
        raise ValueError('Settings contain unsupported options.')
    return Settings(**data).validate()


def prepare_profile(settings: Settings):
    """Refuse foreign node data and keep generated credentials owner-readable."""
    settings.validate()
    directory = settings.profile
    marker = directory / '.xbtd-desktop'
    if directory.exists():
        if not marker.is_file() or marker.is_symlink() or marker.read_text().strip() != APP_ID:
            if any(directory.iterdir()):
                raise ValueError('This profile folder already contains unrelated files. Choose a new data root.')
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    if not marker.exists():
        marker.write_text(APP_ID + '\n')
    config = directory / 'xbtd.conf'
    if config.is_symlink():
        raise ValueError('The managed RPC config cannot be a symbolic link.')
    if not config.exists():
        fd = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as output:
            output.write(f'rpcuser=xbtd-desktop\nrpcpass={secrets.token_hex(32)}\n')
    config.chmod(0o600)
    user, password = read_credentials(config)
    return directory, user, password


def read_credentials(path: Path):
    values = {}
    for line in path.read_text().splitlines():
        if line.startswith(('rpcuser=', 'rpcpass=')):
            key, value = line.split('=', 1)
            values[key] = value
        elif line.strip() and not line.startswith('#'):
            raise ValueError('The GUI-managed config contains unsupported options. Use GUI Settings.')
    if not values.get('rpcuser') or not values.get('rpcpass'):
        raise ValueError('The GUI-managed config is missing its RPC credentials.')
    return values['rpcuser'], values['rpcpass']


def node_arguments(settings: Settings):
    settings.validate()
    p = settings.profile
    args = [f'--configfile={p}/xbtd.conf', f'--datadir={p}/data', f'--logdir={p}/logs',
            f'--rpccert={p}/rpc.cert', f'--rpckey={p}/rpc.key',
            f'--rpclisten=127.0.0.1:{settings.rpc_port}', f'--maxpeers={settings.max_peers}',
            f'--utxocachemaxsize={settings.cache_mib}', f'--debuglevel={settings.log_level}', '--rejectnonstd']
    if settings.network == 'regtest':
        args += ['--regtest', '--blake2bheight=20', '--blake2bheadline=xbtd isolated compatibility test',
                 '--rdtsexpiry=1819756800']
    elif settings.network == 'testnet4':
        args += ['--testnet4']
    args += [f'--listen={"0.0.0.0" if settings.public_listen else "127.0.0.1"}:{settings.p2p_port}'] if settings.listen else ['--nolisten']
    if not settings.dns_seed or settings.network == 'regtest':
        args += ['--nodnsseed']
    for option, enabled in [('txindex', settings.tx_index), ('blocksonly', settings.blocks_only),
                            ('v2transport', settings.v2_transport), ('rejectreplacement', settings.reject_replacement)]:
        if enabled:
            args += ['--' + option]
    if settings.prune_mib:
        args += [f'--prune={settings.prune_mib}']
    if settings.proxy:
        args += ['--proxy=' + settings.proxy]
    for peer in settings.peer_list():
        args += [(' --connect=' if settings.connect_only else ' --addpeer=').strip() + peer]
    return args


class LocalRPC:
    def __init__(self, settings: Settings, user: str, password: str):
        self.port = settings.rpc_port
        self.certificate = settings.profile / 'rpc.cert'
        self.auth = 'Basic ' + base64.b64encode((user + ':' + password).encode()).decode()

    def call(self, method: str, *params):
        # Pin this profile's self-signed certificate, validate the loopback SAN,
        # and bypass system proxies so credentials never leave localhost.
        context = ssl.create_default_context(cafile=str(self.certificate))
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
        request = urllib.request.Request(f'https://127.0.0.1:{self.port}',
            data=json.dumps({'jsonrpc': '1.0', 'id': 'desktop', 'method': method, 'params': list(params)}).encode(),
            headers={'Authorization': self.auth, 'Content-Type': 'application/json'})
        with opener.open(request, timeout=3) as response:
            result = json.load(response)
        if result.get('error'):
            raise RuntimeError(str(result['error'].get('message', 'RPC failed')))
        return result['result']

    def snapshot(self):
        info = self.call('getblockchaininfo')
        return {'chain': info, 'peers': self.call('getpeerinfo'),
                'mempool': self.call('getmempoolinfo'), 'traffic': self.call('getnettotals')}
