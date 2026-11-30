"""BBQr PSBT export for camera-based signers."""
import base64
import binascii

BASE36 = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'
CHUNK_SIZE = 240


def _index(value):
    return BASE36[value//36] + BASE36[value%36]


def psbt_qr_frames(encoded):
    try:
        data = base64.b64decode(encoded, validate=True)
    except binascii.Error as error:
        raise ValueError('The prepared PSBT is invalid.') from error
    if not data.startswith(b'psbt\xff'):
        raise ValueError('The prepared PSBT is invalid.')
    # Base32 chunks end on a byte boundary so scanners can decode each part.
    text = base64.b32encode(data).decode('ascii').rstrip('=')
    total = (len(text)+CHUNK_SIZE-1)//CHUNK_SIZE
    if total >= 36**2:
        raise ValueError('This PSBT is too large for QR export. Copy the PSBT instead.')
    return [f'B$2P{_index(total)}{_index(i)}{text[start:start+CHUNK_SIZE]}'
            for i, start in enumerate(range(0, len(text), CHUNK_SIZE))]
