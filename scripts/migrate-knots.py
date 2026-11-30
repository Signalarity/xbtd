#!/usr/bin/env python3
"""Migrate a local validated Knots node into a new pruned xbtd profile."""
import argparse
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'gui'))
from core import DEFAULT_STATE,load_settings
from migration import migrate,preflight

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--settings',type=Path,default=DEFAULT_STATE/'settings.json')
    p.add_argument('--destination-root',type=Path,required=True)
    p.add_argument('--p2p-port',type=int,default=8333)
    p.add_argument('--retain',type=int,default=288)
    p.add_argument('--preflight',action='store_true')
    a=p.parse_args();settings=load_settings(a.settings)
    if settings.backend!='existing':raise ValueError('Select the existing Knots source in GUI settings first.')
    if a.preflight:
        _,report=preflight(settings,a.destination_root,a.retain)
        print(json.dumps(report,indent=2))
    else:migrate(settings,a.destination_root,a.p2p_port,a.retain)
if __name__=='__main__':
    try:main()
    except Exception as error:
        print(json.dumps({'stage':'failed','error':str(error)}),flush=True)
        sys.exit(1)
