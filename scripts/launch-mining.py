#!/usr/bin/env python3
"""Launch the saved xbtd/DATUM mining setup without duplicate processes."""
import argparse
import fcntl
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import time
import webbrowser
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'gui'))
from core import load_settings,prepare_profile,read_credentials,LocalRPC,node_arguments,XBT_CHECKPOINT_HASH,XBT_CHECKPOINT_HEIGHT
from datum_status import DatumStatus,read_config,update_config,write_config

SAVED_MINING_STATE=ROOT.parent/'build/xbtd-datum-retry'
ARCHIVE_STATE=ROOT.parent/'build/xbtd-archive'
ARCHIVE_DATUM_SERVICE='xbtd-archive-datum.service'


def matching_process(executable,required):
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():continue
        try:
            image = os.readlink(proc/'exe')
            target = str(executable.resolve())
            if image not in (target, target + ' (deleted)'):continue
            argv=(proc/'cmdline').read_bytes().split(b'\0')[:-1]
            args=[v.decode() for v in argv]
            if all(v in args for v in required):return int(proc.name)
        except (OSError,UnicodeError):continue
    return None


def busy(port):
    with socket.socket() as sock:
        sock.settimeout(.5)
        return sock.connect_ex(('127.0.0.1',port))==0


def open_dashboard(port):
    url = f'http://127.0.0.1:{port}/'
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        connection = HTTPConnection('127.0.0.1', port, timeout=2)
        try:
            connection.request('GET', '/')
            if connection.getresponse().status == 200:
                break
        except (OSError, HTTPException):
            pass
        finally:
            connection.close()
        time.sleep(.5)
    else:
        raise RuntimeError(f'DATUM dashboard did not respond at {url}. See launcher-datum.log.')
    if not webbrowser.open(url):
        raise RuntimeError(f'Could not open the browser. Open {url} in your browser.')


def launch(component,state,restart=False,datum_config=None,settings_file=None,datum_action='start'):
    settings=load_settings(settings_file or state/'node-settings.json')
    archive = state == ARCHIVE_STATE
    if settings.backend != 'managed' or settings.network != 'mainnet':
        raise ValueError('Expected a managed XBT mainnet profile.')
    if (archive and settings.prune_mib) or (state == SAVED_MINING_STATE and not settings.prune_mib):
        raise ValueError('The saved profile has unexpected pruning settings.')
    if archive and component == 'node':
        action = 'restart' if restart else 'start'
        subprocess.run(['systemctl', '--user', action, 'xbtd-archive.service'], check=True)
        return
    saved_mining=state == SAVED_MINING_STATE
    if saved_mining:
        report=settings.profile/'migration/complete.json'
        if not json.loads(report.read_text()).get('complete'):raise ValueError('Migration is not complete.')
    lock=(state/'launcher.lock').open('a')
    fcntl.flock(lock,fcntl.LOCK_EX)
    config_file=state/'datum-xbtd.json'
    gateways=(ROOT/'bin/datum_gateway',
              ROOT.parent/'build/datum-xbtd-miners/build/datum_gateway',
              ROOT.parent/'build/datum-xbtd-tls/build/datum_gateway')
    datum=next((path for path in gateways if path.is_file()),gateways[0])
    required=['-c',str(config_file)]
    gateway_pid=next((pid for path in gateways if (pid:=matching_process(path,required))),None)
    if datum_action=='stop':
        if archive:
            subprocess.run(['systemctl', '--user', 'stop', ARCHIVE_DATUM_SERVICE], check=True)
            print('DATUM stopped.')
            return
        if gateway_pid is None:
            print('DATUM is stopped.')
            return
        with_fd=os.pidfd_open(gateway_pid)
        try:
            if not any(matching_process(path,required)==gateway_pid for path in gateways):
                raise RuntimeError('The DATUM process changed before shutdown.')
            signal.pidfd_send_signal(with_fd,signal.SIGTERM)
            poller=select.poll()
            poller.register(with_fd,select.POLLIN)
            if not poller.poll(15000):
                raise RuntimeError('DATUM is still shutting down.')
        finally:
            os.close(with_fd)
        print('DATUM stopped.')
        return
    if datum_action=='save':
        if gateway_pid is not None or (archive and subprocess.run(
                ['systemctl', '--user', 'is-active', '--quiet', ARCHIVE_DATUM_SERVICE]).returncode == 0):
            raise ValueError('Stop DATUM before saving changes. Miners can reconnect after you start it again.')
        values=json.load(sys.stdin)
        config=read_config(config_file)
        if archive:
            user, password = read_credentials(settings.profile/'xbtd.conf')
        else:
            _, user, password = prepare_profile(settings)
        write_config(config_file,update_config(config,values,settings.rpc_port,user,password))
        print('DATUM settings saved.')
        return
    user,password=read_credentials(settings.profile/'xbtd.conf')
    rpc=LocalRPC(settings,user,password)
    exe=ROOT/'bin/xbtd'
    pid=matching_process(exe,[f'--configfile={settings.profile}/xbtd.conf'])
    def verify():
        info=rpc.call('getblockchaininfo')
        if not rpc.call('getnetworkinfo')['subversion'].startswith('/xbtd:'):raise ValueError('RPC is not xbtd.')
        if rpc.call('getblockhash',XBT_CHECKPOINT_HEIGHT)!=XBT_CHECKPOINT_HASH:raise ValueError('Wrong XBT checkpoint.')
        return info
    if restart:
        if pid is None:
            raise RuntimeError('Could not identify the saved mining node to restart.')
        with_pid = os.pidfd_open(pid)
        try:
            verify()
            if matching_process(exe, [f'--configfile={settings.profile}/xbtd.conf']) != pid:
                raise RuntimeError('The mining process changed before restart.')
            poller = select.poll()
            poller.register(with_pid, select.POLLIN)
            signal.pidfd_send_signal(with_pid, signal.SIGTERM)
            if not poller.poll(180_000):
                raise RuntimeError('The mining node is still shutting down.')
        finally:
            os.close(with_pid)
        pid = None
    try:info=verify()
    except Exception:
        if not saved_mining:
            raise RuntimeError('Start the node in xbtd Desktop and wait for RPC before starting DATUM.')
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
    if datum_config is not None and config_file.exists():
        raise ValueError('This profile already has a DATUM configuration.')
    config=json.loads((datum_config or config_file).read_text())
    if datum_config is not None:
        config['bitcoind'].update(rpcurl=f'https://127.0.0.1:{settings.rpc_port}',
                                 rpcuser=user,rpcpassword=password)
        config['bitcoind'].pop('rpccookiefile',None)
    if config['bitcoind']['rpcurl']!=f'https://127.0.0.1:{settings.rpc_port}':raise ValueError('DATUM is not configured for this xbtd RPC.')
    if config['bitcoind'].get('rpcuser')!=user or config['bitcoind'].get('rpcpassword')!=password:raise ValueError('Saved DATUM credentials differ from this node.')
    port=config['stratum']['listen_port'];dashboard=config['api']['listen_port']
    if any(type(value) is not int or not 1 <= value <= 65535 for value in (port,dashboard)):
        raise ValueError('DATUM needs valid Stratum and dashboard ports.')
    pid=gateway_pid
    if pid is None:
        if not datum.is_file():
            raise ValueError('DATUM gateway binary is missing. Install the xbtd Desktop package.')
        if busy(port) or busy(dashboard):raise ValueError('Another gateway occupies the miner/dashboard port. Nothing was stopped.')
        end=time.monotonic()+180
        while rpc.call('getblockchaininfo').get('initialblockdownload',True):
            if time.monotonic()>end:raise RuntimeError('Node is still syncing. Retry DATUM after it catches up.')
            time.sleep(2)
        rpc.call('getblocktemplate',{'rules':['segwit','blake2b']})
        if not rpc.call('validateaddress',config['mining']['pool_address']).get('isvalid'):
            raise ValueError('DATUM payout address is invalid for this node.')
        if datum_config is not None:
            write_config(config_file,config)
        if archive:
            subprocess.run(['systemctl', '--user', 'start', ARCHIVE_DATUM_SERVICE], check=True)
            print('Started archival DATUM service.', flush=True)
        else:
            env=dict(os.environ,DATUM_RPC_CA_FILE=str(settings.profile/'rpc.cert'))
            with (state/'launcher-datum.log').open('ab') as log:
                child=subprocess.Popen([str(datum),'-c',str(config_file)],cwd=ROOT,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
            pid=child.pid
            print(f'Started DATUM (PID {pid}).',flush=True)
    else:print(f'DATUM is already running (PID {pid}).')
    status=DatumStatus(config_file,settings.rpc_port)
    end=time.monotonic()+20
    while True:
        try:
            status.snapshot()
            break
        except (OSError, HTTPException, ValueError) as error:
            if time.monotonic()>end:
                raise RuntimeError('DATUM dashboard did not respond. See launcher-datum.log.') from error
            time.sleep(.5)
    print(f'Miner port: {port}. Dashboard: http://127.0.0.1:{dashboard}/')
    print('Pool and payout settings are preserved. Check accepted shares on the dashboard.')
    return dashboard


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--component',choices=['node','datum'],default='datum')
    parser.add_argument('--state', type=Path)
    parser.add_argument('--settings-file',type=Path)
    parser.add_argument('--datum-action',choices=['start','stop','save'],default='start')
    parser.add_argument('--restart', action='store_true', help='Gracefully restart the saved xbtd node')
    parser.add_argument('--desktop',action='store_true')
    parser.add_argument('--datum-config',type=Path,help='Import an existing DATUM JSON configuration')
    args=parser.parse_args()
    failed=False
    try:
        state = (args.state or (ARCHIVE_STATE if (ARCHIVE_STATE/'datum-xbtd.json').is_file()
                               else SAVED_MINING_STATE)).resolve()
        dashboard=launch(args.component,state,args.restart,args.datum_config,args.settings_file,args.datum_action)
        if args.desktop:
            if dashboard:
                open_dashboard(dashboard)
            else:
                with (state/'launcher-gui.log').open('ab') as log:
                    profile = {SAVED_MINING_STATE: 'mining', ARCHIVE_STATE: 'archive'}.get(state)
                    args_gui = (['--workspace-profile', profile] if profile
                                else ['--monitor-settings', str(state/'node-settings.json')])
                    subprocess.Popen(
                        [sys.executable, str(ROOT/'gui/app.py'), *args_gui],
                        cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
        if args.desktop:
            print('\nClosing this terminal leaves the node and DATUM running.')
    except Exception as error:
        failed=True;print('Could not launch:',str(error),file=sys.stderr)
    if args.desktop and sys.stdin.isatty():input('\nPress Enter to close this status window...')
    if failed:sys.exit(1)
if __name__=='__main__':main()
