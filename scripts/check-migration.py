#!/usr/bin/env python3
"""End-to-end migration from an actually pruned disposable Knots node."""
import argparse
import base64
from dataclasses import replace
import json
import os
from pathlib import Path
import socket
import struct
import hashlib
import secrets
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'gui'))
from core import Settings,save_settings

def port():
    with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--knots-bin',type=Path,default=Path('/home/hayden/xbt-knots-29.5.1/bitcoin-29.5.1.knots20260508/bin'))
    p.add_argument('--keep',type=Path)
    p.add_argument('--gui',action='store_true')
    a=p.parse_args()
    temporary=tempfile.TemporaryDirectory(prefix='xbtd-pruned-migration-') if not a.keep else None
    base=Path(temporary.name) if temporary else a.keep;base.mkdir(exist_ok=True,parents=True)
    k=base/'knots';k.mkdir();krpc,kp2p=port(),port();logs=[];nodes=[]
    cli=[str(a.knots_bin/'bitcoin-cli'),'-regtest',f'-datadir={k}',f'-rpcport={krpc}','-rpcclienttimeout=120']
    def knots(method,*params):
        result=subprocess.run(cli+[method]+[v if isinstance(v,str) else json.dumps(v) for v in params],capture_output=True,text=True,timeout=130)
        if result.returncode:raise RuntimeError(method+': '+result.stderr)
        try:return json.loads(result.stdout)
        except json.JSONDecodeError:return result.stdout.strip() or None
    def wait(fn,label,timeout=60):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            if app is not None: app.processEvents()
            try:
                value=fn()
                if value:return value
            except Exception:pass
            time.sleep(.1)
        raise RuntimeError('Timed out: '+label)
    checks=[]
    app=None
    if a.gui:
        os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
        from PyQt5.QtWidgets import QApplication
        from migrate_dialog import MigrationDialog
        from app import STYLE
        app=QApplication([]);app.setStyleSheet(STYLE)
    try:
        logs.append((base/'knots.log').open('w'))
        args=[str(a.knots_bin/'bitcoind'),'-regtest',f'-datadir={k}',f'-rpcport={krpc}',f'-port={kp2p}',f'-bind=127.0.0.1:{kp2p}',
            '-connect=0','-dnsseed=0','-discover=0','-listenonion=0','-onion=0','-upnp=0','-natpmp=0',
            '-prune=1','-fastprune=1','-fallbackfee=0.0001','-testactivationheight=blake2b@20',
            '-blake2b_headline=xbtd isolated compatibility test','-rdtsexpiry=1819756800']
        nodes.append(subprocess.Popen(args,stdout=logs[0],stderr=subprocess.STDOUT))
        wait(lambda:knots('getblockchaininfo'),'Knots startup')
        knots('createwallet','migration-test');address=knots('getnewaddress','','bech32')
        invalid_key_script='2102'+'ff'*32+'ac'
        knots('generatetodescriptor',1,'raw('+invalid_key_script+')')
        knots('generatetodescriptor',1,'raw(4c)')
        knots('generatetoaddress',598,address)
        # Include a real confirmed spend in the retained undo/replay window.
        knots('sendtoaddress',knots('getnewaddress','','bech32m'),'1')
        knots('generatetoaddress',2,address)
        knots('pruneblockchain',250)
        source=knots('getblockchaininfo')
        assert source['pruned'] and source['pruneheight']>0,source
        old=knots('getblockhash',1)
        try:knots('getblock',old,0)
        except RuntimeError:pass
        else:raise AssertionError('Old block was not actually pruned')
        checks.append('Source has genuinely pruned old blocks while retaining its validated UTXO set')
        # Sign an older-than-pruning-floor coin, but do not spend it yet.
        coin=knots('listunspent',550)[0]
        raw=knots('createrawtransaction',[{'txid':coin['txid'],'vout':coin['vout']}],{address:round(float(coin['amount'])-.0001,8)})
        signed=knots('signrawtransactionwithwallet',raw,[],'ALL|UNIFIED')
        assert signed['complete']
        settings=Settings(backend='existing',network='regtest',existing_datadir=str(k),existing_rpc_port=krpc)
        settings_file=base/'source-settings.json';save_settings(settings_file,settings)
        if a.gui:
            dialog=MigrationDialog(settings,base/'gui-state')
            dialog.destination.setText(str(base/'destination'));dialog.p2p.setValue(kp2p)
            dialog.show();app.processEvents();dialog.check_preflight()
            wait(lambda:not dialog.busy,'GUI preflight')
            assert dialog.start.isEnabled(),dialog.logs.toPlainText()
            dialog.start_migration();dialog.close()
            assert dialog.busy and dialog.isVisible(),'Running export window must remain open'
            wait(lambda:not dialog.busy,'GUI migration',240)
            assert dialog.completed_path is not None,dialog.logs.toPlainText()
            dialog.use_profile();assert dialog.result_settings.backend=='managed'
            dialog.cleanup()
            checks.append('GUI preflight, transfer action, close protection, and migrated profile selection work')
        else:
            result=subprocess.run([sys.executable,str(ROOT/'scripts/migrate-knots.py'),'--settings',str(settings_file),
                '--destination-root',str(base/'destination'),'--p2p-port',str(kp2p)],text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=240)
            print(result.stdout,flush=True)
            assert result.returncode==0,'Migration command failed'
        profile=base/'destination/regtest';complete=json.loads((profile/'migration/complete.json').read_text())
        assert complete['complete'] and complete['base_height']==602
        checks.append('Streaming snapshot, independent stored-UTXO commitment, full headers, and retained undo/replay validate')
        assert knots('getbestblockhash')==source['bestblockhash']
        knots('stop');nodes[0].wait(timeout=30)
        xport,p2p=port(),port();config=profile/'xbtd.conf'
        auth=dict(line.split('=',1) for line in config.read_text().splitlines())
        def xbtd(method,*params):
            ctx=ssl.create_default_context(cafile=str(profile/'rpc.cert'))
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPSHandler(context=ctx))
            request=urllib.request.Request(f'https://127.0.0.1:{xport}',data=json.dumps({'jsonrpc':'1.0','id':1,'method':method,'params':list(params)}).encode(),
                headers={'Authorization':'Basic '+base64.b64encode((auth['rpcuser']+':'+auth['rpcpass']).encode()).decode()})
            with opener.open(request,timeout=10) as reply:r=json.load(reply)
            if r['error']:raise RuntimeError(method+': '+str(r['error']))
            return r['result']
        xargs=[str(ROOT/'bin/xbtd'),'--regtest','--blake2bheight=20','--blake2bheadline=xbtd isolated compatibility test',
            '--rdtsexpiry=1819756800',f'--configfile={config}',f'--datadir={profile}/data',f'--logdir={profile}/logs',
            f'--rpccert={profile}/rpc.cert',f'--rpckey={profile}/rpc.key',f'--rpclisten=127.0.0.1:{xport}',
            f'--listen=127.0.0.1:{p2p}','--nodnsseed','--prune=1536','--utxocachemaxsize=64',f'--miningaddr={address}']
        logs.append((base/'xbtd.log').open('w'));nodes.append(subprocess.Popen(xargs,stdout=logs[1],stderr=subprocess.STDOUT))
        wait(lambda:xbtd('getblockcount')==602,'independent imported node startup')
        assert xbtd('getbestblockhash')==source['bestblockhash']
        checks.append('Pruned xbtd starts at imported height with source Knots stopped and no IBD')
        network_info=xbtd('getnetworkinfo')
        assert network_info['subversion'].startswith('/xbtd:') and 'btcwire' not in network_info['subversion']
        # Observe the actual version message received by an inbound peer.
        magic=bytes.fromhex('fabfb5da')
        def message(command,payload):
            checksum=hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
            return magic+command.encode().ljust(12,b'\x00')+struct.pack('<I',len(payload))+checksum+payload
        def receive(connection,n):
            value=b''
            while len(value)<n:
                chunk=connection.recv(n-len(value))
                if not chunk:raise RuntimeError('P2P connection closed')
                value+=chunk
            return value
        with socket.create_connection(('127.0.0.1',p2p),timeout=10) as connection:
            services=(1<<28)|8
            addr=struct.pack('<Q',services)+b'\x00'*10+b'\xff\xff'+socket.inet_aton('127.0.0.1')+struct.pack('>H',p2p)
            ua=b'/migration-test:1/'
            payload=struct.pack('<iQq',70016,services,int(time.time()))+addr+addr+struct.pack('<Q',secrets.randbits(64))+bytes([len(ua)])+ua+struct.pack('<iB',602,0)
            connection.sendall(message('version',payload))
            header=receive(connection,24);body=receive(connection,struct.unpack('<I',header[16:20])[0])
            assert header[4:16].rstrip(b'\x00')==b'version'
            length=body[80];advertised=body[81:81+length].decode()
            assert advertised==network_info['subversion'],advertised
            connection.sendall(message('verack',b''))
        checks.append('Inbound peers and getnetworkinfo see the same /xbtd:.../ identity')

        spend=xbtd('sendrawtransaction',signed['hex'])
        xbtd('generate',1)
        assert xbtd('getblockcount')==603
        assert xbtd('getrawmempool')==[]
        checks.append('Independent xbtd validates and mines a unified spend of an output older than the source pruning floor')
        tip=xbtd('getbestblockhash');xbtd('invalidateblock',tip);assert xbtd('getblockcount')==602
        xbtd('reconsiderblock',tip);assert xbtd('getblockcount')==603
        imported_tip=source['bestblockhash'];xbtd('invalidateblock',imported_tip);assert xbtd('getblockcount')==601
        xbtd('reconsiderblock',imported_tip);assert xbtd('getblockcount')==603
        checks.append('Reorgs work across imported blocks using converted source undo data')
        # Cross-check the independently mined block with the original pruned
        # implementation, and inspect the real remote peer's user-agent view.
        nodes[0]=subprocess.Popen(args,stdout=logs[0],stderr=subprocess.STDOUT)
        wait(lambda:knots('getblockchaininfo'),'source restart for differential validation')
        xbtd('addnode',f'127.0.0.1:{kp2p}','onetry')
        wait(lambda:any(p['subver']==network_info['subversion'] for p in knots('getpeerinfo')),'Knots observing xbtd identity')
        assert xbtd('getconnectioncount')>=1
        assert knots('submitblock',xbtd('getblock',tip,0)) in (None,'duplicate')
        assert knots('getbestblockhash')==tip
        checks.append('A real pruned Knots peer sees /xbtd:.../ and validates the independently advanced block')

        floor=complete['reorg_floor'];floor_hash=xbtd('getblockhash',floor)
        try:xbtd('invalidateblock',floor_hash)
        except RuntimeError as error:assert 'migration undo floor' in str(error)
        else:raise AssertionError('Reorg floor was not enforced')
        assert xbtd('getbestblockhash')==tip
        xbtd('stop');nodes[1].wait(timeout=30)
        nodes[1]=subprocess.Popen(xargs,stdout=logs[1],stderr=subprocess.STDOUT)
        wait(lambda:xbtd('getblockcount')==603,'imported node persisted restart')
        assert xbtd('getbestblockhash')==tip
        checks.append('Migration provenance/reorg floor and independently advanced chain survive restart')
        xbtd('stop');nodes[1].wait(timeout=30)
        verify_file=base/'verified-current-state.json'
        verify=subprocess.run([str(ROOT/'bin/xbtd-migrate'),'verify','--network','regtest','--db',str(profile/'data/regtest/blocks_ffldb'),'--report',str(verify_file)],capture_output=True,text=True,timeout=60)
        assert verify.returncode==0,verify.stderr
        converted=json.loads(verify_file.read_text())
        reference=knots('gettxoutsetinfo','hash_serialized_3')
        assert converted['current_utxo_hash']==reference['hash_serialized_3'],(converted,reference)
        assert converted['coins']==reference['txouts']
        checks.append('After independent spending/reorgs, the stored xbtd UTXO commitment still exactly matches Knots')

        report={'network':'isolated regtest','mainnetFundsUsed':False,'sourceActuallyPruned':True,'checks':checks,'importHeight':602}
        (ROOT/'docs/compatibility/migration-result.json').write_text(json.dumps(report,indent=2)+'\n')
        for check in checks:print('PASS: '+check,flush=True)
    except Exception:
        for log in logs:log.flush()
        for file in ('knots.log','xbtd.log'):
            if (base/file).exists():print((base/file).read_text()[-6000:])
        raise
    finally:
        for node in nodes:
            if node.poll() is None:
                node.terminate()
                try:node.wait(timeout=30)
                except subprocess.TimeoutExpired:node.kill();node.wait(timeout=10)
        for log in logs:log.close()
        if temporary:temporary.cleanup()
if __name__=='__main__':main()
