"""Startup and UI translations share the canonical locale JSON resources."""
import json
from .backend import resource_path, SUPPORTED_LANGUAGES

LANGUAGES = SUPPORTED_LANGUAGES

def messages(language):
    language = language if language in LANGUAGES else 'en'
    return json.loads(resource_path(f'locales/{language}.json').read_text(encoding='utf-8'))
