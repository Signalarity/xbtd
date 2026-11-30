import tempfile
import unittest
from unittest.mock import patch

from wallet_keys import key_metadata, key_path, make_mnemonic, unlock_key, verified_mnemonic, write_key


class WalletKeyTests(unittest.TestCase):
    phrase = 'abandon '*11+'about'
    password = 'regtest key password'

    def test_mnemonic_checksum(self):
        with patch('wallet_keys.secrets.token_bytes', return_value=bytes(16)):
            self.assertEqual(make_mnemonic(), self.phrase)
        self.assertEqual(verified_mnemonic(self.phrase.upper()), self.phrase)
        with self.assertRaisesRegex(ValueError, 'checksum'):
            verified_mnemonic('abandon '*12)

    def test_encrypted_backup(self):
        try:
            import cryptography  # noqa: F401
        except ImportError:
            self.skipTest('cryptography is required for the encrypted wallet')
        with tempfile.TemporaryDirectory() as profile:
            name = write_key(profile, 'regtest', 'test-account', 'Example', 0, self.phrase, self.password)
            path = key_path(profile, name)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(self.phrase, path.read_text())
            self.assertEqual(key_metadata(profile, 'regtest'), {name: 'Example'})
            self.assertEqual(unlock_key(profile, name, 'regtest', self.password), (self.phrase, 0))
            with self.assertRaisesRegex(ValueError, 'Incorrect local password'):
                unlock_key(profile, name, 'regtest', 'incorrect password')
            with self.assertRaisesRegex(ValueError, 'another account or network'):
                unlock_key(profile, name, 'mainnet', self.password)
            with self.assertRaisesRegex(ValueError, 'already has a local key backup'):
                write_key(profile, 'regtest', 'test-account', 'Example', 0, self.phrase, self.password)


if __name__ == '__main__':
    unittest.main()
