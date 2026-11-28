#!/usr/bin/env python3
"""Guarded local DATUM handover after validated Knots→xbtd migration.

All runtime files remain in --state. The original DATUM config is never edited.
A failed cutover restores the original gateway command and leaves Knots running.
"""
import argparse
from dataclasses import replace
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import urllib.request
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'gui'))
from core import LocalRPC,ReadOnlyKnotsRPC,load_settings,node_arguments,prepare_profile,save_settings,XBT_CHECKPOINT_HEIGHT,XBT_CHECKPOINT_HASH


def private_json(path,value):
    temp=path.with_suffix('.tmp')
    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'w') as stream:json.dump(value,stream,indent=2);stream.write('\n')
    os.replace(temp,path)


def probe_job(port,timeout=10):
    with socket.create_connection(('127.0.0.1',port),timeout=timeout) as sock:
        sock.settimeout(timeout)
        stream=sock.makefile('rwb',buffering=0)
        stream.write(b'{"id":1,"method":"mining.subscribe","params":["xbtd-health"]}\n')
        stream.write(b'{"id":2,"method":"mining.authorize","params":["xbtd-health","x"]}\n')
        authorized=False;subscribed=False;job=None
        for _ in range(25):
            line=stream.readline()
            if not line:raise RuntimeError('Stratum closed before a valid job')
            message=json.loads(line)
            if message.get('id')==1:subscribed=bool(message.get('result'))
            if message.get('id')==2:authorized=message.get('result') is True
            if message.get('method')=='mining.notify':job=message['params']
            if authorized and subscribed and job:
                if len(bytes.fromhex(job[2]))!=39 or job[4]!=[]:raise RuntimeError('Not a BLAKE2b work commitment')
                return True
        raise RuntimeError('No usable Stratum job')


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--migration-root',type=Path,required=True)
    parser.add_argument('--source-settings',type=Path,required=True)
    parser.add_argument('--datum-source-config',type=Path,required=True)
    parser.add_argument('--old-pid',type=int,required=True)
    parser.add_argument('--state',type=Path,required=True)
    parser.add_argument('--datum',type=Path,default=ROOT.parent/'build/datum-xbtd-tls/build/datum_gateway')
    parser.add_argument('--migration-pid',type=int,required=True)
    args=parser.parse_args()
    def interrupted(signum,frame):raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupted)
    args.state.mkdir(parents=True,exist_ok=True,mode=0o700);args.state.chmod(0o700)
    lock=(args.state/'handover.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    def status(stage,**details):
        private_json(args.state/'status.json',{'stage':stage,'updated_at':time.strftime('%Y-%m-%d %H:%M:%S %Z'),**details})
        print(stage,flush=True)
    def identity(pid):
        path=Path('/proc')/str(pid)
        return (str((path/'exe').resolve(strict=True)),(path/'cmdline').read_bytes().split(b'\0')[:-1],str((path/'cwd').resolve(strict=True)),(path/'stat').read_text().split()[21])
    old_exe,old_argv,old_cwd,old_started=identity(args.old_pid)
    old_argv=[v.decode() for v in old_argv]
    if Path(old_exe).name!='datum_gateway' or old_argv[1:]!=['-c',str(args.datum_source_config)]:
        raise ValueError('Original DATUM process does not match the selected config')
    original_bytes=args.datum_source_config.read_bytes()
    original=json.loads(original_bytes)
    config_hash=hashlib.sha256(original_bytes).hexdigest()
    private_json(args.state/'original-config.json',original)
    private_json(args.state/'rollback.json',{'argv':old_argv,'cwd':old_cwd,'pid':args.old_pid,'start':old_started,'config_sha256':config_hash})
    profile=args.migration_root/'mainnet';work=profile/'migration'
    handles=[];node=None;gateway=None;canary=None;old_stopped=False
    def launch(argv,name,env=None,cwd=ROOT):
        log=(args.state/(name+'.log')).open('ab');handles.append(log)
        child=subprocess.Popen(argv,cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        return child
    def wait(fn,label,timeout=120):
        end=time.monotonic()+timeout;last=None
        while time.monotonic()<end:
            try:
                value=fn()
                if value:return value
            except Exception as error:last=type(error).__name__
            time.sleep(2)
        raise RuntimeError('Timed out: '+label+(' ('+last+')' if last else ''))
    def stop(child):
        if child and child.poll() is None:
            child.terminate()
            try:child.wait(timeout=30)
            except subprocess.TimeoutExpired:raise RuntimeError('Child failed to shut down cleanly')
    try:
        status('waiting-for-validated-migration',current_mining='original Knots/DATUM remains running')
        while not ((work/'complete.json').is_file() and (work/'managed-settings.json').is_file()):
            if (work/'failure.json').exists():raise RuntimeError('Migration failed; original mining remains active')
            try:os.kill(args.migration_pid,0)
            except ProcessLookupError:raise RuntimeError('Migration stopped before completion')
            time.sleep(20)
        settings=load_settings(work/'managed-settings.json')
        if settings.network!='mainnet' or settings.backend!='managed' or settings.prune_mib==0:raise RuntimeError('Expected a pruned mainnet profile')
        # Explicit local source peer ensures catch-up while keeping normal discovery.
        settings=replace(settings,peers='127.0.0.1:8333',connect_only=False)
        save_settings(args.state/'node-settings.json',settings)
        _,user,password=prepare_profile(settings)
        rpc=LocalRPC(settings,user,password)
        source=ReadOnlyKnotsRPC(load_settings(args.source_settings))
        status('starting-imported-xbtd')
        node=launch([str(ROOT/'bin/xbtd'),*node_arguments(settings)],'xbtd')
        private_json(args.state/'processes.json',{'xbtd_pid':node.pid})
        def ready():
            if node.poll() is not None:raise RuntimeError('xbtd exited')
            info=rpc.call('getblockchaininfo');remote=source.call('getblockchaininfo')
            if info.get('initialblockdownload',True) or info.get('blocks',0)!=remote['blocks']:return False
            if info['bestblockhash']!=remote['bestblockhash']:return False
            if rpc.call('getblockhash',XBT_CHECKPOINT_HEIGHT)!=XBT_CHECKPOINT_HASH:raise RuntimeError('Wrong XBT checkpoint')
            if not rpc.call('getnetworkinfo')['subversion'].startswith('/xbtd:'):raise RuntimeError('Wrong node identity')
            template=rpc.call('getblocktemplate',{'rules':['segwit','blake2b']})
            return template['height']==info['blocks']+1 and '!blake2b' in template['rules'] and len(bytes.fromhex(template['default_witness_commitment']))==38
        wait(ready,'validated node catch-up and template',1800)
        config=json.loads(json.dumps(original))
        config['bitcoind']={**config.get('bitcoind',{}),'rpcurl':f'https://127.0.0.1:{settings.rpc_port}','rpcuser':user,'rpcpassword':password,'notify_fallback':True}
        config['bitcoind'].pop('rpccookiefile',None)
        # Preserve pool configuration and payout; never silently change solo/pool policy.
        env=dict(os.environ,DATUM_RPC_CA_FILE=str(profile/'rpc.cert'))
        with socket.socket() as s:s.bind(('127.0.0.1',24334));canary_port=s.getsockname()[1]
        with socket.socket() as s:s.bind(('127.0.0.1',7252));canary_api=s.getsockname()[1]
        canary_config=json.loads(json.dumps(config))
        canary_config['stratum']={**canary_config.get('stratum',{}),'listen_addr':'127.0.0.1','listen_port':canary_port}
        canary_config['api']={**canary_config.get('api',{}),'listen_addr':'127.0.0.1','listen_port':canary_api,'modify_conf':False}
        private_json(args.state/'canary.json',canary_config)
        status('testing-canary-datum',current_mining='original Knots/DATUM remains running',stratum_port=canary_port,dashboard_port=canary_api)
        canary=launch([str(args.datum),'-c',str(args.state/'canary.json')],'canary',env)
        def healthy(port,api,child):
            if child.poll() is not None:raise RuntimeError('DATUM exited')
            probe_job(port)
            if config.get('datum',{}).get('pool_host'):
                opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(f'http://127.0.0.1:{api}/',timeout=5) as response:page=response.read(2*1024*1024).decode()
                if 'Connected and Ready' not in page:return False
            return True
        wait(lambda:healthy(canary_port,canary_api,canary),'fresh work and active pool',600)
        stop(canary);canary=None
        # Recheck immutable process/config identity immediately before the handover.
        if identity(args.old_pid)!=(old_exe,[v.encode() for v in old_argv],old_cwd,old_started):raise RuntimeError('Original gateway changed during preparation')
        if hashlib.sha256(args.datum_source_config.read_bytes()).hexdigest()!=config_hash:raise RuntimeError('Original DATUM config changed during preparation')
        if not ready():raise RuntimeError('xbtd lost synchronization before cutover')
        private_json(args.state/'datum-xbtd.json',config)
        status('switching-datum',pool_and_payout='preserved',stratum_port=config['stratum']['listen_port'])
        os.kill(args.old_pid,signal.SIGTERM);old_stopped=True
        def old_gone():
            try:os.kill(args.old_pid,0);return False
            except ProcessLookupError:return True
        wait(old_gone,'original DATUM clean shutdown',30)
        gateway=launch([str(args.datum),'-c',str(args.state/'datum-xbtd.json')],'datum',env)
        wait(lambda:healthy(config['stratum']['listen_port'],config['api']['listen_port'],gateway),'production work and pool connection',180)
        private_json(args.state/'processes.json',{'xbtd_pid':node.pid,'datum_pid':gateway.pid})
        status('active',node='xbtd',rpc_port=settings.rpc_port,stratum_port=config['stratum']['listen_port'],dashboard_port=config['api']['listen_port'],proof_of_work='Check actual miner shares on DATUM dashboard; health probes do not submit valid shares.')
        # Keep supervising both children. A failure restores original gateway.
        while True:
            time.sleep(15)
            if node.poll() is not None or gateway.poll() is not None:raise RuntimeError('Mining process exited after handover')
    except BaseException as error:
        stop(canary);stop(gateway)
        if old_stopped:
            rollback=launch(old_argv,'rollback',cwd=old_cwd)
            status('rolled-back-to-knots',reason=str(error),datum_pid=rollback.pid)
        else:status('failed-before-cutover',reason=str(error),current_mining='original DATUM unchanged')
        stop(node)
        if isinstance(error,(KeyboardInterrupt,SystemExit)):return
        raise
    finally:
        for handle in handles:handle.close()
if __name__=='__main__':main()
