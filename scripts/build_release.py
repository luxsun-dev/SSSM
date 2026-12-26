"""Reproduce the existing PyInstaller onedir build without installing dependencies."""
import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sssm import __version__
from sssm.updater import digest, version_key, safe_members


def main():
    options=argparse.ArgumentParser()
    options.add_argument('--test-build',action='store_true')
    options.add_argument('--skip-tests',action='store_true')
    options.add_argument('--setup',action='store_true')
    args=options.parse_args()
    start = time.monotonic()
    os.chdir(ROOT)
    if Path(sys.executable).resolve() != (ROOT/'.build/python312/python.exe').resolve():
        raise RuntimeError('Use .build/python312/python.exe. See BUILDING.md.')
    for folder in ('temp','cache','pyinstaller','pycache'):
        (ROOT/'.build'/folder).mkdir(parents=True,exist_ok=True)
    env=dict(os.environ,TEMP=str(ROOT/'.build/temp'),TMP=str(ROOT/'.build/temp'),PYINSTALLER_CONFIG_DIR=str(ROOT/'.build/cache'),PIP_CACHE_DIR=str(ROOT/'.build/cache'),PYTHONNOUSERSITE='1',PIP_CONFIG_FILE=os.devnull,PIP_DISABLE_PIP_VERSION_CHECK='1')
    os.environ.update(env)
    import tempfile
    tempfile.tempdir=str(ROOT/'.build/temp')
    if args.setup:
        (ROOT/'.build/python312/python312._pth').write_text('python312.zip\n.\nLib\\site-packages\n..\\..\nimport site\n',encoding='utf-8')
        subprocess.run([sys.executable,'-m','pip','install','setuptools==84.0.0','wheel==0.48.0'],env=env,check=True)
        subprocess.run([sys.executable,'-m','pip','install','--no-build-isolation','-r','requirements.txt'],env=env,check=True)
        subprocess.run([sys.executable,'-c','import sssm.operations, PyInstaller; print("SSSM build environment OK")'],env=env,check=True)
        return
    if sys.version_info[:2] != (3, 12) or platform.machine().lower() not in ('amd64', 'x86_64'):
        raise RuntimeError('Python 3.12 x64 is required. See BUILDING.md.')
    # リリース成果物およびテストビルドに必須なファイルを検証（MIT LICENSE を含む）
    required = ['main.py', 'updater_main.py', 'SSSM.spec', 'SSSM.exe.config', 'requirements.txt', 'assets/icon.ico', 'web/app.js', 'README.md', 'README_en.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md']
    for name in required:
        if not (ROOT / name).is_file():
            raise RuntimeError('Required file missing: ' + name)
    for requirement in (ROOT / 'requirements.txt').read_text().splitlines():
        package, version = requirement.split('==')
        try:
            installed = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            installed = 'missing'
        if installed != version:
            raise RuntimeError(f'{package}: expected {version}, found {installed}. See BUILDING.md.')
    release = ROOT / 'release'
    release.mkdir(exist_ok=True)
    archive = release / f'SSSM_Portable_v{__version__}.zip'
    if archive.exists() and not args.test_build:
        raise RuntimeError('Release already exists; preserving it: ' + archive.name)
    for folder in ('temp', 'cache', 'pyinstaller'):
        (ROOT / '.build' / folder).mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, TEMP=str(ROOT / '.build/temp'), TMP=str(ROOT / '.build/temp'),
               PYINSTALLER_CONFIG_DIR=str(ROOT / '.build/cache'), PIP_CACHE_DIR=str(ROOT / '.build/cache'))
    key = version_key(__version__)
    numeric = (*key[:3], key[4])
    info = f'''VSVersionInfo(ffi=FixedFileInfo(filevers={numeric!r}, prodvers={numeric!r}, mask=0x3f, flags=0, OS=0x40004, fileType=1, subtype=0, date=(0,0)), kids=[StringFileInfo([StringTable('040904B0', [StringStruct('CompanyName','luxsun-dev'),StringStruct('FileDescription','SSSM - Steam Screenshot Manager'),StringStruct('FileVersion',{__version__!r}),StringStruct('ProductVersion',{__version__!r}),StringStruct('ProductName','SSSM'),StringStruct('LegalCopyright','Copyright (c) 2026 luxsun-dev')])]),VarFileInfo([VarStruct('Translation',[1033,1200])])])\n'''
    (ROOT / 'version_info.txt').write_text(info, encoding='utf-8')
    if not args.skip_tests and not args.test_build:
        subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-q'], env=env, check=True)
    # A fresh, version-specific dist prevents stale or personal files from entering staging.
    dist = ROOT / '.build' / ('test-dist' if args.test_build else 'dist-' + __version__)
    if dist.exists():
        if dist.resolve().parent != (ROOT / '.build').resolve():
            raise ValueError('Unsafe build directory')
        shutil.rmtree(dist)
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', *([] if args.test_build else ['--clean']), '--distpath', str(dist),
                    '--workpath', str(ROOT / '.build/pyinstaller'), 'SSSM.spec'], env=env, check=True)
    portable = dist / 'SSSM_Portable'
    # 配布ルートへドキュメント・MITライセンス・サードパーティ表記を同梱
    for name in ('README.md', 'README_en.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md'):
        shutil.copy2(ROOT / name, portable / name)
    metadata = {'version': __version__, 'name': 'SSSM Public Beta' if '-beta.' in __version__ else 'SSSM', 'portable': True}
    (portable / 'release.json').write_text(json.dumps(metadata, indent=2) + '\n', encoding='utf-8')
    if args.test_build:
        print('Test build: '+str(portable),flush=True)
        return
    part = archive.with_suffix('.zip.tmp')
    with zipfile.ZipFile(part, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as output:
        for file in sorted(portable.rglob('*')):
            if file.is_file():
                output.write(file, 'SSSM_Portable/' + file.relative_to(portable).as_posix())
    with zipfile.ZipFile(part) as check:
        safe_members(check)
        bad = check.testzip()
        if bad:
            raise RuntimeError('ZIP verification failed')
    checksum = digest(part)
    part.rename(archive)
    archive.with_suffix('.zip.sha256').write_text(checksum + '  ' + archive.name + '\n', encoding='ascii')
    report = dict(version=__version__, seconds=round(time.monotonic()-start, 2), sha256=checksum, zip=archive.name)
    (release / ('build-' + __version__ + '.json')).write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2), flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('[ERROR] ' + str(exc), file=sys.stderr)
        raise SystemExit(1)
