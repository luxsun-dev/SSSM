"""Language selection usable before WebView or pythonnet initialization."""
import ctypes
import json
import os
from pathlib import Path

LANGUAGES = ('en', 'ja', 'zh-CN', 'zh-TW', 'ru', 'es', 'pt-BR', 'de', 'ko')

def windows_language():
    if os.name == 'nt':
        buffer = ctypes.create_unicode_buffer(85)
        langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        if ctypes.windll.kernel32.LCIDToLocaleName(langid, buffer, 85, 0):
            return buffer.value
    return ''

def normalize(raw):
    raw = str(raw).replace('_', '-').lower()
    if raw.startswith('zh'):
        return 'zh-TW' if any(tag in raw for tag in ('tw', 'hk', 'hant')) else 'zh-CN'
    for language in LANGUAGES:
        if raw.split('-')[0] == language.lower().split('-')[0]:
            return language
    return None

def choose_language(settings_path):
    try:
        saved = json.loads(Path(settings_path).read_text(encoding='utf-8'))
        if isinstance(saved, dict) and saved.get('language') in LANGUAGES:
            return saved['language']
    except (OSError, ValueError):
        pass
    language = normalize(windows_language())
    if language:
        return language
    if os.name == 'nt':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam') as key:
                steam = winreg.QueryValueEx(key, 'Language')[0]
            return {'english':'en','japanese':'ja','schinese':'zh-CN','tchinese':'zh-TW','russian':'ru','spanish':'es','brazilian':'pt-BR','german':'de','koreana':'ko'}.get(steam, 'en')
        except OSError:
            pass
    return 'en'
