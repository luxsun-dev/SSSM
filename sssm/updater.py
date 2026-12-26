"""Portable release checks and verified staging. No application writes here."""
from __future__ import annotations
import hashlib
import json
import os
import re
import shutil
import stat
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from .release_config import RELEASE_API, REPOSITORY_URL

MAX_ARCHIVE = 512 * 1024 * 1024
MAX_EXPANDED = 2 * 1024 * 1024 * 1024


def version_key(value):
    match = re.fullmatch(r'v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-(beta|rc)\.(0|[1-9]\d*))?', value)
    if not match:
        raise ValueError('Unsupported version')
    major, minor, patch, channel, number = match.groups()
    return int(major), int(minor), int(patch), {None: 2, 'rc': 1, 'beta': 0}[channel], int(number or 0)


def select_release(releases, current):
    current_key = version_key(current)
    candidates = []
    for release in releases:
        if not isinstance(release, dict) or release.get('draft'):
            continue
        try:
            key = version_key(release.get('tag_name', ''))
        except (ValueError, TypeError):
            continue
        if current_key[3] == 2 and (release.get('prerelease') or key[3] != 2):
            continue
        if key > current_key:
            candidates.append((key, release))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def validate_download_url(url):
    parts = urlsplit(url)
    if parts.scheme != 'https' or parts.username or parts.password or parts.port not in (None, 443):
        raise ValueError('HTTPS required')
    if not url.startswith(REPOSITORY_URL + '/releases/download/'):
        raise ValueError('Unexpected release repository')


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlsplit(newurl)
        if (parts.scheme != 'https' or parts.username or parts.password or parts.port not in (None, 443)
                or parts.hostname not in ('github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com')):
            raise ValueError('Untrusted redirect')
        if parts.hostname == 'github.com':
            validate_download_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, destination=None, limit=4 * 1024 * 1024):
    if not url.startswith(RELEASE_API + '?'):
        validate_download_url(url)
    opener = urllib.request.build_opener(SafeRedirect())
    request = urllib.request.Request(url, headers={'User-Agent': 'SSSM-Updater', 'Accept': 'application/vnd.github+json' if destination is None else 'application/octet-stream'})
    deadline = time.monotonic() + (600 if destination else 30)
    with opener.open(request, timeout=15) as response:
        output = destination.open('xb') if destination else None
        chunks, size = [], 0
        try:
            while True:
                block = response.read(65536)
                if not block:
                    break
                size += len(block)
                if size > limit or time.monotonic() > deadline:
                    raise ValueError('Download limit exceeded')
                if output:
                    output.write(block)
                else:
                    chunks.append(block)
        finally:
            if output:
                output.close()
    return b''.join(chunks)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def safe_members(archive):
    members, seen, size = [], set(), 0
    for info in archive.infolist():
        raw = info.orig_filename
        parts = PurePosixPath(raw).parts
        if ('\\' in raw or ':' in raw or raw.startswith('/') or '..' in parts
                or not parts or parts[0] != 'SSSM_Portable'):
            raise ValueError('Unsafe archive path')
        relative = Path(*parts[1:])
        if len(parts) == 1:
            if not info.is_dir():
                raise ValueError('Invalid archive root')
            continue
        if any(p.rstrip(' .') != p or p.upper().split('.')[0] in
               {'CON','PRN','AUX','NUL',*[f'COM{i}' for i in range(10)],*[f'LPT{i}' for i in range(10)]} for p in parts):
            raise ValueError('Unsafe Windows path')
        if parts[1].lower() == 'data' or stat.S_ISLNK(info.external_attr >> 16):
            raise ValueError('User data or link in archive')
        if parts[1] not in ('SSSM.exe', 'SSSMUpdater.exe', 'SSSM.exe.config', '_internal', 'README.md', 'README_en.md', 'README_ja.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md', 'release.json'):
            raise ValueError('Unexpected application file')
        normalized = relative.as_posix().lower()
        if normalized in seen:
            raise ValueError('Duplicate archive path')
        seen.add(normalized)
        size += info.file_size
        if size > MAX_EXPANDED or len(seen) > 20000:
            raise ValueError('Archive expansion limit')
        members.append((info, relative))
    if not {'sssm.exe', 'sssmupdater.exe', 'release.json'}.issubset(seen):
        raise ValueError('Incomplete portable archive')
    return members


def stage_archive(archive_path, checksum, stage, expected_version):
    if not re.fullmatch('[a-fA-F0-9]{64}', checksum) or digest(archive_path) != checksum.lower():
        raise ValueError('SHA-256 mismatch')
    with zipfile.ZipFile(archive_path) as archive:
        members = safe_members(archive)
        stage.mkdir(parents=True, exist_ok=False)
        for info, relative in members:
            target = stage / relative
            if not target.resolve().is_relative_to(stage.resolve()):
                raise ValueError('Path escapes staging')
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, target.open('xb') as output:
                    shutil.copyfileobj(source, output)
    metadata = json.loads((stage / 'release.json').read_text(encoding='utf-8'))
    if metadata.get('version') != expected_version.lstrip('v'):
        raise ValueError('Release version mismatch')


class UpdateService:
    def __init__(self, root, current, logger, downloader=fetch):
        self.root, self.current, self.logger, self.fetch = Path(root), current, logger, downloader
        self.directory = self.root / 'data' / 'updates'
        self.directory.mkdir(parents=True, exist_ok=True)
        self.state_file = self.directory / 'state.json'
        self.release = None

    def check(self, manual=False):
        try:
            state = json.loads(self.state_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            state = {}
        if not isinstance(state, dict) or not isinstance(state.get('last_check', 0), (int, float)):
            state = {}
        if not manual and 0 <= time.time() - state.get('last_check', 0) < 86400:
            return {'status': 'quiet'}
        try:
            releases = []
            for page in range(1, 11):
                try:
                    result = json.loads(self.fetch(RELEASE_API + f'?per_page=100&page={page}'))
                except urllib.error.HTTPError as exc:
                    if exc.code == 404:
                        result = []
                    else:
                        raise
                if not isinstance(result, list):
                    raise ValueError('Invalid release response')
                releases.extend(result)
                if len(result) < 100:
                    break
            self.release = select_release(releases, self.current)
            result = {'status': 'available', 'version': self.release['tag_name']} if self.release else {'status': 'current' if releases else 'empty'}
        except Exception as exc:
            self.logger.warning('Update check failed: %s', type(exc).__name__)
            result = {'status': 'error'}
        temp = self.state_file.with_suffix('.tmp')
        temp.write_text(json.dumps({'last_check': time.time()}), encoding='utf-8')
        os.replace(temp, self.state_file)
        return result

    def prepare(self):
        if not self.release:
            raise ValueError('No checked release')
        tag = self.release['tag_name']
        version_key(tag)
        filename = 'SSSM_Portable_v' + tag.lstrip('v') + '.zip'
        assets = {asset['name']: asset['browser_download_url'] for asset in self.release.get('assets', [])}
        for name in (filename, filename + '.sha256'):
            expected = REPOSITORY_URL + '/releases/download/' + tag + '/' + name
            if assets.get(name) != expected:
                raise ValueError('Missing or unexpected release asset')
        job = self.directory / ('job-' + uuid.uuid4().hex)
        job.mkdir()
        archive = job / filename
        checksum_file = job / (filename + '.sha256')
        self.fetch(assets[filename + '.sha256'], checksum_file, 1024)
        checksum_text = checksum_file.read_text(encoding='ascii').strip()
        match = re.fullmatch(r'([a-fA-F0-9]{64})\s+\*?' + re.escape(filename), checksum_text)
        if not match:
            raise ValueError('Invalid checksum file')
        self.fetch(assets[filename], archive, MAX_ARCHIVE)
        stage = job / 'staging'
        stage_archive(archive, match[1], stage, tag)
        return job, stage, archive, match[1], tag
