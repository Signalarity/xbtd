import base64
import unittest

from psbt_qr import psbt_qr_frames


class PSBTQRTests(unittest.TestCase):
    def test_multipart_frames_decode_separately(self):
        psbt = b'psbt\xff' + bytes(range(256))*3
        frames = psbt_qr_frames(base64.b64encode(psbt).decode())
        self.assertGreater(len(frames), 1)
        recovered = bytearray()
        for index, frame in enumerate(frames):
            self.assertEqual(frame[:4], 'B$2P')
            self.assertEqual(int(frame[4:6], 36), len(frames))
            self.assertEqual(int(frame[6:8], 36), index)
            fragment = frame[8:]
            recovered.extend(base64.b32decode(fragment + '='*((-len(fragment)) % 8)))
        self.assertEqual(bytes(recovered), psbt)

    def test_rejects_non_psbt(self):
        with self.assertRaisesRegex(ValueError, 'invalid'):
            psbt_qr_frames('YWJj')
