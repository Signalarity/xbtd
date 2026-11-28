import json
import os
from pathlib import Path
import tempfile
import unittest
from core import Settings, load_settings, save_settings, node_arguments, prepare_profile, validate_endpoint

class SettingsTests(unittest.TestCase):
    def test_network_isolation_and_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            profiles = []
            for network in ('regtest', 'mainnet', 'testnet4'):
                s = Settings(network=network, data_root=tmp)
                profiles.append(s.profile)
                args = node_arguments(s)
                self.assertEqual('--regtest' in args, network == 'regtest')
                self.assertEqual('--testnet4' in args, network == 'testnet4')
                self.assertIn('--rejectnonstd', args)
                self.assertTrue(any(arg.startswith('--rpclisten=127.0.0.1:') for arg in args))
                self.assertFalse(any(arg.startswith('--rpcpass=') for arg in args))
            self.assertEqual(len(set(profiles)), 3)

    def test_invalid_combinations_and_types(self):
        for overrides in ({'p2p_port': 0}, {'rpc_port': 28445}, {'prune_mib': 100},
                          {'prune_mib': 1536, 'tx_index': True}, {'connect_only': True},
                          {'network': 'bitcoin'}, {'cache_mib': True}, {'listen': 'yes'}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                Settings(**overrides).validate()

    def test_settings_roundtrip_no_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp)/'settings.json'
            s = Settings(data_root=tmp, peers='127.0.0.1:18444', connect_only=True, v2_transport=False)
            save_settings(file, s)
            self.assertEqual(load_settings(file), s)
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            self.assertNotIn('rpcpass', file.read_text())
            data = json.loads(file.read_text()); data['private_key'] = 'not-supported'; file.write_text(json.dumps(data))
            with self.assertRaises(ValueError): load_settings(file)

    def test_profile_credentials_and_foreign_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Settings(data_root=tmp)
            directory, user, password = prepare_profile(s)
            self.assertGreaterEqual(len(password), 64)
            self.assertEqual((directory/'xbtd.conf').stat().st_mode & 0o777, 0o600)
            self.assertEqual(prepare_profile(s)[1:], (user, password))
            (directory/'xbtd.conf').write_text('rpcuser=a\nrpcpass=b\nconnect=other-node:8333\n')
            with self.assertRaises(ValueError): prepare_profile(s)
        with tempfile.TemporaryDirectory() as tmp:
            s = Settings(data_root=tmp); s.profile.mkdir(); (s.profile/'bitcoin.conf').write_text('')
            with self.assertRaises(ValueError): prepare_profile(s)

    def test_symlink_configs_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Settings(data_root=tmp)
            directory, _, _ = prepare_profile(s)
            config = directory/'xbtd.conf'; config.unlink()
            target = Path(tmp)/'foreign'; target.write_text('do not touch')
            config.symlink_to(target)
            with self.assertRaises(ValueError): prepare_profile(s)
            self.assertEqual(target.read_text(), 'do not touch')

    def test_endpoint_validation_and_literal_arguments(self):
        for value in ('127.0.0.1:8333', '[::1]:8333', 'example.onion:8333'):
            self.assertEqual(validate_endpoint(value), value)
        for value in ('--rpcpass=oops', 'host:8333 --nocheckpoints', 'example', 'a:99999', 'a:0', '::1:8333', 'a;evil:1'):
            with self.subTest(endpoint=value), self.assertRaises(ValueError): validate_endpoint(value)
        s = Settings(peers='[::1]:18444\n[::1]:18444', connect_only=True)
        self.assertEqual(node_arguments(s).count('--connect=[::1]:18444'), 1)

if __name__ == '__main__':
    unittest.main()
