# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from shutil import copyfile

# ビルド対象から除外する不要モジュール（必須ランタイムは除外しない）
EXCLUDED_MODULES = [
    'flask',
    'requests',
    'unittest',
    'test',
    'pydoc',
    'tkinter',
    'setuptools',
    'pkg_resources',
]

# Windows x64 デスクトップ実行に不要な他アーキテクチャ・Android用ファイルのみを除外する
# 注意: webview/lib/runtimes/win-arm64 と win-x86 は pywebview 6.1 (edgechromium.py) が
# モジュール読み込み時にディレクトリ存在チェックを行うため保持必須
EXCLUDED_ASSET_PREFIXES = (
    'webview/lib/pywebview-android.jar',
    'webview/lib/webbrowserinterop.x86.dll',
    'clr_loader/ffi/dlls/x86/',
)


def _keep_entry(entry):
    # 相対パス区切りを正規化して不要バイナリ・アセットだけを除外する
    normalized = str(entry[0]).replace('\\', '/').lstrip('/').lower()
    return not any(
        normalized == prefix.rstrip('/') or normalized.startswith(prefix)
        for prefix in EXCLUDED_ASSET_PREFIXES
    )


def _filter_toc(toc):
    return [entry for entry in toc if _keep_entry(entry)]


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('web', 'web'), ('assets', 'assets'), ('locales', 'locales')],
    hiddenimports=['clr', 'webview.platforms.edgechromium', 'webview.platforms.winforms'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDED_MODULES,
    noarchive=False,
    optimize=1,
)
a.binaries = _filter_toc(a.binaries)
a.datas = _filter_toc(a.datas)
pyz = PYZ(a.pure)

helper = Analysis(
    ['updater_main.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDED_MODULES,
    noarchive=False,
    optimize=1,
)
helper.binaries = _filter_toc(helper.binaries)
helper.datas = _filter_toc(helper.datas)

helper_exe = EXE(
    PYZ(helper.pure),
    helper.scripts,
    [],
    exclude_binaries=True,
    name='SSSMUpdater',
    console=False,
    icon='assets/icon.ico',
    version='version_info.txt',
)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='SSSM',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    icon='assets/icon.ico',
    version='version_info.txt',
)
coll = COLLECT(
    exe,
    helper_exe,
    a.binaries,
    a.datas,
    helper.binaries,
    helper.datas,
    strip=False,
    upx=True,
    name='SSSM_Portable',
)

# .NET 構成ファイルは _internal 内ではなく EXE と同階層に配置する必要がある
copyfile(Path(SPECPATH) / 'SSSM.exe.config', Path(DISTPATH) / 'SSSM_Portable' / 'SSSM.exe.config')
