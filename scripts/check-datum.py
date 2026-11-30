#!/usr/bin/env python3
"""Isolated real-DATUM/TLS/Stratum integration; no pool or real miner is used."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'gui'))
from core import Settings,prepare_profile,node_arguments,LocalRPC

def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));return sock.getsockname()[1]

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--datum',type=Path,default=ROOT.parent/'build/datum-xbtd-tls/build/datum_gateway')
    parser.add_argument('--xbtd',type=Path,default=ROOT/'bin/xbtd')
    parser.add_argument('--report',type=Path,default=ROOT/'docs/compatibility/datum-result.json')
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='xbtd-datum-') as folder:
        base=Path(folder)
        settings=Settings(data_root=str(base/'profiles'),p2p_port=port(),rpc_port=port(),cache_mib=64,dns_seed=False)
        profile,user,password=prepare_profile(settings)
        rpc=LocalRPC(settings,user,password)
        node_log=(base/'node.log').open('w');datum_log=(base/'datum.log').open('w')
        processes=[]
        def wait(fn,label,timeout=45):
            end=time.monotonic()+timeout
            while time.monotonic()<end:
                try:
                    value=fn()
                    if value:return value
                except Exception:pass
                time.sleep(.1)
            raise RuntimeError('Timed out: '+label)
        try:
            node=subprocess.Popen([str(args.xbtd.resolve()),*node_arguments(settings),'--miningaddr=mipcBbFg9gMiCh81Kj8tqqdgoZub1ZJRfn'],stdout=node_log,stderr=subprocess.STDOUT);processes.append(node)
            wait(lambda:rpc.call('getblockchaininfo'),'xbtd TLS startup')
            rpc.call('generate',125)
            template=rpc.call('getblocktemplate',{'rules':['segwit','blake2b']})
            assert '!blake2b' in template['rules'] and template['height']==126
            stratum=port()
            config={'bitcoind':{'rpcurl':f'https://127.0.0.1:{settings.rpc_port}','rpcuser':user,'rpcpassword':password,'notify_fallback':True},
                'stratum':{'listen_addr':'127.0.0.1','listen_port':stratum,'max_threads':1,'max_clients':4},
                'mining':{'pool_address':'1BoatSLRHtKNngkdXEeobR76b53LETtpyT','pow_algorithm':'auto'},
                'api':{'listen_port':0},'datum':{'pool_host':'','pooled_mining_only':False},
                'logger':{'log_to_console':True,'log_to_file':False,'log_level_console':2}}
            path=base/'datum.json';path.write_text(json.dumps(config));path.chmod(0o600)
            env=dict(os.environ,DATUM_RPC_CA_FILE=str(profile/'rpc.cert'))
            gateway=subprocess.Popen([str(args.datum.resolve()),'-c',str(path)],env=env,stdout=datum_log,stderr=subprocess.STDOUT);processes.append(gateway)
            def connect():
                return socket.create_connection(('127.0.0.1',stratum),timeout=2)
            with wait(connect,'DATUM Stratum startup') as sock:
                sock.settimeout(30)
                stream=sock.makefile('rwb',buffering=0)
                def send(obj):stream.write((json.dumps(obj)+'\n').encode())
                send({'id':1,'method':'mining.subscribe','params':['xbtd-test']})
                send({'id':2,'method':'mining.authorize','params':['integration.worker','x']})
                job=None;authorized=False;subscribed=False
                for _ in range(20):
                    line=stream.readline()
                    if not line:raise RuntimeError('DATUM closed the Stratum connection')
                    message=json.loads(line)
                    if message.get('id')==1:subscribed=bool(message.get('result'))
                    if message.get('id')==2:authorized=message.get('result') is True
                    if message.get('method')=='mining.notify':job=message['params']
                    if job and authorized and subscribed:break
                assert job and subscribed and authorized
                assert len(bytes.fromhex(job[2]))==39 and job[3]=='' and job[4]==[],job
                send({'id':3,'method':'mining.submit','params':['integration.worker',job[0],'00'*8,job[7],'00'*8]})
                for _ in range(20):
                    message=json.loads(stream.readline())
                    if message.get('id')==3:
                        assert message.get('error') or message.get('result') is False
                        break
                else:raise RuntimeError('Missing invalid-share response')
            assert rpc.call('getblockcount')==125
            checks=['Real DATUM accepts xbtd BLAKE2b templates over verified TLS',
                    'Real Stratum subscription and authorization receive a 39-byte BLAKE2b work commitment',
                    'Invalid test share is rejected and creates no block or payment']
            report={'network':'isolated regtest','checks':checks,'realProofOfWorkShareTested':False,'externalPoolConnected':False}
            args.report.write_text(json.dumps(report,indent=2)+'\n')
            for check in checks:print('PASS: '+check)
        except Exception:
            datum_log.flush();node_log.flush()
            print((base/'datum.log').read_text()[-7000:]);print((base/'node.log').read_text()[-2500:])
            raise
        finally:
            for process in reversed(processes):
                if process.poll() is None:
                    process.terminate()
                    try:process.wait(timeout=30)
                    except subprocess.TimeoutExpired:process.kill();process.wait()
            datum_log.close();node_log.close()
if __name__=='__main__':main()
