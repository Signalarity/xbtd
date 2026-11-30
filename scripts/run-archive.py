#!/usr/bin/env python3
"""Run the separate archival xbtd profile in the foreground."""
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT.parent / 'build'
STATE = BUILD / 'xbtd-archive'
sys.path.insert(0, str(ROOT/'gui'))
from core import load_settings, node_arguments, read_credentials


def main():
    settings_path = STATE / 'node-settings.json'
    if not settings_path.is_file():
        raise SystemExit('The archival node settings have not been installed.')
    settings = load_settings(settings_path)
    if settings.backend != 'managed' or settings.network != 'mainnet' or settings.prune_mib:
        raise SystemExit('Expected a managed unpruned XBT mainnet profile.')
    if not (settings.profile / '.xbtd-desktop').is_file():
        raise SystemExit('The archive profile is unavailable. Check that its storage is mounted.')
    read_credentials(settings.profile / 'xbtd.conf')
    binary = BUILD / 'xbtd-archive-node'
    os.execv(binary, [str(binary), *node_arguments(settings)])


if __name__ == '__main__':
    main()
