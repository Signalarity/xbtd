#!/usr/bin/env python3
"""Verify existing-node header history without exporting its UTXO database."""
import argparse
from datetime import datetime,timezone
import json
from pathlib import Path
import subprocess
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'gui'))
from core import DEFAULT_STATE,ReadOnlyKnotsRPC,load_settings
from migration import SourceKnotsRPC

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--settings',type=Path,default=DEFAULT_STATE/'settings.json')
    p.add_argument('--p2p-port',type=int,default=8333)
    p.add_argument('--out',type=Path,default=ROOT.parent/'build/xbtd-source-headers'/datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S'))
    a=p.parse_args();settings=load_settings(a.settings)
    if settings.backend!='existing':raise ValueError('Select an existing Knots source first.')
    snapshot=ReadOnlyKnotsRPC(settings).snapshot();chain=snapshot['chain'];source=SourceKnotsRPC(settings)
    header=source.call('getblockheader',chain['bestblockhash'],True)
    work=a.out.resolve();work.mkdir(parents=True,exist_ok=False)
    manifest={'version':1,'network':settings.network,'base_hash':chain['bestblockhash'],'base_height':chain['blocks'],'chainwork':header['chainwork']}
    manifest_file=work/'manifest.json';manifest_file.write_text(json.dumps(manifest,indent=2)+'\n')
    commands=[['headers','--network',settings.network,'--peer',f'127.0.0.1:{a.p2p_port}','--tip',chain['bestblockhash'],
        '--height',str(chain['blocks']),'--headers',str(work/'headers.dat'),'--report',str(work/'tail.json')],
        ['headers-check','--network',settings.network,'--headers',str(work/'headers.dat'),
         '--manifest',str(manifest_file),'--report',str(work/'verified.json')]]
    with (work/'verification.log').open('w') as log:
        for command in commands:
            result=subprocess.run([str(ROOT/'bin/xbtd-migrate'),*command],stdout=log,stderr=subprocess.STDOUT)
            if result.returncode:raise RuntimeError('Header check failed; see '+str(work/'verification.log'))
    report=json.loads((work/'verified.json').read_text())
    report['source_utxo_exported']=False
    report['source_changed']=False
    print(json.dumps(report,indent=2))
if __name__=='__main__':main()
