"""One-time local Knots → independent pruned xbtd transfer.

The source database is never opened by xbtd or modified by this program.
The one export RPC writes only to a new, owner-only FIFO in the destination.
Historical validation is inherited from the authenticated local source.
"""
from __future__ import annotations
import base64
from dataclasses import replace
from decimal import Decimal
import ipaddress
import json
import os
from pathlib import Path
import selectors
import shutil
import stat
import subprocess
import threading
import time
import urllib.request

from core import ROOT, NoRedirect, ReadOnlyKnotsRPC, Settings, XBT_CHECKPOINT_HASH, XBT_CHECKPOINT_HEIGHT, prepare_profile, save_settings


def emit(stage, **values):
    print(json.dumps({'stage':stage, **values}), flush=True)


class SourceKnotsRPC:
    ALLOWED = frozenset({'getblockchaininfo','getchainstates','getnetworkinfo',
        'getblockhash','getblockheader','getblock','dumptxoutset'})

    def __init__(self, settings: Settings):
        self.adapter = ReadOnlyKnotsRPC(settings)
        self.settings = settings
        self.snapshot_pipe = None

    def call(self, method, *params):
        if method not in self.ALLOWED:
            raise ValueError('Migration RPC method is not permitted.')
        if method == 'dumptxoutset':
            if len(params)!=2 or params[1]!='latest' or self.snapshot_pipe is None or params[0]!=str(self.snapshot_pipe):
                raise ValueError('Migration permits only a latest-state export to its own pipe.')
            info = os.stat(self.snapshot_pipe, follow_symlinks=False)
            if not stat.S_ISFIFO(info.st_mode) or info.st_uid!=os.getuid():
                raise ValueError('Snapshot destination is not our owner-only pipe.')
        fd = os.open(self.adapter.cookie_file, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as source:
            credentials = source.read(4096).strip()
        if ':' not in credentials or '\n' in credentials or len(credentials)>=4096:
            raise ValueError('Invalid source RPC cookie.')
        auth = 'Basic '+base64.b64encode(credentials.encode()).decode()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        request = urllib.request.Request(f'http://127.0.0.1:{self.adapter.port}',
            data=json.dumps({'jsonrpc':'1.0','id':'local-knots-migration','method':method,'params':list(params)}).encode(),
            headers={'Authorization':auth,'Content-Type':'application/json'})
        with opener.open(request, timeout=86400 if method=='dumptxoutset' else 30) as response:
            result = json.loads(response.read(), parse_float=Decimal)
        if result.get('error'):
            raise RuntimeError(str(result['error'].get('message','Knots migration RPC failed')))
        return result['result']


def directory_size(path):
    total = 0
    if not path.is_dir(): return 0
    for base, directories, files in os.walk(path, followlinks=False):
        directories[:] = [name for name in directories if not (Path(base)/name).is_symlink()]
        for name in files:
            file = Path(base)/name
            if not file.is_symlink(): total += file.stat().st_size
    return total


def preflight(settings: Settings, destination_root: Path, retain=288):
    settings.validate()
    source = SourceKnotsRPC(settings)
    chain = source.call('getblockchaininfo')
    expected = {'mainnet':'main','regtest':'regtest','testnet4':'testnet4'}[settings.network]
    if chain.get('chain')!=expected: raise ValueError('Source network does not match selected network.')
    if chain.get('initialblockdownload',True): raise ValueError('Finish the source node’s initial validation before migrating it.')
    states = source.call('getchainstates').get('chainstates',[])
    if not states or not states[-1].get('validated',False):
        raise ValueError('The source active chainstate has not completed validation.')
    network_info = source.call('getnetworkinfo')
    client = network_info.get('subversion','')
    if '/Knots:' not in client: raise ValueError('Source is not identifying itself as Knots.')
    if network_info.get('version') != 290501 or 'Knots:20260508' not in client:
        raise ValueError('This migration build is pinned to XBT Knots 29.5.1.knots20260508. Revalidate compatibility before migrating from another release.')
    if settings.network=='mainnet':
        if chain['blocks']<XBT_CHECKPOINT_HEIGHT or source.call('getblockhash',XBT_CHECKPOINT_HEIGHT)!=XBT_CHECKPOINT_HASH:
            raise ValueError('Source does not match the XBT fork checkpoint.')
        if retain<288: raise ValueError('Retain at least 288 blocks on mainnet.')
    if not 1<=retain<=10000: raise ValueError('Retained depth must be between 1 and 10000.')
    if int(chain['blocks'])<2: raise ValueError('Source must have at least two validated blocks.')
    floor=max(0,int(chain['blocks'])-retain)
    if int(chain.get('pruneheight',0))>floor:
        raise ValueError('Source has pruned part of the required rollback window.')
    destination_root=destination_root.expanduser().resolve()
    target=destination_root/settings.network
    source_dir=source.adapter.directory.resolve()
    if target.is_relative_to(source_dir) or source_dir.is_relative_to(target):
        raise ValueError('Destination must be separate from the source Knots data folder.')
    if target.exists(): raise ValueError('Choose a new destination profile; existing data is never overwritten.')
    existing_parent=destination_root
    while not existing_parent.exists(): existing_parent=existing_parent.parent
    source_size=max(directory_size(source_dir/'chainstate'), directory_size(source_dir/'chainstate_snapshot'))
    # No full snapshot file or cloned source LevelDB is made. Allow headroom
    # for destination compactions, header index, recent blocks, and free space.
    needed=max(1024**3, source_size*3//2)+2*1024**3
    free=shutil.disk_usage(existing_parent).free
    if free<needed:
        raise ValueError(f'Insufficient destination space: need approximately {needed/1024**3:.1f} GiB free; {free/1024**3:.1f} GiB available.')
    return source, {'network':settings.network,'source_client':client,'source_height':int(chain['blocks']),
        'source_pruned':bool(chain.get('pruned')),'source_chainstate_bytes':source_size,
        'estimated_required_free_bytes':needed,'free_bytes':free,'destination':str(target),'retain':retain}


def run_helper(arguments):
    command=[str(ROOT/'bin/xbtd-migrate'),*map(str,arguments)]
    with subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True) as process:
        for line in process.stdout: print(line.rstrip(),flush=True)
        if process.wait(): raise RuntimeError('Offline migration helper failed. Destination remains incomplete.')


def stream_snapshot(source: SourceKnotsRPC, settings: Settings, database: Path, work: Path):
    fifo=work/'snapshot.pipe'
    os.mkfifo(fifo,0o600)
    source.snapshot_pipe=fifo
    # Keep the FIFO open until export RPC completion. This prevents writer-open
    # deadlocks, and lets us drain on helper failure without touching the source.
    keeper=os.open(fifo,os.O_RDWR|os.O_NONBLOCK)
    command=[str(ROOT/'bin/xbtd-migrate'),'snapshot','--network',settings.network,
        '--db',str(database),'--snapshot',str(fifo),'--report',str(work/'snapshot-decoded.json')]
    process=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    os.set_blocking(process.stdout.fileno(),False)
    selector=selectors.DefaultSelector();selector.register(process.stdout,selectors.EVENT_READ)
    result={};done=threading.Event();thread=None;buffer=b'';last_status=time.monotonic()
    def export():
        try: result['report']=source.call('dumptxoutset',str(fifo),'latest')
        except Exception as error: result['error']=error
        finally: done.set()
    def consume(data):
        nonlocal buffer,thread
        buffer+=data
        while b'\n' in buffer:
            line,buffer=buffer.split(b'\n',1)
            text=line.decode(errors='replace');print(text,flush=True)
            try: message=json.loads(text)
            except json.JSONDecodeError: continue
            if message.get('stage')=='ready-for-snapshot' and thread is None:
                emit('source-snapshot-scan',message='Knots is scanning its validated UTXO set; no second IBD is running.')
                thread=threading.Thread(target=export,daemon=True);thread.start()
    try:
        while True:
            for key,_ in selector.select(.1):
                chunk=os.read(key.fd,65536)
                if chunk: consume(chunk)
                else:
                    try: selector.unregister(key.fd)
                    except KeyError: pass
            if done.is_set() and keeper is not None:
                os.close(keeper);keeper=None
            code=process.poll()
            if code is not None:
                if thread is None: raise RuntimeError('Importer failed before requesting a source snapshot.')
                if done.is_set(): break
                # Failure is rare (corruption/I/O). Drain the already-requested
                # export so Knots never has a blocked pipe or a stopped daemon.
                if keeper is not None:
                    try: os.read(keeper,1024*1024)
                    except BlockingIOError: pass
            if time.monotonic()-last_status>20:
                emit('snapshot-transfer',message='Scanning or streaming UTXOs. Source remains unchanged; this may take time.')
                last_status=time.monotonic()
        if buffer: print(buffer.decode(errors='replace'),flush=True)
        if result.get('error'): raise result['error']
        if code: raise RuntimeError('Snapshot import failed; staging data cannot be used by xbtd.')
        decoded=json.loads((work/'snapshot-decoded.json').read_text())
        exported=result['report']
        if (decoded['base_hash']!=exported['base_hash'] or decoded['coins']!=exported['coins_written'] or decoded['utxo_hash']!=exported['txoutset_hash']):
            raise ValueError('Decoded UTXOs do not match the authenticated source snapshot commitment.')
        return exported
    finally:
        selector.close();process.stdout.close()
        if keeper is not None: os.close(keeper)
        if process.poll() is None: process.terminate();process.wait(timeout=30)
        if fifo.exists(): fifo.unlink()


def migrate(settings: Settings,destination_root: Path,p2p_port=8333,retain=288):
    if not (ROOT/'bin/xbtd-migrate').is_file(): raise ValueError('Build xbtd and its migration helper first.')
    if type(p2p_port) is not int or not 1<=p2p_port<=65535: raise ValueError('Invalid source P2P port.')
    emit('preflight')
    source,assessment=preflight(settings,destination_root,retain)
    managed=replace(settings,backend='managed',data_root=str(destination_root.expanduser().resolve()),
        auto_connect=False,prune_mib=2048,tx_index=False,peers='',connect_only=False,
        p2p_port={'mainnet':28333,'testnet4':28545,'regtest':28445}[settings.network],
        rpc_port={'mainnet':28336,'testnet4':28546,'regtest':28446}[settings.network])
    profile,_,_=prepare_profile(managed)
    work=profile/'migration';work.mkdir(mode=0o700)
    (work/'preflight.json').write_text(json.dumps(assessment,indent=2)+'\n')
    database=profile/'data'/settings.network/'blocks_ffldb'
    try:
        # Check this implementation against the real source header history
        # before spending time converting its much larger UTXO database.
        initial=source.call('getblockchaininfo')
        initial_hash=initial['bestblockhash'];initial_height=int(initial['blocks'])
        initial_header=source.call('getblockheader',initial_hash,True)
        header_check={'version':1,'network':settings.network,'base_hash':initial_hash,
            'base_height':initial_height,'chainwork':initial_header['chainwork']}
        check_manifest=work/'header-check-manifest.json'
        check_manifest.write_text(json.dumps(header_check,indent=2)+'\n')
        emit('check-source-headers',height=initial_height)
        run_helper(['headers','--network',settings.network,'--peer',f'127.0.0.1:{p2p_port}',
            '--height',initial_height,'--tip',initial_hash,'--retain',min(retain,initial_height),
            '--headers',work/'checked-headers.dat','--report',work/'checked-tail.json'])
        run_helper(['headers-check','--network',settings.network,'--manifest',check_manifest,
            '--headers',work/'checked-headers.dat','--report',work/'headers-verified.json'])
        exported=stream_snapshot(source,settings,database,work)
        base_hash=exported['base_hash'];height=int(exported['base_height']);depth=min(retain,height)
        emit('export-headers',height=height)
        if base_hash==initial_hash:
            (work/'checked-headers.dat').rename(work/'headers.dat')
            (work/'checked-tail.json').rename(work/'header-tail.json')
        else:
            run_helper(['headers','--network',settings.network,'--peer',f'127.0.0.1:{p2p_port}',
                '--height',height,'--tip',base_hash,'--retain',depth,'--headers',work/'headers.dat','--report',work/'header-tail.json'])
            (work/'checked-headers.dat').unlink();(work/'checked-tail.json').unlink()
        base=source.call('getblockheader',base_hash,True)
        if base.get('confirmations',-1)<1 or int(base['height'])!=height:
            raise ValueError('Source reorganized away from the snapshot. Start a fresh migration.')
        manifest={'version':1,'network':settings.network,'base_hash':base_hash,'base_height':height,
            'coins_written':int(exported['coins_written']),'txoutset_hash':exported['txoutset_hash'],
            'nchaintx':int(exported['nchaintx']),'chainwork':base['chainwork'],
            'reorg_floor':height-depth,'source_client':assessment['source_client']}
        tail=json.loads((work/'header-tail.json').read_text())['blocks']
        with (work/'window.jsonl').open('x') as output:
            for index,item in enumerate(tail):
                details=source.call('getblock',item['hash'],3)
                raw=source.call('getblock',item['hash'],0)
                spent=[]
                for tx in details['tx'][1:]:
                    for vin in tx['vin']:
                        previous=vin.get('prevout')
                        if not previous or not {'generated','height','value','scriptPubKey'}<=previous.keys():
                            raise ValueError('Source undo data is unavailable for a retained block.')
                        satoshi=Decimal(previous['value'])*100000000
                        if satoshi!=satoshi.to_integral_value(): raise ValueError('Nonintegral source output amount.')
                        spent.append({'amount':int(satoshi),'height':int(previous['height']),
                            'coinbase':bool(previous['generated']),'script':previous['scriptPubKey']['hex']})
                output.write(json.dumps({'height':item['height'],'hash':item['hash'],'raw':raw,'spent':spent},separators=(',',':'))+'\n')
                if index%16==0 or index+1==len(tail): emit('recent-blocks',current=index+1,total=len(tail))
                del details,raw,spent
            output.flush();os.fsync(output.fileno())
        if source.call('getblockheader',base_hash,True).get('confirmations',-1)<1:
            raise ValueError('Snapshot base left the active source chain during export.')
        manifest_file=work/'source-manifest.json';manifest_file.write_text(json.dumps(manifest,indent=2)+'\n')
        emit('finalize',message='Checking proof-of-work headers, converted UTXO hash, and recent-block rollback/replay.')
        run_helper(['finalize','--network',settings.network,'--db',database,'--manifest',manifest_file,
            '--headers',work/'headers.dat','--window',work/'window.jsonl','--report',work/'complete.json'])
        complete=json.loads((work/'complete.json').read_text())
        if not complete.get('complete'): raise ValueError('Migration did not complete.')
        save_settings(work/'managed-settings.json',managed)
        emit('complete',profile=str(profile),settings=str(work/'managed-settings.json'),
            height=height,base_hash=base_hash,message='Independent pruned xbtd data is ready. Original Knots and wallet files are unchanged.')
        return managed,complete
    except Exception as error:
        (work/'failure.json').write_text(json.dumps({'complete':False,'error':str(error)},indent=2)+'\n')
        raise
