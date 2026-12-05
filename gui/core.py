"""Settings, process arguments and authenticated local RPC for xbtd Desktop."""
from __future__ import annotations
import base64
from dataclasses import asdict, dataclass, fields
import ipaddress
import json
import os
from pathlib import Path
import secrets
import ssl
from tempfile import NamedTemporaryFile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE = Path(os.environ.get('XBTD_DESKTOP_STATE', str(ROOT.parent / 'build/xbtd-gui')))
NETWORKS = {'regtest': (28445, 28446), 'mainnet': (8333, 28336), 'testnet4': (28545, 28546)}
APP_ID = 'xbtd-desktop-v1'

@dataclass
class Settings:
    backend: str = 'managed'
    existing_datadir: str = str(Path.home() / '.bitcoin')
    existing_rpc_port: int = 8332
    network: str = 'regtest'
    data_root: str = str(DEFAULT_STATE / 'profiles')
    p2p_port: int = 28445
    rpc_port: int = 28446
    listen: bool = True
    public_listen: bool = False
    external_address: str = ''
    dns_seed: bool = True
    max_peers: int = 32
    max_outbound: int = 8
    cache_mib: int = 256
    prune_mib: int = 0
    tx_index: bool = False
    blocks_only: bool = False
    v2_transport: bool = True
    reject_nonstandard: bool = True
    reject_replacement: bool = False
    reject_fake_outputs: bool = False
    reject_dead_branches: bool = False
    reject_bare_envelopes: bool = False
    reject_fake_multisig: bool = True
    reject_token_messages: bool = False
    descriptor_wallets: bool = False
    shrike_history_cookie: str = ""
    proxy: str = ''
    peers: str = ''
    connect_only: bool = False
    log_level: str = 'info'
    poll_seconds: int = 5

    @property
    def profile(self) -> Path:
        return Path(self.data_root).expanduser().resolve() / self.network

    def validate(self):
        if self.backend not in ('managed', 'existing'):
            raise ValueError('Choose a managed xbtd or an existing Knots node.')
        if not isinstance(self.existing_datadir, str) or not self.existing_datadir.strip() or '\n' in self.existing_datadir:
            raise ValueError('Choose an existing Knots data folder.')
        if type(self.existing_rpc_port) is not int or not 1 <= self.existing_rpc_port <= 65535:
            raise ValueError('Existing node RPC port must be between 1 and 65535.')
        if self.network not in NETWORKS:
            raise ValueError('Choose XBT mainnet, testnet4, or local regtest.')
        for name in ('p2p_port', 'rpc_port'):
            value = getattr(self, name)
            if type(value) is not int or not 1024 <= value <= 65535:
                raise ValueError('Ports must be integers between 1024 and 65535.')
        if self.rpc_port == self.p2p_port:
            raise ValueError('RPC and P2P must use different ports.')
        for name, low, high in [('max_peers', 8, 1000), ('max_outbound', 1, 64), ('cache_mib', 64, 4096),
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
        if not isinstance(self.shrike_history_cookie, str):
            raise ValueError('The Shrike history cookie must be a file path.')
        if self.shrike_history_cookie and (
            not Path(self.shrike_history_cookie).is_absolute() or '\n' in self.shrike_history_cookie
        ):
            raise ValueError('Enter an absolute path for the Shrike history cookie.')
        if self.log_level not in ('trace', 'debug', 'info', 'warn', 'error'):
            raise ValueError('Invalid log level.')
        if not isinstance(self.data_root, str) or not self.data_root.strip() or '\n' in self.data_root:
            raise ValueError('Choose a valid data folder.')
        if self.proxy:
            validate_endpoint(self.proxy)
        if not isinstance(self.external_address, str):
            raise ValueError('The advertised address must be a host and port.')
        if self.external_address:
            validate_endpoint(self.external_address)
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
    if path.is_symlink():
        raise ValueError('Settings files cannot be symbolic links.')
    with NamedTemporaryFile(mode='w', dir=path.parent, prefix=f'.{path.name}.', delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(asdict(settings), output, indent=2)
            output.write('\n')
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def load_settings(path: Path) -> Settings:
    if not path.exists():
        return Settings()
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError('Settings must be a JSON object.')
    data.pop('auto_connect', None)  # Ignore the retired option in older profiles.
    allowed = {field.name for field in fields(Settings)}
    if set(data) - allowed:
        raise ValueError('Settings contain unsupported options.')
    return Settings(**data).validate()


def validate_storage_mode(settings: Settings, previous: Settings | None = None):
    if settings.backend != 'managed' or settings.prune_mib:
        return
    profile = settings.profile
    previously_configured = (previous is not None and previous.prune_mib
                             and previous.profile == profile)
    if (profile / 'data').exists() and ((profile / '.pruned-mode').exists() or previously_configured):
        raise ValueError('Choose a new data folder for full archival mode. The node must download the full chain again.')


def prepare_profile(settings: Settings):
    """Refuse foreign node data and keep generated credentials owner-readable."""
    settings.validate()
    if settings.backend != 'managed':
        raise ValueError('Existing-node mode cannot create or modify a node profile.')
    validate_storage_mode(settings)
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
    if settings.prune_mib:
        (directory / '.pruned-mode').mkdir(mode=0o700, exist_ok=True)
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
    if settings.backend != 'managed':
        raise ValueError('Existing-node mode must never launch a child node.')
    p = settings.profile
    args = [f'--configfile={p}/xbtd.conf', f'--datadir={p}/data', f'--logdir={p}/logs',
            f'--rpccert={p}/rpc.cert', f'--rpckey={p}/rpc.key',
            f'--rpclisten=127.0.0.1:{settings.rpc_port}', f'--maxpeers={settings.max_peers}',
            f'--utxocachemaxsize={settings.cache_mib}', f'--debuglevel={settings.log_level}',
            '--rejectnonstd' if settings.reject_nonstandard else '--relaynonstd']
    if settings.network == 'regtest':
        args += ['--regtest', '--blake2bheight=20', '--blake2bheadline=xbtd isolated compatibility test',
                 '--rdtsexpiry=1819756800']
    elif settings.network == 'testnet4':
        args += ['--testnet4']
    args += [f'--listen={"0.0.0.0" if settings.public_listen else "127.0.0.1"}:{settings.p2p_port}'] if settings.listen else ['--nolisten']
    if settings.listen and settings.public_listen and settings.external_address:
        args += [f'--externalip={settings.external_address}']
    if not settings.dns_seed or settings.network == 'regtest':
        args += ['--nodnsseed']
    for option, enabled in [('txindex', settings.tx_index), ('blocksonly', settings.blocks_only),
                            ('v2transport', settings.v2_transport), ('rejectreplacement', settings.reject_replacement),
                            ('rejectfakeoutputs', settings.reject_fake_outputs),
                            ('rejectdeadbranches', settings.reject_dead_branches),
                            ('rejectbareenvelopes', settings.reject_bare_envelopes),
                            ('permitfakemultisig', not settings.reject_fake_multisig),
                            ('rejecttokenmessages', settings.reject_token_messages),
                            ('descriptorwallets', settings.descriptor_wallets)]:
        if enabled:
            args += ['--' + option]
    if settings.max_outbound != 8:
        args += [f'--maxoutbound={settings.max_outbound}']
    if settings.prune_mib:
        args += [f'--prune={settings.prune_mib}']
    if settings.shrike_history_cookie and settings.descriptor_wallets and settings.prune_mib and settings.network == 'mainnet':
        args += [f'--shrikehistorycookie={settings.shrike_history_cookie}']
    if settings.proxy:
        args += ['--proxy=' + settings.proxy]
    for peer in settings.peer_list():
        args += [(' --connect=' if settings.connect_only else ' --addpeer=').strip() + peer]
    return args


VISUAL_RPC_LIMIT = 4*1024*1024


def read_rpc_response(response, method):
    if method != 'getrawmempool':
        return json.load(response)
    data = response.read(VISUAL_RPC_LIMIT+1)
    if len(data) > VISUAL_RPC_LIMIT:
        raise ValueError('Mempool response exceeded the dashboard size limit.')
    return json.loads(data)


class LocalRPC:
    def __init__(self, settings: Settings, user: str, password: str):
        self.port = settings.rpc_port
        self.profile, self.network = settings.profile, settings.network
        self.certificate = settings.profile / 'rpc.cert'
        self.auth = 'Basic ' + base64.b64encode((user + ':' + password).encode()).decode()

    def call(self, method: str, *params):
        if method == 'xbtd_createwatchwallet':
            timeout = None
        else:
            timeout = 25 if method == 'node' and params[:1] == ('sync',) else 3
        return self._call('', method, params, timeout)

    def wallet_call(self, name: str, method: str, *params, timeout=300):
        if not name or any(ch not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for ch in name):
            raise ValueError('Invalid wallet name')
        return self._call(f'/wallet/{name}', method, params, timeout)

    def _call(self, path, method, params, timeout):
        # Pin this profile's self-signed certificate, validate the loopback SAN,
        # and bypass system proxies so credentials never leave localhost.
        context = ssl.create_default_context(cafile=str(self.certificate))
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context), NoRedirect())
        request = urllib.request.Request(f'https://127.0.0.1:{self.port}{path}',
            data=json.dumps({'jsonrpc': '1.0', 'id': 'desktop', 'method': method, 'params': list(params)}).encode(),
            headers={'Authorization': self.auth, 'Content-Type': 'application/json'})
        with opener.open(request, timeout=timeout) as response:
            result = read_rpc_response(response, method)
        if result.get('error'):
            raise RuntimeError(str(result['error'].get('message', 'RPC failed')))
        return result['result']

    def snapshot(self):
        snapshot = {}
        for field, method in (('chain', 'getblockchaininfo'), ('peers', 'getpeerinfo'),
                              ('mempool', 'getmempoolinfo'), ('traffic', 'getnettotals')):
            try:
                snapshot[field] = self._call('', method, (), 8)
            except (OSError, RuntimeError) as error:
                raise RuntimeError(f'{method}: {error}') from error
        snapshot['checkpoint'] = snapshot['chain'].get('validation_source')
        return snapshot


XBT_CHECKPOINT_HEIGHT = 961640
RETARGET_BLOCKS = 2016
XBT_CHECKPOINT_HASH = '0000000000000050c1e5f69672f459293be14f46e5a494e7a8c8541396f18eeb'


class ReadOnlyKnotsRPC:
    """Local cookie-authenticated attachment; never writes settings or stops Knots.

    Cookies are re-read for every call to handle a normal node restart. They are
    not copied into GUI settings, process arguments, logs, or a managed profile.
    """
    ALLOWED = frozenset({'getblockchaininfo', 'getpeerinfo', 'getmempoolinfo',
                         'getnettotals', 'getnetworkinfo', 'getblockhash', 'uptime',
                         'getblockheader', 'getblockstats', 'getrawmempool', 'getblock'})

    def __init__(self, settings: Settings):
        self.settings = Settings(**asdict(settings)).validate()
        if self.settings.backend != 'existing':
            raise ValueError('Choose existing-node mode before attaching to Knots.')
        base = Path(settings.existing_datadir).expanduser().resolve()
        self.directory = base if settings.network == 'mainnet' else base / settings.network
        self.cookie_file = self.directory / '.cookie'
        self.port = settings.existing_rpc_port

    def call(self, method: str, *params):
        if method not in self.ALLOWED:
            raise ValueError('Existing Knots connection is read-only; this RPC is not permitted.')
        if method == 'getblockhash' and (len(params) != 1 or type(params[0]) is not int or
                params[0] < 0 or (params[0] != XBT_CHECKPOINT_HEIGHT and params[0] % RETARGET_BLOCKS)):
            raise ValueError('Only the XBT checkpoint and difficulty-period starts can be queried by this adapter.')
        try:
            fd = os.open(self.cookie_file, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd) as cookie:
                credentials = cookie.read(4096).strip()
        except OSError:
            raise ValueError('Cannot read the Knots RPC cookie. Check the data folder, network, and that Knots is running.') from None
        if ':' not in credentials or '\n' in credentials or len(credentials) >= 4096:
            raise ValueError('The Knots RPC cookie has an invalid format.')
        auth = 'Basic ' + base64.b64encode(credentials.encode()).decode()
        # Plain HTTP is restricted to loopback, as in bitcoin-cli. No user-selected
        # host, redirects, or environment proxy can forward cookie credentials.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        request = urllib.request.Request(f'http://127.0.0.1:{self.port}',
            data=json.dumps({'jsonrpc': '1.0', 'id': 'xbtd-desktop-readonly', 'method': method, 'params': list(params)}).encode(),
            headers={'Authorization': auth, 'Content-Type': 'application/json'})
        with opener.open(request, timeout=4) as response:
            result = read_rpc_response(response, method)
        if result.get('error'):
            raise RuntimeError(str(result['error'].get('message', 'Read-only RPC failed')))
        return result['result']

    def snapshot(self):
        chain = self.call('getblockchaininfo')
        expected = {'mainnet': 'main', 'regtest': 'regtest', 'testnet4': 'testnet4'}[self.settings.network]
        if chain.get('chain') != expected:
            raise ValueError('Existing node reports a different network than selected. No data accepted.')
        network = self.call('getnetworkinfo')
        if '/Knots:' not in network.get('subversion', ''):
            raise ValueError('The local RPC is not identifying itself as Bitcoin Knots.')
        checkpoint = 'Test network; mainnet checkpoint is not applicable'
        if self.settings.network == 'mainnet':
            if int(chain.get('blocks', 0)) < XBT_CHECKPOINT_HEIGHT:
                raise ValueError('Node has not reached the XBT fork checkpoint; XBT identity cannot yet be verified.')
            if self.call('getblockhash', XBT_CHECKPOINT_HEIGHT) != XBT_CHECKPOINT_HASH:
                raise ValueError('XBT fork checkpoint mismatch. This may be a BTC node; no data accepted.')
            checkpoint = 'XBT fork checkpoint 961640 verified against the pinned XBT hash'
        chain = dict(chain, chain=self.settings.network)
        peers = []
        for value in self.call('getpeerinfo'):
            peer = dict(value)
            peer['currentheight'] = max(0, int(peer.get('synced_blocks', 0)), int(peer.get('synced_headers', 0)))
            peer['v2_connection'] = peer.get('transport_protocol_type') == 'v2'
            peer['syncnode'] = bool(peer.get('inflight'))
            peers.append(peer)
        return {'chain': chain, 'peers': peers, 'mempool': self.call('getmempoolinfo'),
                'traffic': self.call('getnettotals'), 'node_uptime': self.call('uptime'),
                'backend': 'existing', 'client': network.get('subversion', 'Knots'), 'checkpoint': checkpoint}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('Local RPC redirects are refused.')
