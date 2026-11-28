from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
from core import Settings,XBT_CHECKPOINT_HASH
from migration import SourceKnotsRPC,preflight

class MigrationPreflightTests(unittest.TestCase):
    def fake_source(self,directory,overrides=None):
        responses={'getblockchaininfo':{'chain':'main','blocks':983878,'initialblockdownload':False,'pruned':True,'pruneheight':976473},
            'getchainstates':{'chainstates':[{'validated':True}]},
            'getnetworkinfo':{'version':290501,'subversion':'/Satoshi:29.5.1/Knots:20260508/'},
            'getblockhash':XBT_CHECKPOINT_HASH}
        responses.update(overrides or {})
        return SimpleNamespace(adapter=SimpleNamespace(directory=directory),call=lambda name,*args:responses[name])

    def test_preflight_is_read_only_and_checks_capacity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source_dir=root/'knots';source_dir.mkdir();destination=root/'new-xbtd'
            source=self.fake_source(source_dir)
            s=Settings(backend='existing',network='mainnet')
            with patch('migration.SourceKnotsRPC',return_value=source),patch('migration.shutil.disk_usage',return_value=SimpleNamespace(free=20*1024**3)):
                _,assessment=preflight(s,destination)
            self.assertEqual(assessment['source_height'],983878)
            self.assertFalse(destination.exists())
            self.assertEqual(list(source_dir.iterdir()),[])
            with patch('migration.SourceKnotsRPC',return_value=source),patch('migration.shutil.disk_usage',return_value=SimpleNamespace(free=1)):
                with self.assertRaisesRegex(ValueError,'Insufficient'):preflight(s,destination)

    def test_rejects_unvalidated_wrong_chain_and_unpinned_sources(self):
        cases=[{'getchainstates':{'chainstates':[{'validated':False}]}},
               {'getblockchaininfo':{'chain':'main','blocks':983878,'initialblockdownload':True}},
               {'getblockhash':'BTC-chain-hash'},
               {'getnetworkinfo':{'version':290500,'subversion':'/Satoshi:29.5.0/Knots:20260508/'}},
               {'getblockchaininfo':{'chain':'test','blocks':983878}}]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);directory=root/'knots';directory.mkdir()
            for overrides in cases:
                with self.subTest(overrides=overrides),patch('migration.SourceKnotsRPC',return_value=self.fake_source(directory,overrides)):
                    with self.assertRaises(ValueError):preflight(Settings(backend='existing',network='mainnet'),root/'new')

    def test_source_directory_cannot_be_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);directory=root/'mainnet';directory.mkdir()
            with patch('migration.SourceKnotsRPC',return_value=self.fake_source(directory)):
                with self.assertRaisesRegex(ValueError,'separate'):preflight(Settings(backend='existing',network='mainnet'),root)

    def test_export_adapter_never_permits_wallet_stop_or_arbitrary_exports(self):
        source=SourceKnotsRPC(Settings(backend='existing',network='mainnet'))
        for method in ('stop','sendrawtransaction','getwalletinfo','loadtxoutset','invalidateblock'):
            with self.subTest(method=method),self.assertRaises(ValueError):source.call(method)
        with self.assertRaises(ValueError):source.call('dumptxoutset','/arbitrary/file','latest')
        with tempfile.TemporaryDirectory() as tmp:
            file=Path(tmp)/'not-a-pipe';file.write_text('preserve this')
            source.snapshot_pipe=file
            with self.assertRaises(ValueError):source.call('dumptxoutset',str(file),'latest')
            self.assertEqual(file.read_text(),'preserve this')

if __name__=='__main__':unittest.main()
