#!/usr/bin/env python3
"""Build a separate DATUM with pinned local TLS support; leave installed DATUM untouched."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tarfile

ROOT=Path(__file__).resolve().parents[1]
PIN='7491a5099dd5d887a027c812f71de63e0d5986a3'
ARCHIVE=ROOT/'release/datum-source/datum-gateway-7491a50.tar.gz'
ARCHIVE_SHA256='f2b4830662fce4e807b3846fe109661225a903a61a2198086c27f4e6e35d5698'
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--source',type=Path,help='Use a clean checkout instead of the bundled source archive')
    parser.add_argument('--output',type=Path,default=ROOT.parent/'build/datum-xbtd-tls')
    args=parser.parse_args()
    if args.output.exists():raise ValueError('Output directory must be new.')
    if args.source:
        revision=subprocess.check_output(['git','-C',str(args.source),'rev-parse','HEAD'],text=True).strip()
        if revision!=PIN or subprocess.check_output(['git','-C',str(args.source),'status','--porcelain'],text=True).strip():
            raise ValueError('Use a clean DATUM source checkout at '+PIN)
        subprocess.run(['git','clone','--local','--no-hardlinks',str(args.source),str(args.output)],check=True)
    else:
        if hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()!=ARCHIVE_SHA256:
            raise ValueError('The bundled DATUM source archive did not match its SHA-256.')
        args.output.mkdir(parents=True)
        with tarfile.open(ARCHIVE) as archive:
            archive.extractall(args.output,filter='data')
        build_info=args.output/'cmake/script/GenerateBuildInfo.cmake'
        info=build_info.read_text()
        build_info.write_text(info.replace('set(HEAD_COMMIT UNKNOWN_GIT_HASH)',f'set(HEAD_COMMIT {PIN}+)'))
    source=args.output/'src/datum_jsonrpc.c'
    text=source.read_text()
    before='\tcurl_easy_setopt(curl, CURLOPT_URL, url);'
    after=before+'''
    // Optional private trust anchor for a local xbtd RPC endpoint. Keep both
    // certificate-chain and hostname verification enabled. Never disable TLS.
    const char *rpc_ca = getenv("DATUM_RPC_CA_FILE");
    if (rpc_ca && rpc_ca[0]) {
        curl_easy_setopt(curl, CURLOPT_CAINFO, rpc_ca);
        curl_easy_setopt(curl, CURLOPT_SSL_VERIFYPEER, 1L);
        curl_easy_setopt(curl, CURLOPT_SSL_VERIFYHOST, 2L);
    }
'''
    if text.count(before)!=2:raise ValueError('DATUM TLS patch context changed.')
    source.write_text(text.replace(before,after))
    subprocess.run(['patch', '-p1', '--batch', '-i', str(ARCHIVE.with_name('local-miners.patch'))],
                   cwd=args.output, check=True)
    subprocess.run(['cmake','-S',str(args.output),'-B',str(args.output/'build'),'-DCMAKE_BUILD_TYPE=Release'],check=True)
    env=os.environ.copy()
    if not args.source:
        env['BITCOIN_GENBUILD_NO_GIT']='1'
    subprocess.run(['cmake','--build',str(args.output/'build'),'-j2'],check=True,env=env)
    print(args.output/'build/datum_gateway')
if __name__=='__main__':main()
