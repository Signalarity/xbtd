#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
GO="${GO:-go}"
mkdir -p bin
"$GO" build -buildvcs=false -trimpath -o bin/xbtd .
"$GO" build -buildvcs=false -trimpath -o bin/xbtctl ./cmd/btcctl
"$GO" build -buildvcs=false -trimpath -o bin/xbtd-migrate ./cmd/xbtd-migrate
"$GO" build -buildvcs=false -trimpath -o bin/xbtd-wallet-signer ./cmd/xbtd-wallet-signer
