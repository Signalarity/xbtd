#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
GO="${GO:-go}"
# The workspace is essential: all consensus submodules must use this fork.
"$GO" test ./...
for module in address btcec btcutil chaincfg chainhash psbt txscript v2transport wire; do
 (cd "$module"; "$GO" test ./...)
done
