"""Camera scanning for XBT payment addresses and payment URIs."""
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import parse_qsl

from PyQt5.QtCore import QProcess, Qt
from PyQt5.QtGui import QImage, QPixmap
from PyQt5.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QLabel, QVBoxLayout

from core import DEFAULT_STATE

BECH32_PREFIX = {'mainnet': 'bc1', 'testnet4': 'tb1', 'regtest': 'bcrt1'}
BASE58_PREFIX = {'mainnet': '13', 'testnet4': 'mn2', 'regtest': 'mn2'}
WIDTH, HEIGHT = 640, 480
FRAME_BYTES = WIDTH*HEIGHT


def parse_payment(text, network):
    text = text.strip()
    if len(text) > 2048 or not text.isascii() or any(ord(char) < 32 for char in text):
        raise ValueError('Scan an XBT address or payment QR.')
    address, query = text, ''
    if text[:8].lower() == 'bitcoin:':
        address, _, query = text[8:].partition('?')
    elif ':' in text or '?' in text:
        raise ValueError('Scan an XBT address or payment QR.')

    bech32 = re.fullmatch(r'(?:bc|tb|bcrt)1[023456789acdefghjklmnpqrstuvwxyz]{11,86}', address.lower())
    if bech32 and (address.islower() or address.isupper()):
        if not address.lower().startswith(BECH32_PREFIX[network]):
            raise ValueError('This payment address belongs to a different network.')
        address = address.lower()
    elif re.fullmatch(r'[123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz]{26,35}', address):
        if address[0] not in BASE58_PREFIX[network]:
            raise ValueError('This payment address belongs to a different network.')
    else:
        raise ValueError('Scan an XBT address or payment QR.')

    sats = None
    for key, value in parse_qsl(query, keep_blank_values=True):
        if key.startswith('req-'):
            raise ValueError('This QR requires an unsupported payment option.')
        if key != 'amount':
            continue
        if sats is not None or not re.fullmatch(r'[0-9]{1,8}(?:\.[0-9]{1,8})?', value):
            raise ValueError('This QR has an invalid payment amount.')
        whole, _, fraction = value.partition('.')
        sats = int(whole)*100_000_000 + int(fraction.ljust(8, '0'))
        if not 0 < sats <= 21_000_000*100_000_000:
            raise ValueError('This QR has an invalid payment amount.')
    return address, sats


def qr_reader():
    vendor = DEFAULT_STATE/'wallet-vendor'
    if vendor.is_dir() and str(vendor) not in sys.path:
        sys.path.append(str(vendor))
    from PIL import Image
    import zxingcpp

    def read(frame):
        pixels = Image.frombytes('L', (WIDTH, HEIGHT), frame)
        return zxingcpp.read_barcode(pixels, formats=zxingcpp.BarcodeFormat.QRCode)

    return read


class PaymentScanner(QDialog):
    def __init__(self, parent, network):
        super().__init__(parent)
        self.setWindowTitle('Scan payment QR')
        self.network = network
        self.payment = None
        self.pending = bytearray()
        self.process = QProcess(self)
        self.process.readyReadStandardOutput.connect(self.show_frame)
        self.process.readyReadStandardError.connect(self.read_error)
        self.process.errorOccurred.connect(lambda _: self.capture_failed())
        self.process.finished.connect(lambda *_: self.capture_failed())
        self.finished.connect(self.stop_camera)
        self.error = ''
        self.stopping = False

        layout = QVBoxLayout(self)
        self.cameras = QComboBox()
        layout.addWidget(self.cameras)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setFixedSize(WIDTH, HEIGHT)
        layout.addWidget(self.preview)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        for device in sorted(Path('/dev').glob('video[0-9]*'), key=lambda path: path.name):
            name = Path('/sys/class/video4linux')/device.name/'name'
            try:
                label = f'{name.read_text().strip()} ({device})'
            except OSError:
                label = str(device)
            self.cameras.addItem(label, str(device))
        self.ffmpeg = shutil.which('ffmpeg')
        self.reader = None
        if not self.cameras.count():
            self.status.setText('No camera found. Connect a Linux video camera and reopen the scanner.')
        elif not self.ffmpeg:
            self.status.setText('Install FFmpeg to scan with a camera.')
        else:
            try:
                self.reader = qr_reader()
            except ImportError:
                self.status.setText('Install the Python zxing-cpp and Pillow packages to scan QR codes.')
        self.cameras.setEnabled(self.reader is not None)
        self.cameras.currentIndexChanged.connect(self.start_camera)

    def showEvent(self, event):
        super().showEvent(event)
        if self.reader is not None:
            self.start_camera()

    def start_camera(self):
        self.stop_camera()
        self.pending.clear()
        self.error = ''
        self.preview.clear()
        self.status.setText('Hold the payment QR in front of the camera.')
        self.process.start(self.ffmpeg, [
            '-nostdin', '-hide_banner', '-loglevel', 'error',
            '-f', 'video4linux2', '-i', self.cameras.currentData(),
            '-an', '-vf', 'fps=5,scale=640:480:force_original_aspect_ratio=decrease,pad=640:480:(ow-iw)/2:(oh-ih)/2',
            '-pix_fmt', 'gray', '-threads', '1', '-f', 'rawvideo', 'pipe:1',
        ])

    def stop_camera(self, *_):
        self.stopping = True
        if self.process.state() != QProcess.NotRunning:
            self.process.kill()
            self.process.waitForFinished(1000)
        self.stopping = False

    def read_error(self):
        data = bytes(self.process.readAllStandardError()).decode(errors='replace').strip()
        if data:
            self.error = data[-360:]

    def capture_failed(self):
        if not self.stopping:
            self.read_error()
            detail = self.error or self.process.errorString()
            self.status.setText(f'Could not read this camera. Try another device if listed. {detail}')

    def show_frame(self):
        self.pending.extend(bytes(self.process.readAllStandardOutput()))
        if self.stopping or len(self.pending) < FRAME_BYTES:
            return
        end = len(self.pending)//FRAME_BYTES*FRAME_BYTES
        frame = bytes(self.pending[end-FRAME_BYTES:end])
        del self.pending[:end]
        image = QImage(frame, WIDTH, HEIGHT, WIDTH, QImage.Format_Grayscale8)
        self.preview.setPixmap(QPixmap.fromImage(image))
        code = self.reader(frame)
        if code is None:
            return
        try:
            self.payment = parse_payment(code.text, self.network)
        except ValueError as error:
            self.status.setText(str(error))
            return
        self.accept()
