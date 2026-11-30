#!/usr/bin/env python3
"""Install xbtd Desktop; no GUI or node is started by this installer."""
import argparse
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKER = 'X-Xbtd-Launcher=true'

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not (ROOT / 'bin/xbtd').is_file():
        raise SystemExit('Build xbtd before installing its launcher.')
    desktop = Path.home() / 'Desktop'
    if shutil.which('xdg-user-dir'):
        result = subprocess.run(['xdg-user-dir', 'DESKTOP'], capture_output=True, text=True)
        if result.returncode == 0 and result.stdout.strip():
            desktop = Path(result.stdout.strip())
    destinations = [desktop / 'xbtd-Desktop.desktop',
                    Path.home() / '.local/share/applications/xbtd-Desktop.desktop']
    content = ('[Desktop Entry]\nVersion=1.0\nType=Application\n'
               'Name=xbtd Desktop\n'
               'Comment=XBT node dashboard, settings, and live peer map\n'
               f'Exec="{ROOT / "scripts/launch-gui.sh"}"\n'
               f'Icon={ROOT / "assets/xbtd.svg"}\nPath={ROOT}\n'
               'Terminal=false\nCategories=Network;\nStartupNotify=false\n'
               + MARKER + '\n')
    for target in destinations:
        if target.is_symlink() or (target.exists() and MARKER not in target.read_text()):
            raise SystemExit(f'Refusing to replace an unrelated shortcut: {target}')
    if args.check:
        print(content)
        for target in destinations:
            print(target)
        return
    for target in destinations:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        target.chmod(0o755)
        if shutil.which('desktop-file-validate'):
            subprocess.run(['desktop-file-validate', str(target)], check=True)
        if target.parent == desktop and shutil.which('gio'):
            subprocess.run(['gio', 'set', '-t', 'string', str(target),
                            'metadata::trusted', 'true'], capture_output=True)
        print(target)

if __name__ == '__main__':
    main()
