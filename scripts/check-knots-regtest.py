#!/usr/bin/env python3
"""Cross-validates xbtd against a fresh, disconnected official Knots regtest.
No user datadir, keys or mainnet RPC connection is used.
"""
import argparse,base64,json,os,secrets,socket,subprocess,tempfile,time,urllib.request
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def freeport():
 with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]
def main():
 parser=argparse.ArgumentParser();parser.add_argument('--knots-bin',default='/home/hayden/xbt-knots-29.5.1/bitcoin-29.5.1.knots20260508/bin');a=parser.parse_args();binaries=Path(a.knots_bin)
 checks=[]
 with tempfile.TemporaryDirectory(prefix='xbtd-knots-differential-') as temp:
  base=Path(temp);k=base/'knots';x=base/'xbtd';k.mkdir();x.mkdir();krpc,xrpc,kp2p=freeport(),freeport(),freeport();password=secrets.token_hex(24);user='isolated-test'
  cli=[str(binaries/'bitcoin-cli'),'-regtest',f'-datadir={k}',f'-rpcport={krpc}']
  def knots(method,*args):
   result=subprocess.run([*cli,method,*[v if isinstance(v,str) else json.dumps(v) for v in args]],text=True,capture_output=True,timeout=45)
   if result.returncode:raise RuntimeError(method+': '+result.stderr.strip())
   try:return json.loads(result.stdout)
   except json.JSONDecodeError:return result.stdout.strip() or None
  def xbtd(method,*args):
   data=json.dumps({'jsonrpc':'1.0','id':'isolated','method':method,'params':list(args)}).encode();request=urllib.request.Request(f'http://127.0.0.1:{xrpc}',data=data,headers={'Authorization':'Basic '+base64.b64encode((user+':'+password).encode()).decode(),'Content-Type':'application/json'})
   with urllib.request.urlopen(request,timeout=45) as r:reply=json.load(r)
   if reply['error']:raise RuntimeError(method+': '+str(reply['error']))
   return reply['result']
  config=x/'xbtd.conf';config.write_text(f'rpcuser={user}\nrpcpass={password}\n');config.chmod(0o600)
  logs=[(base/'knots.log').open('w'),(base/'xbtd.log').open('w')];processes=[]
  try:
   processes.append(subprocess.Popen([str(binaries/'bitcoind'),'-regtest',f'-datadir={k}',f'-rpcport={krpc}',f'-port={kp2p}',f'-bind=127.0.0.1:{kp2p}','-listen=1','-connect=0','-dnsseed=0','-discover=0','-upnp=0','-natpmp=0','-server=1','-fallbackfee=0.0001','-keypool=10','-listenonion=0','-onion=0','-testactivationheight=blake2b@20','-blake2b_headline=xbtd isolated compatibility test','-rdtsexpiry=1819756800'],stdout=logs[0],stderr=subprocess.STDOUT))
   processes.append(subprocess.Popen([str(ROOT/'bin/xbtd'),'--regtest',f'--configfile={config}',f'--datadir={x}/data',f'--logdir={x}/logs',f'--rpclisten=127.0.0.1:{xrpc}','--notls','--nodnsseed','--nolisten',f'--connect=127.0.0.1:{kp2p}','--blake2bheight=20','--blake2bheadline=xbtd isolated compatibility test','--rdtsexpiry=1819756800','--rejectnonstd','--txindex','--miningaddr=mipcBbFg9gMiCh81Kj8tqqdgoZub1ZJRfn'],cwd=ROOT,stdout=logs[1],stderr=subprocess.STDOUT))
   def wait(fn,label,timeout=50):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
     if any(p.poll() is not None for p in processes):raise RuntimeError('A node exited')
     try:
      value=fn()
      if value:return value
     except Exception:pass
     time.sleep(.2)
    raise RuntimeError('Timed out: '+label)
   wait(lambda:knots('getblockchaininfo'),'Knots startup');wait(lambda:xbtd('getblockcount')==0,'xbtd startup')
   knots('createwallet','test');miner=knots('getnewaddress');knots('generatetoaddress',125,miner)
   wait(lambda:xbtd('getblockcount')==125,'P2P fork synchronization',120)
   assert xbtd('getbestblockhash')==knots('getbestblockhash');checks.append('P2P synchronization over SHA256d→BLAKE2b activation with NODE_BLAKE2B')
   for height in [1,19,20,21,125]:
    block=knots('getblockhash',height);assert xbtd('getblockheader',block,False)==knots('getblockheader',block,False)
   checks.append('Serialized block headers match Knots before, at, and after activation')
   # A real Knots wallet creates an opted-in unified signature on disposable coins.
   dest=knots('getnewaddress','','bech32m');payment=knots('sendtoaddress',dest,'1');raw=knots('gettransaction',payment)['hex'];knots('generatetoaddress',1,miner)
   wait(lambda:xbtd('getblockcount')==126,'unified payment block',90)
   assert xbtd('getbestblockhash')==knots('getbestblockhash');checks.append('Knots wallet 0x21 payment validates and confirms in xbtd')
   decoded=knots('decoderawtransaction',raw)
   output=next(v['n'] for v in decoded['vout'] if v['scriptPubKey'].get('address')==dest)
   spend=knots('createrawtransaction',[{'txid':payment,'vout':output}],{miner:0.9999})
   signed=knots('signrawtransactionwithwallet',spend,[],'ALL|UNIFIED')
   assert signed['complete']
   witness=knots('decoderawtransaction',signed['hex'])['vin'][0]['txinwitness']
   assert len(witness)==1 and len(witness[0])==130 and witness[0].endswith('21')
   knots('sendrawtransaction',signed['hex']);knots('generatetoaddress',1,miner)
   wait(lambda:xbtd('getblockcount')==127,'unified Taproot payment block',90)
   assert xbtd('getbestblockhash')==knots('getbestblockhash');checks.append('Knots 0x21 Schnorr Taproot key-path payment validates and confirms in xbtd')
   # Persistence uses variable-size headers, not an assumed 80-byte database record.
   xbtd('stop');processes[1].wait(timeout=20)
   restart_args=[v for v in processes[1].args if not v.startswith('--connect=')]+[f'--connect=127.0.0.1:{freeport()}']
   processes[1]=subprocess.Popen(restart_args,cwd=ROOT,stdout=logs[1],stderr=subprocess.STDOUT)
   wait(lambda:xbtd('getblockcount')==127,'xbtd persisted restart')
   assert xbtd('getbestblockhash')==knots('getbestblockhash');checks.append('Restart without a connected peer restores identical fork tip and database headers')
   xbtd('generate',1)
   rawblock=xbtd('getblock',xbtd('getbestblockhash'),0)
   rejected=knots('submitblock',rawblock)
   assert rejected is None, 'Knots rejected xbtd-mined block: '+str(rejected)
   wait(lambda:knots('getblockcount')==128,'Knots accepting xbtd-mined BLAKE2b block',20)
   assert xbtd('getbestblockhash')==knots('getbestblockhash');checks.append('Knots accepts xbtd-mined BLAKE2b block')
   for item in checks:print('PASS: '+item,flush=True)
   report={'checks':checks,'network':'isolated regtest','mainnetTransactions':0,'knotsVersion':subprocess.check_output([str(binaries/'bitcoind'),'-version'],text=True).splitlines()[0]}
   (ROOT/'docs/compatibility/regtest-result.json').write_text(json.dumps(report,indent=2)+'\n')
  except Exception:
   for log in logs:log.flush()
   print((base/'knots.log').read_text()[-3500:]);print((base/'xbtd.log').read_text()[-9000:]);raise
  finally:
   for fn in [xbtd,knots]:
    try:fn('stop')
    except Exception:pass
   for p in processes:
    try:p.wait(timeout=15)
    except subprocess.TimeoutExpired:p.terminate();p.wait(timeout=10)
   for log in logs:log.close()
if __name__=='__main__':main()
