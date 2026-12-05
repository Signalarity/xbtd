"""Encrypted BIP39 seed storage for the native desktop wallet."""
import base64
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
from tempfile import NamedTemporaryFile
import unicodedata

from core import DEFAULT_STATE, ROOT

KDF_N = 1 << 17
KDF_R = 8
KDF_P = 1
LOCAL_PREFIX = 'xbtd-local-'
WALLET_NAME = re.compile(r'[A-Za-z0-9_-]{1,64}\Z')
MNEMONIC_LENGTHS = (12, 15, 18, 21, 24)


@lru_cache(maxsize=1)
def wordlist():
    words = (ROOT/'assets/bip39-english.txt').read_text(encoding='utf-8').split()
    if len(words) != 2048 or words != sorted(set(words)):
        raise ValueError('BIP39 word list is missing or invalid.')
    return words


def make_mnemonic():
    entropy = secrets.token_bytes(16)
    checksum = hashlib.sha256(entropy).digest()[0] >> 4
    number = (int.from_bytes(entropy, 'big') << 4) | checksum
    return ' '.join(wordlist()[(number >> shift) & 2047] for shift in range(121, -1, -11))


def verified_mnemonic(text):
    words = unicodedata.normalize('NFKD', text).lower().split()
    if len(words) not in MNEMONIC_LENGTHS:
        raise ValueError('Enter a 12, 15, 18, 21, or 24 word English BIP39 recovery phrase.')
    positions = {word: index for index, word in enumerate(wordlist())}
    number = 0
    for word in words:
        if word not in positions:
            raise ValueError('A recovery word is outside the English BIP39 list.')
        number = (number << 11) | positions[word]
    checksum_bits = len(words) // 3
    entropy = (number >> checksum_bits).to_bytes(checksum_bits*4, 'big')
    expected = hashlib.sha256(entropy).digest()[0] >> (8-checksum_bits)
    if number & ((1 << checksum_bits)-1) != expected:
        raise ValueError('The recovery phrase checksum is incorrect.')
    return ' '.join(words)


def run_signer(network, phrase, operation, **values):
    phrase = verified_mnemonic(phrase)
    seed = hashlib.pbkdf2_hmac('sha512', phrase.encode(), b'mnemonic', 2048, dklen=64)
    executable = ROOT/'bin/xbtd-wallet-signer'
    if not executable.is_file():
        raise RuntimeError('Build xbtd to install its local wallet signer.')
    request = dict(values, operation=operation, network=network, seed=seed.hex())
    completed = subprocess.run([str(executable)], input=json.dumps(request), capture_output=True,
                               text=True, timeout=60, check=False)
    try:
        response = json.loads(completed.stdout)
    except (ValueError, TypeError) as error:
        raise RuntimeError('The local wallet signer could not complete the request.') from error
    if completed.returncode:
        raise ValueError(response.get('error', 'The local wallet signer rejected the request.'))
    return response


def key_path(profile, wallet_name):
    if not WALLET_NAME.fullmatch(wallet_name):
        raise ValueError('Invalid local wallet name.')
    directory = Path(profile)/'desktop-keys'
    if directory.is_symlink():
        raise ValueError('The desktop key directory must be a local directory.')
    return directory/(wallet_name+'.json')


def local_wallet_name(account):
    return LOCAL_PREFIX+hashlib.sha256(account.encode()).hexdigest()[:20]


def wallet_key_matches(data, name):
    if data['version'] == 1:
        return local_wallet_name(data['account']) == name
    return data['version'] == 2 and data.get('wallet') == name


def descriptors_match_seed(derived, existing):
    def body(descriptor):
        return descriptor.partition('#')[0]

    def canonical(descriptor):
        origin, end, suffix = body(descriptor).partition(']')
        return origin.lower().replace("'", 'h') + end + suffix if end else origin

    expected = {canonical(row['desc']) for row in derived}
    without_origin = {'wpkh(' + desc.split(']', 1)[1] for desc in expected if desc.startswith('wpkh([')}
    return bool(existing) and all(
        canonical(row['desc']) in expected or body(row['desc']) in without_origin
        for row in existing
    )


def key_metadata(profile, network):
    directory = Path(profile)/'desktop-keys'
    result = {}
    if directory.is_symlink():
        return result
    for path in sorted(directory.glob('*.json')):
        if path.is_symlink() or not WALLET_NAME.fullmatch(path.stem):
            continue
        try:
            data = json.loads(path.read_text())
            if data['network'] == network and isinstance(data['label'], str) and wallet_key_matches(data, path.stem):
                result[path.stem] = data['label']
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return result


def _derive(passphrase, salt):
    return hashlib.scrypt(passphrase.encode('utf-8'), salt=salt, n=KDF_N, r=KDF_R, p=KDF_P,
                          maxmem=256*1024*1024, dklen=32)


def _aad(data):
    fields = ('version', 'network', 'account', 'label', 'birthday')
    if data['version'] == 2:
        fields += ('wallet',)
    return json.dumps({key: data[key] for key in fields}, sort_keys=True, separators=(',', ':')).encode()


def write_key(profile, network, account, label, birthday, phrase, passphrase, *, wallet_name=None):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if len(passphrase) < 12 or len(passphrase.encode()) > 1024:
        raise ValueError('Use a local password of at least 12 characters.')
    name = local_wallet_name(account) if wallet_name is None else wallet_name
    path = key_path(profile, name)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    if path.exists() or path.is_symlink():
        raise ValueError('This wallet already has a local key backup in this profile.')
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    data = dict(version=1, network=network, account=account, label=label, birthday=birthday)
    if wallet_name is not None:
        data.update(version=2, wallet=name)
    ciphertext = AESGCM(_derive(passphrase, salt)).encrypt(
        nonce, verified_mnemonic(phrase).encode(), _aad(data),
    )
    for key, value in (('salt', salt), ('nonce', nonce), ('ciphertext', ciphertext)):
        data[key] = base64.b64encode(value).decode()
    with NamedTemporaryFile(mode='w', dir=path.parent, prefix='.key-', delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(data, output)
            output.flush()
            os.fsync(output.fileno())
            output.close()
            os.link(temporary, path, follow_symlinks=False)
            directory_fd = os.open(path.parent, os.O_RDONLY|os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            temporary.unlink(missing_ok=True)
    return name


def unlock_key(profile, wallet_name, network, passphrase):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    path = key_path(profile, wallet_name)
    with os.fdopen(os.open(path, os.O_RDONLY|os.O_NOFOLLOW)) as source:
        if os.fstat(source.fileno()).st_mode & 0o077:
            raise ValueError('The encrypted wallet key file must be owner-only.')
        data = json.loads(source.read(16384))
    if data['network'] != network or not wallet_key_matches(data, wallet_name):
        raise ValueError('The encrypted wallet belongs to another account or network.')
    salt, nonce, ciphertext = (base64.b64decode(data[key], validate=True) for key in
                               ('salt', 'nonce', 'ciphertext'))
    if len(salt) != 16 or len(nonce) != 12 or len(passphrase.encode()) > 1024:
        raise ValueError('Invalid encrypted wallet data.')
    try:
        plaintext = AESGCM(_derive(passphrase, salt)).decrypt(nonce, ciphertext, _aad(data))
    except InvalidTag as error:
        raise ValueError('Incorrect local password or damaged wallet key file.') from error
    return verified_mnemonic(plaintext.decode()), data['birthday']


def qr_matrix(text):
    import sys
    vendor = DEFAULT_STATE/'wallet-vendor'
    if vendor.is_dir() and str(vendor) not in sys.path:
        sys.path.append(str(vendor))
    import qrcode
    code = qrcode.QRCode(border=4)
    code.add_data(text)
    code.make(fit=True)
    return code.get_matrix()
