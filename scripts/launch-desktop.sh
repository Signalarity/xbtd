#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
project_dir="$PWD"
profile_dir="$project_dir/../build/xbtd-desktop-regtest"
mkdir -p "$profile_dir"
chmod 700 "$profile_dir"
exec 9>"$profile_dir/launcher.lock"
if ! flock -n 9; then
  printf 'The xbtd desktop test node is already running.\n'
  read -r -p 'Press Enter to close.' || true
  exit 0
fi
if [[ ! -x bin/xbtd ]]; then
  printf 'Build xbtd first: bash scripts/build.sh\n'
  read -r -p 'Press Enter to close.' || true
  exit 1
fi
printf '\nxbtd — Experimental local test node\n\n'
printf 'Network: REGTEST (test coins only)\nGUI: terminal console; no graphical node interface yet\nP2P: localhost:28445    RPC: localhost:28336 (TLS)\n'
printf 'Data: %s\nStop cleanly with Ctrl+C.\n\n' "$profile_dir"
exec "$project_dir/bin/xbtd" --regtest --blake2bheight=20 \
  --blake2bheadline='xbtd isolated compatibility test' --rdtsexpiry=1819756800 \
  --configfile="$profile_dir/xbtd.conf" --datadir="$profile_dir/data" \
  --logdir="$profile_dir/logs" --rpccert="$profile_dir/rpc.cert" \
  --rpckey="$profile_dir/rpc.key" --listen=127.0.0.1:28445 \
  --rpclisten=127.0.0.1:28336 --nodnsseed --rejectnonstd
