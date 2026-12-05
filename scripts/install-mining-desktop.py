#!/usr/bin/env python3
"""Install launchers for the saved mainnet mining setup; never starts/stops it."""
from pathlib import Path
import shutil
import subprocess
ROOT=Path(__file__).resolve().parents[1]
MARKER='X-Xbtd-Mining-Launcher=true'
def main():
    desktop=Path.home()/'Desktop'
    if shutil.which('xdg-user-dir'):
        result=subprocess.run(['xdg-user-dir','DESKTOP'],text=True,capture_output=True)
        if result.returncode==0 and result.stdout.strip():desktop=Path(result.stdout.strip())
    archival = (ROOT.parent/'build/xbtd-archive/datum-xbtd.json').is_file()
    if not archival and not (ROOT.parent/'build/xbtd-datum-retry/datum-xbtd.json').is_file():
        raise SystemExit('Saved working mining configuration is missing.')
    files=[]
    for component,name,description,filename in [
        ('node','xbtd Mining Dashboard' if archival else 'xbtd Mining Node',
         'Open the archival node mining dashboard' if archival else 'Start or check the imported pruned XBT node',
         'xbtd-Mining-Node.desktop'),
        ('datum','xbtd + DATUM','Open the DATUM gateway with the saved pool configuration','xbtd-DATUM.desktop')]:
        text=('[Desktop Entry]\nVersion=1.0\nType=Application\n'+f'Name={name}\nComment={description}\n'+
              f'Exec=/usr/bin/python3 "{ROOT}/scripts/launch-mining.py" --component {component} --desktop\n'+
              f'Icon={ROOT}/assets/xbtd.svg\nPath={ROOT}\nTerminal=true\nCategories=Network;\nStartupNotify=false\n'+MARKER+'\n')
        for directory in [desktop,Path.home()/'.local/share/applications']:
            path=directory/filename
            if path.is_symlink() or (path.exists() and MARKER not in path.read_text()):raise SystemExit('Refusing to replace unrelated shortcut: '+str(path))
            files.append((path,text))
    for path,text in files:
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(text);path.chmod(0o755)
        if shutil.which('desktop-file-validate'):subprocess.run(['desktop-file-validate',str(path)],check=True)
        if path.parent==desktop and shutil.which('gio'):
            subprocess.run(['gio','set','-t','string',str(path),'metadata::trusted','true'],capture_output=True)
        print(path)
if __name__=='__main__':main()
