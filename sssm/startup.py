"""ネイティブ依存診断、ポータブル起動ブートストラップ、およびUIウォッチドッグ。"""
import ctypes
import html
import json
import os
import re
import shutil
import sys
import threading
from pathlib import Path
from . import __version__
from .backend import ensure_portable_layout, resource_path, executable_dir
from .language import choose_language, windows_language
from .messages import messages

def dialog(text, flags=0x10):
    return ctypes.windll.user32.MessageBoxW(None, text, 'SSSM', flags)

def blocked_dlls():
    if not getattr(sys, 'frozen', False):
        return []
    found = []
    for relative in ('pythonnet/runtime/Python.Runtime.dll','webview/lib/Microsoft.Web.WebView2.Core.dll',
                     'webview/lib/Microsoft.Web.WebView2.WinForms.dll','webview/lib/WebBrowserInterop.x64.dll'):
        try:
            marker = Path(str(Path(sys._MEIPASS)/relative)+':Zone.Identifier').read_text(errors='replace')
            if re.search(r'ZoneId\s*=\s*[34]', marker):
                found.append(relative)
        except OSError:
            pass
    return found

def dependency_check(paths, strings):
    import winreg
    release = 0
    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full', 0, winreg.KEY_READ|view) as key:
                release = max(release, winreg.QueryValueEx(key,'Release')[0])
        except OSError:
            pass
    paths.logger.info('.NET Framework detected release=%s', release)
    if release < 528040:
        if dialog(strings['net_missing'], 0x14) == 6:
            os.startfile('https://dotnet.microsoft.com/en-us/download/dotnet-framework/net48')
        return False
    if getattr(sys, 'frozen', False):
        lib = Path(sys._MEIPASS)/'webview/lib'
    else:
        import importlib.util
        lib = Path(importlib.util.find_spec('webview').origin).parent/'lib'
    candidates = [p for p in lib.rglob('WebView2Loader.dll') if 'x64' in str(p)]
    version = ctypes.c_wchar_p()
    try:
        loader = ctypes.WinDLL(str(candidates[0]))
        fn = loader.GetAvailableCoreWebView2BrowserVersionString
        fn.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_wchar_p)]
        fn.restype = ctypes.c_long
        result = fn(None, ctypes.byref(version))
        available = result == 0 and bool(version.value)
        paths.logger.info('WebView2 detection: result=%s version=%s', result, version.value)
        if version:
            ctypes.windll.ole32.CoTaskMemFree(ctypes.cast(version, ctypes.c_void_p))
    except Exception as exc:
        paths.logger.warning('WebView2 detection error=%s', type(exc).__name__)
        available = False
    if not available:
        if dialog(strings['webview_missing'], 0x14) == 6:
            os.startfile('https://developer.microsoft.com/microsoft-edge/webview2/')
        return False
    return True

def initial_document(paths, api):
    language = api.settings['language']
    strings = api.get_locale(language)['strings']
    content = resource_path('web/index.html').read_text(encoding='utf-8')
    content = content.replace('<html lang="en"', '<html lang="'+language+'"')
    content = re.sub(r'(<[^>]+data-i18n="([^"]+)"[^>]*>)([^<]*)(</[^>]+>)',
        lambda m:m[1]+html.escape(strings.get(m[2],m[3]))+m[4], content)
    bootstrap = json.dumps({'language':language,'strings':strings},ensure_ascii=False).replace('<','\\u003c')
    content = content.replace('<head>', '<head><base href="'+html.escape(resource_path('web').as_uri()+'/',quote=True)+'"><script>window.SSSMBoot='+bootstrap+';</script>')
    target = paths.work/'startup.html'
    target.write_text(content, encoding='utf-8')
    return target.as_uri()


def _emit_ui_event(api, payload):
    """startup層からもUI Pushイベントを安全に送信するためのラッパー関数。"""
    if api is None:
        return
    emitter = getattr(api, '_emit_ui_event', None)
    if callable(emitter):
        emitter(payload)


def main():
    language = choose_language(executable_dir()/'data/settings.json')
    strings = messages(language)
    try:
        paths = ensure_portable_layout()
    except OSError:
        dialog(strings['write_error'])
        return 2
    paths.logger.info('EXE start; version=%s; Windows UI=%s; SSSM language=%s; portable folder/write test OK', __version__, windows_language(), language)
    blocked = blocked_dlls()
    if blocked:
        paths.logger.info('MOTW present on packaged assemblies: %s; markers retained; attempting actual load', ', '.join(blocked))
    if not dependency_check(paths, strings):
        return 4
    phase = 'startup_error'
    try:
        marker = paths.data/'clear-webview-next-start'
        if marker.is_file():
            target = paths.webview.resolve()
            target.relative_to(paths.data.resolve())
            shutil.rmtree(target)
            target.mkdir()
            marker.unlink()
            paths.logger.info('User-requested WebView cache clear completed')
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('SSSM.Portable.1')
        paths.logger.info('Python runtime initialization start')
        # 実行ファイルの.NETルートドメイン設定を使用する（PYTHONNET_*環境変数による暗黙切り替えを行わない）
        import pythonnet
        from clr_loader import get_netfx
        pythonnet.set_runtime(get_netfx())
        import clr
        from System import AppDomain
        paths.logger.info('Python runtime initialization complete; root configuration=%s',
                          Path(str(AppDomain.CurrentDomain.SetupInformation.ConfigurationFile)).name)
        if '--runtime-check' in sys.argv:
            import webview.platforms.edgechromium
            paths.logger.info('RUNTIME_CHECK_PASS: pythonnet + EdgeChromium managed assemblies; MOTW retained=%s', bool(blocked_dlls()))
            return 0
        import webview
        import logging
        for handler in paths.logger.handlers:
            logging.getLogger('pywebview').addHandler(handler)
        from .operations import SSSMApi
        from .bridge import Bridge
        api = SSSMApi(paths)
        phase = 'webview_error'
        paths.logger.info('WebView2 initialization start')
        title = 'SSSM Public Beta' if '-beta.' in __version__ else 'SSSM'
        window = webview.create_window(title, initial_document(paths,api), js_api=Bridge(api),
            width=1440,height=900,min_size=(960,640),background_color='#0b1018',text_select=True,zoomable=False)
        api.bind_window(window)
        def shown():
            paths.logger.info('WebView window shown')
        window.events.shown += shown
        window.events.loaded += lambda: paths.logger.info('WebView document loaded; awaiting bridge/UI rendering')
        def watchdog():
            if not api.ui_ready.wait(35):
                paths.logger.error('WebView UI startup timeout (35 seconds)')
                dialog(strings['webview_error'])
                window.destroy()
        threading.Thread(target=watchdog,daemon=True).start()
        def on_closed():
            # ウィンドウ破棄中のevaluate_js呼び出しを防ぐため先にクローズ状態を立てる
            api._closing = True
            api.ui_ready.set()
            api.shutdown()
        window.events.closed += on_closed
        webview.start(gui='edgechromium',debug=False,http_server=False,private_mode=False,storage_path=str(paths.webview),icon=str(resource_path('assets/icon.ico')))
        return 0
    except Exception:
        paths.logger.exception('Application startup failed phase=%s',phase)
        if '--runtime-check' not in sys.argv:
            dialog(strings[phase])
        return 1
