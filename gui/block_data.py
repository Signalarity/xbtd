"""Read-only block analysis shared by the desktop and browser explorers."""
from decimal import Decimal
import re

from core import RETARGET_BLOCKS

TARGET_PERIOD_SECONDS = RETARGET_BLOCKS * 600
POOL_TAGS = {
    b'/poolin.com/': 'Poolin', b'/poolin/': 'Poolin', b'/f2pool/': 'F2Pool',
    b'/antpool/': 'AntPool', b'/viabtc/': 'ViaBTC', b'/btc.com/': 'BTC.com',
    b'/slush/': 'Slush Pool', b'/braiins/': 'Braiins Pool',
    b'/foundry usa pool/': 'Foundry USA', b'/luxor/': 'Luxor',
}


def read_difficulty_period(rpc, tip, height, network):
    first_height = height - height % RETARGET_BLOCKS
    intervals = height - first_height
    if network == 'regtest' or not intervals:
        return first_height, intervals, None, None
    first_hash = rpc.call('getblockhash', first_height)
    first = rpc.call('getblockheader', first_hash)
    last = rpc.call('getblockheader', tip)
    elapsed = last['time'] - first['time']
    if elapsed <= 0:
        return first_height, intervals, None, None
    average = elapsed / intervals
    change = None
    if network == 'mainnet':
        bits = int(last['bits'], 16)
        mantissa = bits & 0x7fffff
        exponent = (bits >> 24) - 3
        target = mantissa << (8 * exponent) if exponent >= 0 else mantissa >> (-8 * exponent)
        projected = elapsed * (RETARGET_BLOCKS - 1) // intervals
        timespan = max(TARGET_PERIOD_SECONDS // 4, min(projected, TARGET_PERIOD_SECONDS * 4))
        next_target = min((1 << 224) - 1, target * timespan // TARGET_PERIOD_SECONDS)
        if next_target:
            change = (target / next_target - 1) * 100
    return first_height, intervals, average, change


def coinbase_attribution(coinbase):
    inputs = coinbase.get('vin', [])
    script = bytes.fromhex(inputs[0].get('coinbase', '')) if inputs else b''
    if not script:
        raise ValueError('Coinbase input unavailable.')
    miner = coinbase_tag = ''
    pool = next((name for token, name in POOL_TAGS.items() if token in script.lower()), '')

    # DATUM puts a tag push after the BIP34 height, followed by its gateway ID.
    height_size = script[0]
    offset = height_size + 1
    if 1 <= height_size <= 5 and offset < len(script):
        size = script[offset]
        offset += 1
        if size == 76 and offset < len(script):
            size = script[offset]
            offset += 1
        end = offset + size
        tag = script[offset:end]
        if (0 < size <= 94 and end < len(script) and tag.endswith(b'\0')
                and script[end] in (3, 11) and len(script) > end + script[end]):
            primary, separator, secondary = tag[:-1].partition(b'\x0f')
            primary = primary.decode('utf-8', errors='replace')
            secondary = secondary.decode('utf-8', errors='replace')
            if (not primary or primary.isprintable()) and (not secondary or secondary.isprintable()):
                if separator:
                    miner = secondary
                if script[end] == 11 and primary and primary != 'DATUM Gateway':
                    pool = primary
                elif primary and primary != 'DATUM Gateway':
                    coinbase_tag = primary
    if not miner and not pool and not coinbase_tag:
        match = re.search(rb'/([A-Za-z][A-Za-z0-9 ._+-]{1,40})/', script)
        if match:
            coinbase_tag = match[1].decode('ascii')

    payouts = [output for output in coinbase.get('vout', []) if output.get('value', 0) > 0]
    address = ''
    if len(payouts) == 1:
        destination = payouts[0].get('scriptPubKey', {})
        addresses = destination.get('addresses', [])
        address = destination.get('address') or (addresses[0] if len(addresses) == 1 else '')
    total = sum((Decimal(str(output['value'])) for output in payouts), Decimal())
    return miner, pool, coinbase_tag, address, len(payouts), total
