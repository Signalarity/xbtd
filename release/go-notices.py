#!/usr/bin/env python3
"""Copy the license notices for the Go code linked in the shipped binaries."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def run(*arguments):
    return subprocess.check_output([os.environ.get('GO', 'go'), *arguments], text=True)


def copy_notices(source, destination):
    destination.mkdir(parents=True, exist_ok=True)
    copied = False
    for path in source.iterdir():
        if path.is_file() and path.name.upper().startswith(
                ('LICENSE', 'COPYING', 'NOTICE', 'AUTHORS', 'CONTRIBUTORS', 'PATENTS')):
            shutil.copyfile(path, destination / path.name)
            copied = True
    if not copied:
        raise ValueError(f'No license notices found in {source}')


def main():
    destination = Path(sys.argv[1])
    versions = set()
    for binary in sys.argv[2:]:
        for line in run('version', '-m', binary).splitlines():
            fields = line.split()
            if len(fields) >= 3 and fields[0] == 'dep' and fields[2].startswith('v'):
                versions.add(f'{fields[1]}@{fields[2]}')

    copy_notices(Path(run('env', 'GOROOT').strip()), destination / 'go')
    for version in sorted(versions):
        module = json.loads(run('mod', 'download', '-json', version))
        copy_notices(Path(module['Dir']), destination / version)


if __name__ == '__main__':
    main()
