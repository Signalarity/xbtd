#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
systemctl --user start xbtd-archive.service
exec scripts/launch-gui.sh --workspace-profile archive
