"""Refresh the stable shortcut target only from the signed active component."""
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import NamedTemporaryFile
import time

from release_core import digest, slot_path


def shortcut(root):
    # Fixed PowerShell; paths are data, including redirected Desktop and Start Menu.
    script = """
    $w = New-Object -ComObject WScript.Shell
    foreach ($folder in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {
        $s = $w.CreateShortcut([IO.Path]::Combine($folder, 'SnowHunting.lnk'))
        $s.TargetPath = $env:SNOW_TARGET
        $s.WorkingDirectory = $env:SNOW_DIR
        $s.IconLocation = $env:SNOW_TARGET + ',0'
        $s.Description = '설원 자동 사냥 · SB'
        $s.Save()
    }
    """
    subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                   env=dict(os.environ, SNOW_TARGET=str(root / 'SnowHunting.exe'), SNOW_DIR=str(root)),
                   check=True, creationflags=subprocess.CREATE_NO_WINDOW)


def refresh_launcher(install):
    state = install.state()
    if not state:
        return False
    manifest = install.manifest(state['current'])  # Signature verified by Installation.
    record = next((f for c in manifest['components'].values() for f in c['files']
                   if f['path'] == 'control/SnowHunting.exe'), None)
    if record is None:  # Earlier releases used an installer-only bootstrap.
        return False
    source = slot_path(install.root, state['current']) / record['path']
    if source.stat().st_size != record['size'] or digest(source) != record['sha256']:
        raise ValueError('바로가기 실행 파일 무결성 검증 실패')
    target = install.root / 'SnowHunting.exe'
    if target.is_file() and digest(target) == record['sha256']:
        return False
    with NamedTemporaryFile(dir=install.root, prefix='launcher-', suffix='.tmp', delete=False) as stream:
        temporary = Path(stream.name)
    try:
        shutil.copyfile(source, temporary)
        for attempt in range(20):
            try:
                os.replace(temporary, target)
                return True
            except PermissionError:
                if attempt == 19:
                    return False  # Running old bootstrap: retry next launch.
                time.sleep(.1)
    finally:
        temporary.unlink(missing_ok=True)
