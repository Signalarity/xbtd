from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from core import ReadOnlyKnotsRPC, XBT_CHECKPOINT_HASH, Settings, load_settings, save_settings, node_arguments, prepare_profile, validate_endpoint, validate_storage_mode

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

    def test_archival_mode_requires_new_folder_after_pruned_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            pruned = Settings(network='mainnet', data_root=tmp, prune_mib=2048)
            archival = replace(pruned, prune_mib=0)
            prepare_profile(pruned)
            validate_storage_mode(archival, pruned)
            (pruned.profile/'data').mkdir()
            with self.assertRaisesRegex(ValueError, 'Choose a new data folder'):
                validate_storage_mode(archival)
            (pruned.profile/'.pruned-mode').rmdir()
            with self.assertRaisesRegex(ValueError, 'Choose a new data folder'):
                validate_storage_mode(archival, pruned)
            validate_storage_mode(replace(archival, data_root=str(Path(tmp)/'new')), pruned)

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

class ExistingNodeTests(unittest.TestCase):
    def settings(self, **kwargs):
        return Settings(backend='existing', network='mainnet', **kwargs)

    def test_existing_mode_cannot_create_or_launch_node(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self.settings(data_root=tmp)
            with self.assertRaises(ValueError): prepare_profile(s)
            with self.assertRaises(ValueError): node_arguments(s)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_readonly_rpc_rejects_mutations_before_credentials(self):
        rpc = ReadOnlyKnotsRPC(self.settings())
        for method in ('stop','setban','addnode','sendrawtransaction','getwalletinfo','createwallet'):
            with self.subTest(method=method), self.assertRaises(ValueError): rpc.call(method)
        with self.assertRaises(ValueError): rpc.call('getblockhash', 1)

    def test_checkpoint_and_network_guard(self):
        rpc = ReadOnlyKnotsRPC(self.settings())
        def responses(method, *params):
            return {'getblockchaininfo':{'chain':'main','blocks':983875},
                    'getnetworkinfo':{'subversion':'/Satoshi:29.5.1/Knots:20260508/'},
                    'getblockhash':'BTC hash, not XBT'}[method]
        with patch.object(rpc, 'call', side_effect=responses) as calls:
            with self.assertRaisesRegex(ValueError, 'checkpoint mismatch'): rpc.snapshot()
            self.assertFalse(any(c.args[0]=='getpeerinfo' for c in calls.call_args_list))
        with patch.object(rpc, 'call', return_value={'chain':'test','blocks':983875}):
            with self.assertRaisesRegex(ValueError, 'different network'): rpc.snapshot()

    def test_core_peer_fields_are_normalized(self):
        rpc = ReadOnlyKnotsRPC(self.settings())
        values = {'getblockchaininfo':{'chain':'main','blocks':983875,'pruned':True},
                  'getnetworkinfo':{'subversion':'/Satoshi:29.5.1/Knots:20260508/'},
                  'getblockhash':XBT_CHECKPOINT_HASH,
                  'getpeerinfo':[{'id':1,'synced_headers':983875,'synced_blocks':983874,
                                  'transport_protocol_type':'v2','inflight':[]}],
                  'getmempoolinfo':{'size':0},'getnettotals':{},'uptime':123}
        with patch.object(rpc,'call',side_effect=lambda method,*args: values[method]):
            snapshot = rpc.snapshot()
        self.assertEqual(snapshot['chain']['chain'],'mainnet')
        self.assertEqual(snapshot['peers'][0]['currentheight'],983875)
        self.assertTrue(snapshot['peers'][0]['v2_connection'])
        self.assertEqual(snapshot['node_uptime'],123)

if __name__ == '__main__':
    unittest.main()
