#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
build="$root/../build/xbtd-electrs"
source="$build/source"
revision=3c812c618230d967f32b3358f6e0615ff123a9aa
mkdir -p "$build"
if [[ ! -d "$source/.git" ]]; then
    git clone https://github.com/bitcoin-blake/electrs.git "$source"
    git -C "$source" checkout --detach "$revision"
fi
if [[ "$(git -C "$source" rev-parse HEAD)" != "$revision" ]]; then
    printf '%s\n' 'The electrs build checkout is on a different revision.' >&2
    exit 1
fi
patch="$root/release/electrum/xbtd-archive.patch"
if ! git -C "$source" apply --reverse --check "$patch" 2>/dev/null; then
    git -C "$source" apply "$patch"
fi
cargo build --manifest-path "$source/Cargo.toml" --target-dir "$build" --locked --release --jobs 2
