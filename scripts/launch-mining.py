#!/usr/bin/env python3
"""Launch the saved xbtd/DATUM mining setup without duplicate processes."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import webbrowser
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'gui'))
from core import load_settings,read_credentials,LocalRPC,node_arguments,XBT_CHECKPOINT_HASH,XBT_CHECKPOINT_HEIGHT


def matching_process(executable,required):
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():continue
        try:
            if (proc/'exe').resolve()!=executable.resolve():continue
            argv=(proc/'cmdline').read_bytes().split(b'\0')[:-1]
            args=[v.decode() for v in argv]
            if all(v in args for v in required):return int(proc.name)
        except (OSError,UnicodeError):continue
    return None


def busy(port):
    with socket.socket() as sock:
        sock.settimeout(.5)
        return sock.connect_ex(('127.0.0.1',port))==0


def launch(component,state):
    settings=load_settings(state/'node-settings.json')
    if settings.backend!='managed' or settings.network!='mainnet' or not settings.prune_mib:
        raise ValueError('Expected the saved pruned mainnet mining profile.')
    report=settings.profile/'migration/complete.json'
    if not json.loads(report.read_text()).get('complete'):raise ValueError('Migration is not complete.')
    lock=(state/'launcher.lock').open('a')
    fcntl.flock(lock,fcntl.LOCK_EX)
    user,password=read_credentials(settings.profile/'xbtd.conf')
    rpc=LocalRPC(settings,user,password)
    exe=ROOT/'bin/xbtd'
    pid=matching_process(exe,[f'--configfile={settings.profile}/xbtd.conf'])
    def verify():
        info=rpc.call('getblockchaininfo')
        if not rpc.call('getnetworkinfo')['subversion'].startswith('/xbtd:'):raise ValueError('RPC is not xbtd.')
        if rpc.call('getblockhash',XBT_CHECKPOINT_HEIGHT)!=XBT_CHECKPOINT_HASH:raise ValueError('Wrong XBT checkpoint.')
        return info
    try:info=verify()
    except Exception:
        if pid is None:
            if busy(settings.rpc_port) or busy(settings.p2p_port):raise ValueError('A different process occupies the saved node ports. Nothing was stopped.')
            with (state/'launcher-xbtd.log').open('ab') as log:
                child=subprocess.Popen([str(exe),*node_arguments(settings)],cwd=ROOT,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
            pid=child.pid
            print(f'Started xbtd (PID {pid}). Loading the saved chain...',flush=True)
        else:print(f'xbtd is already starting (PID {pid}); waiting for RPC...',flush=True)
        end=time.monotonic()+180
        while True:
            try:info=verify();break
            except Exception:
                if time.monotonic()>end:raise RuntimeError('xbtd is not ready yet. See launcher-xbtd.log; no duplicate was started.')
                time.sleep(2)
    print(f"xbtd is running: height {info['blocks']}, RPC {settings.rpc_port}, pruned {info['pruned']}.")
    print('Data:',settings.profile)
    if component=='node':return
    config_file=state/'datum-xbtd.json'
    config=json.loads(config_file.read_text())
    if config['bitcoind']['rpcurl']!=f'https://127.0.0.1:{settings.rpc_port}':raise ValueError('DATUM is not configured for this xbtd RPC.')
    if config['bitcoind'].get('rpcuser')!=user or config['bitcoind'].get('rpcpassword')!=password:raise ValueError('Saved DATUM credentials differ from this node.')
    datum=ROOT.parent/'build/datum-xbtd-tls/build/datum_gateway'
    port=config['stratum']['listen_port'];dashboard=config['api']['listen_port']
    pid=matching_process(datum,['-c',str(config_file)])
    if pid is None:
        if busy(port) or busy(dashboard):raise ValueError('Another gateway occupies the miner/dashboard port. Nothing was stopped.')
        end=time.monotonic()+180
        while rpc.call('getblockchaininfo').get('initialblockdownload',True):
            if time.monotonic()>end:raise RuntimeError('Node is still syncing. Retry DATUM after it catches up.')
            time.sleep(2)
        env=dict(os.environ,DATUM_RPC_CA_FILE=str(settings.profile/'rpc.cert'))
        with (state/'launcher-datum.log').open('ab') as log:
            child=subprocess.Popen([str(datum),'-c',str(config_file)],cwd=ROOT,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        pid=child.pid
        print(f'Started DATUM (PID {pid}).',flush=True)
    else:print(f'DATUM is already running (PID {pid}).')
    print(f'Miner port: {port}. Dashboard: http://127.0.0.1:{dashboard}/')
    print('Pool and payout settings are preserved. Check accepted shares on the dashboard.')
    return dashboard


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--component',choices=['node','datum'],default='datum')
    parser.add_argument('--state',type=Path,default=ROOT.parent/'build/xbtd-datum-retry')
    parser.add_argument('--desktop',action='store_true')
    args=parser.parse_args()
    failed=False
    try:
        dashboard=launch(args.component,args.state.resolve())
        if args.desktop and dashboard:webbrowser.open(f'http://127.0.0.1:{dashboard}/')
        print('\nClosing this terminal leaves the node and DATUM running.')
    except Exception as error:
        failed=True;print('Could not launch:',str(error),file=sys.stderr)
    if args.desktop and sys.stdin.isatty():input('\nPress Enter to close this status window...')
    if failed:sys.exit(1)
if __name__=='__main__':main()
