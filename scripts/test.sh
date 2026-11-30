#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
GO="${GO:-go}"
test_bin=$(mktemp -d)
trap 'rm -rf -- "$test_bin"' EXIT
# Some upstream integration cases launch the daemon as "btcd".
"$GO" build -buildvcs=false -o "$test_bin/btcd" .
export PATH="$test_bin:$PATH"
# The workspace is essential: all consensus submodules must use this fork.
"$GO" test ./...
for module in address btcec btcutil chaincfg chainhash psbt txscript v2transport wire; do
 (cd "$module"; "$GO" test ./...)
done
