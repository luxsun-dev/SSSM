"""有界バックグラウンド処理、言語別検証済みアートワーク、および自動鮮度更新。"""
from __future__ import annotations
import base64
import hashlib
import io
import json
import os
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from PIL import Image, UnidentifiedImageError
from . import __version__
from .network import RequestPolicy, failure_kind
from .artwork import ArtworkCache
from .progress import RemainingTime
from .update_api import UpdateMixin
from .library import LibraryMixin, local_names
from .backend import SSSMApi as BaseApi, _atomic_json, _human_size, _persona_name, IMAGE_EXTENSIONS, IGNORED_APPIDS

STEAM_LANG = dict(zip(('en', 'ja', 'zh-CN', 'zh-TW', 'ru', 'es', 'pt-BR', 'de', 'ko'),
                     ('english', 'japanese', 'schinese', 'tchinese', 'russian', 'spanish', 'brazilian', 'german', 'koreana')))
STEAM_COUNTRY = dict(zip(('en', 'ja', 'zh-CN', 'zh-TW', 'ru', 'es', 'pt-BR', 'de', 'ko'),
                         ('US', 'JP', 'CN', 'TW', 'RU', 'ES', 'BR', 'DE', 'KR')))

# 新サムネイル自動確認のTTL（7日）、フォールバック時の鮮度確認上限、バッチ・並列DL設定
ARTWORK_REFRESH_TTL = 604800
MAX_STALE_ARTWORK_CHECKS = 25
GETITEMS_BATCH_SIZE = 50
ARTWORK_DOWNLOAD_WORKERS = 5
DOWNLOAD_DEADLINE_SECONDS = 30
METADATA_SAVE_INTERVAL = 10


def _getitems_header_url(item):
    """IStoreBrowseService/GetItems の応答から正規化済みヘッダー画像URLを構築する。"""
    assets = item.get('assets') if isinstance(item.get('assets'), dict) else {}
    header = assets.get('header')
    fmt = assets.get('asset_url_format')
    if not header or not fmt:
        return ''
    rel = str(fmt).replace('${FILENAME}', str(header)).lstrip('/')
    return 'https://shared.akamai.steamstatic.com/store_item_assets/' + rel


def _has_artwork_validator(local):
    """旧データとの互換を保つため、アートワーク更新検知用検証子の有無を返す。"""
    return bool(local.get('artwork_etag') or local.get('artwork_last_modified') or local.get('artwork_asset_lm'))


class Cancelled(Exception):
    pass


class CorruptImageError(ValueError):
    """ダウンロードした画像バイト列が破損・デコード不能であることを表す例外。"""


class SSSMApi(UpdateMixin, LibraryMixin, BaseApi):
    def __init__(self, paths):
        super().__init__(paths)
        self.job_lock = threading.Lock()
        self.status_lock = threading.RLock()
        self.status = {'running': False, 'operation': '', 'phase': 'ready', 'completed': 0, 'total': 0}
        self.revision = 0
        self.stop = threading.Event()
        self.account_cache = []
        self.started = 0
        self._last_http_meta = None
        self.remaining_time = RemainingTime()
        self.paths.logger.info('settings read; metadata cache read: %d entries', len(self.metadata))
        self.ui_ready = threading.Event()
        self.network = RequestPolicy(self)
        from .transport import SteamTransport
        self.transport = SteamTransport()
        self.artwork = ArtworkCache(paths)
        self.init_library()
        self.settings.setdefault('streamer_mode', False)
        self.settings.setdefault('hidden_appids', [])
        self.init_updates()
        self.restore_library()

    def _accounts(self, steam):
        accounts = []
        if steam:
            try:
                for account in (steam / 'userdata').iterdir():
                    if account.name.isdigit() and account.is_dir():
                        remote = account / '760' / 'remote'
                        # アカウント選択時は全スクリーンショットではなくゲームフォルダ数のみ数える
                        try:
                            count = sum(1 for entry in remote.iterdir() if entry.is_dir()) if remote.is_dir() else 0
                        except OSError:
                            count = 0
                        accounts.append({'id': account.name, 'name': _persona_name(account) or 'Steam ' + account.name, 'count': count})
            except OSError as exc:
                self.paths.logger.warning('Steam account detection: %s', type(exc).__name__)
        self.account_cache = sorted(accounts, key=lambda a: (-a['count'], a['id']))
        self.paths.logger.info('Steam accounts detected: %d', len(accounts))
        return self.account_cache

    def get_initial_state(self):
        # 起動ハンドシェイクを高速化し、ファイル走査はscanジョブへ分離する
        return self._ok(version=__version__, language=self.settings['language'], theme=self.settings['theme'],
            data_path=str(self.paths.data), steam_path=self.settings.get('steam_path') or '',
            accounts=self.account_cache, selected_account=self.settings.get('selected_account') or '',
            manual_folders=self.settings.get('manual_folders', []), locales=list(STEAM_LANG), cache=self.cached_stats,
            cached_library=self.cached_library, startup_notice=self.startup_notice,
            games=[self._display_game(g, verify_art=False) for g in self.games.values()],
            streamer_mode=bool(self.settings.get('streamer_mode')), hidden_appids=self.settings.get('hidden_appids', []),
            shot_density=self.settings.get('shot_density', 'medium'),
            favorite_first=bool(self.settings.get('favorite_first', False)))

    def get_locale(self, language):
        return super().get_locale(language)

    def set_streamer_mode(self, enabled):
        with self.lock:
            self.settings['streamer_mode'] = enabled is True
            self._save_settings()
        return self._ok(streamer_mode=self.settings['streamer_mode'])

    def set_game_hidden(self, appid, hidden):
        appid = str(appid)
        if not appid.isdigit():
            return self._error('invalid_appid', 'Invalid AppID')
        with self.lock:
            ids = set(self.settings.get('hidden_appids', []))
            if hidden is True:
                if appid not in self.games:
                    return self._error('game_not_found', 'Game not found')
                ids.add(appid)
            else:
                ids.discard(appid)
            self.settings['hidden_appids'] = sorted(ids)
            self._save_settings()
            self.revision += 1
        return self._ok(hidden_appids=self.settings['hidden_appids'])

    def ui_event(self, event):
        # 固定語彙のみ受け付けてパスやユーザーテキストのログ混入を防ぐ
        if event in ('bridge_ready', 'render_complete', 'js_error', 'image_error', 'bridge_timeout'):
            self.paths.logger.info('WebView UI: %s', event)
            if event == 'render_complete':
                self.ui_ready.set()
        return self._ok()

    def quit_app(self):
        self.shutdown()
        if self.window:
            self.window.destroy()
        return self._ok()

    def _progress(self, phase, completed=0, total=0, **extra):
        now = time.monotonic()
        with self.status_lock:
            eta = self.remaining_time.update(now, phase, completed, total, extra.get('cached', 0))
            if self.status.get('offline') or self.status.get('issue'):
                eta = None
            self.status.update(phase=phase, completed=completed, total=total,
                percent=round(completed / total * 100) if total else None, eta=eta, **extra)

    def _check(self):
        if self.stop.is_set():
            raise Cancelled()

    def begin_operation(self, operation, language=None, force=False):
        if operation not in ('scan', 'metadata', 'artwork', 'thumbnails', 'clear_current', 'clear_artwork', 'clear_metadata', 'clear_thumbnails', 'clear_all'):
            return self._error('invalid_operation', 'Invalid operation')
        if not self.job_lock.acquire(blocking=False):
            return self._ok(busy=True)
        self.stop.clear()
        self.started = time.monotonic()
        self.remaining_time.reset()
        language = language if language in STEAM_LANG else self.settings['language']
        with self.status_lock:
            self.status = dict(running=True, operation=operation, phase=operation, completed=0, total=0,
                success=0, failed=0, cached=0, fallback=0, language=language, error='', cancelled=False, eta=None)

        def run():
            try:
                if operation == 'scan':
                    self.scan_library()
                elif operation in ('metadata', 'artwork'):
                    self.refresh_metadata(language, force=bool(force), artwork_only=operation == 'artwork')
                elif operation == 'thumbnails':
                    self.refresh_thumbnails()
                else:
                    self.clear_cache(operation[6:])
            except Cancelled:
                with self.status_lock:
                    self.status['cancelled'] = True
            except Exception as exc:
                with self.status_lock:
                    self.status['error'] = type(exc).__name__
                self.paths.logger.exception('Operation failed: %s', operation)
            finally:
                with self.status_lock:
                    snapshot = dict(self.status)
                    self.status['running'] = False
                self.paths.logger.info('Operation completed: %s completed=%s total=%s success=%s failed=%s cached=%s fallback=%s cancelled=%s',
                    operation, snapshot.get('completed'), snapshot.get('total'), snapshot.get('success'),
                    snapshot.get('failed'), snapshot.get('cached'), snapshot.get('fallback'), snapshot.get('cancelled'))
                self.job_lock.release()
        threading.Thread(target=run, daemon=True, name='SSSM-' + operation).start()
        return self._ok()

    def operation_status(self, revision=-1):
        with self.status_lock:
            status = dict(self.status)
        import math
        status['wait_seconds'] = max(0, math.ceil(status.get('wait_until', 0) - time.monotonic()))
        result = self._ok(status=status, revision=self.revision, live_status=self.live_status, library_revision=self.library_revision,
                          hidden_appids=self.settings.get('hidden_appids', []))
        if revision != self.revision:
            with self.lock:
                result['games'] = [self._display_game(g) for g in self.games.values()]
            result.update(accounts=self.account_cache, selected_account=self.settings.get('selected_account') or '',
                          steam_path=self.settings.get('steam_path') or '')
            self.paths.logger.debug('WebView data sent: %d games', len(result['games']))
        return result

    def cancel_refresh(self):
        self.stop.set()
        return self._ok()

    def scan_library(self):
        if self.live_watcher:
            self.live_watcher.close()
            self.live_watcher = None
        self._progress('detect_steam')
        steam = self._steam_path()
        names = local_names(steam)
        self.paths.logger.info('Steam path detection: %s', 'found' if steam else 'not found')
        self._progress('detect_accounts')
        accounts = self._accounts(steam)
        selected = str(self.settings.get('selected_account') or '')
        if selected not in {a['id'] for a in accounts}:
            selected = accounts[0]['id'] if accounts else ''
            self.settings['selected_account'] = selected
            self._save_settings()
        self._progress('detect_folders')
        roots = []
        if steam and selected:
            remote = steam / 'userdata' / selected / '760' / 'remote'
            try:
                roots = [(p.name, p / 'screenshots', 'steam') for p in remote.iterdir()
                         if p.name.isdigit() and p.name not in IGNORED_APPIDS and (p / 'screenshots').is_dir()]
            except OSError as exc:
                self.paths.logger.warning('Screenshot folders: %s', type(exc).__name__)
        for raw in self.settings.get('manual_folders', []):
            folder = Path(raw)
            if folder.is_dir():
                roots.append(('manual-' + hashlib.sha256(str(folder.resolve()).encode()).hexdigest()[:12], folder, 'manual'))
            else:
                with self.status_lock:
                    self.status['warning'] = 'library_check_warning'
        self.paths.logger.info('Screenshot folders detected: %d', len(roots))
        warn_missing = False
        with self.lock:
            if self.library_context != self._library_context():
                self.games = {}
                self.shot_index = {}
                self.allowed_roots = set()
            expected_ids = {appid for appid, _, _ in roots}
            if not steam or any(appid not in expected_ids for appid in self.games):
                warn_missing = True
            self.revision += 1
        if warn_missing:
            with self.status_lock:
                self.status['warning'] = 'library_check_warning'
        shots = failed = 0
        for n, (appid, folder, source) in enumerate(roots, 1):
            self._check()
            count = size = newest = 0
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        self._check()
                        if Path(entry.name).suffix.lower() not in IMAGE_EXTENSIONS or not entry.is_file():
                            continue
                        try:
                            stat = entry.stat()
                            count += 1
                            size += stat.st_size
                            newest = max(newest, stat.st_mtime)
                        except OSError:
                            failed += 1
                        if count % 100 == 0:
                            self._progress('scan', n - 1, len(roots), screenshots=shots + count, failed=failed)
                if count:
                    game = dict(appid=appid, name=folder.name if source == 'manual' else 'Game ' + appid, image='', count=count,
                        path=str(folder.resolve()), size=_human_size(size), favorite=False, latest=newest, source=source)
                    if appid in names:
                        game['local_name'] = names[appid]
                        self.metadata.setdefault(appid, {})['local_name'] = names[appid]
                    with self.lock:
                        self.games[appid] = game
                        self.allowed_roots.add(folder.resolve())
                        self.revision += 1
                    self._index_folder(appid, folder.resolve())
                    shots += count
                else:
                    with self.lock:
                        self.games.pop(appid, None)
                        self.shot_index.pop(appid, None)
            except OSError as exc:
                failed += 1
                self.paths.logger.warning('Screenshot scan app=%s error=%s', appid, type(exc).__name__)
            self._progress('scan', n, len(roots), screenshots=shots, success=n - failed, failed=failed)
        self.paths.logger.info('Screenshot scan complete: games=%d screenshots=%d; artwork cache read', len(self.games), shots)
        with self.lock:
            for appid in set(self.games) - expected_ids:
                self.games.pop(appid, None)
                self.shot_index.pop(appid, None)
            self.allowed_roots = {Path(g['path']) for g in self.games.values()}
            self.revision += 1
            _atomic_json(self.metadata_file, self.metadata)
        self.save_library()
        if self.window:
            self.start_live(steam / 'userdata' / selected / '760/remote' if steam and selected else None)
        return self._ok(games=[self._display_game(g) for g in self.games.values()], accounts=accounts)

    def _display_game(self, game, verify_art=True):
        game = dict(game)
        appid, language = game['appid'], self.settings['language']
        meta = self.metadata.get(appid, {})
        variants = meta.get('localized', {})
        variants = variants if isinstance(variants, dict) else {}
        local = variants.get(language, {})
        local = local if isinstance(local, dict) else {}
        game['name'] = local.get('name') or meta.get('local_name') or game.get('local_name') or meta.get('name') or game['name']
        game['favorite'] = bool(meta.get('favorite'))
        game['hidden'] = appid in self.settings.get('hidden_appids', [])
        game['unavailable'] = bool(local.get('unavailable') or local.get('placeholder')) if appid.isdigit() else False
        game['image'] = ''
        game['artwork_key'] = ''
        for path in ((self.artwork.path(appid, language), self.artwork.path(appid, 'default')) if appid.isdigit() else ()):
            try:
                if (self.artwork.valid(path) if verify_art else path.is_file()):
                    game['artwork_key'] = path.relative_to(self.paths.cache).as_posix() + ':' + str(path.stat().st_mtime_ns)
                    break
            except OSError:
                pass
        return game

    def get_artwork(self, appid, key):
        if appid not in self.games:
            return self._ok(image='')
        game = self._display_game(self.games[appid])
        if not game['artwork_key'] or game['artwork_key'] != key:
            return self._ok(image='')
        path = self.paths.cache / key.split(':')[0]
        try:
            return self._ok(image='data:image/jpeg;base64,' + base64.b64encode(path.read_bytes()).decode('ascii'))
        except OSError:
            return self._ok(image='')

    def set_language(self, language):
        result = super().set_language(language)
        if result['ok']:
            self.revision += 1
        return result

    def toggle_favorite(self, appid):
        with self.lock:
            result = super().toggle_favorite(appid)
            if result['ok']:
                self.revision += 1
            return result

    def _fetch(self, url, image=False, method='GET', headers=None, transport=None):
        """HTTP GET/HEAD/条件付きGETを実行し、バイト列とレスポンスメタ情報を返す。"""
        method = str(method or 'GET').upper()
        parts = urlsplit(url)
        host = parts.hostname or ''
        if parts.scheme != 'https' or not any(host == domain or host.endswith('.' + domain) for domain in
                ('steampowered.com', 'steamstatic.com', 'steamcdn-a.akamaihd.net', 'akamai.steamstatic.com')):
            raise ValueError('Untrusted Steam URL')
        req_headers = {'User-Agent': 'SSSM/' + __version__, 'Accept': 'image/*' if image else 'application/json'}
        if headers:
            req_headers.update(headers)
        request = urllib.request.Request(url, headers=req_headers, method=method)
        self.paths.logger.debug('Steam communication start method=%s url=%s', method, url)
        limit = 3 * 1024 * 1024 if image else 2 * 1024 * 1024
        active_transport = transport or self.transport
        with active_transport.open(url, dict(request.header_items()), method=method) as response:
            status = response.status
            content_type = response.headers.get('Content-Type', '') or ''
            meta = {
                'status': status,
                'etag': response.headers.get('ETag', '') or '',
                'last_modified': response.headers.get('Last-Modified', '') or '',
            }
            self.paths.logger.debug('HTTP response method=%s status=%s type=%s', method, status, content_type)
            # HEADおよび304 Not Modifiedは空ボディ応答を正常として扱う
            if method == 'HEAD':
                if status not in (200, 304):
                    raise ValueError('Unexpected HEAD response status')
                if hasattr(response, 'read'):
                    response.read()
                return b'', meta
            if status == 304:
                if hasattr(response, 'read'):
                    response.read()
                return b'', meta
            if status != 200 or (image and not content_type.lower().startswith('image/')):
                raise ValueError('Unexpected response status/content-type')
            chunks, size, deadline = [], 0, time.monotonic() + DOWNLOAD_DEADLINE_SECONDS
            while True:
                self._check()
                if time.monotonic() > deadline:
                    raise TimeoutError('Response deadline')
                chunk = response.read1(min(65536, limit + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                if size > limit:
                    raise ValueError('Response too large')
            if image and size == 0:
                raise ValueError('Empty image response')
        return b''.join(chunks), meta

    def _download(self, url, image=False):
        self._last_http_meta = None
        data, meta = self._fetch(url, image=image, method='GET')
        self._last_http_meta = meta
        return data

    def _fetch_store_batch(self, appids, language):
        """IStoreBrowseService/GetItems/v1 で複数AppIDのタイトル・最新アセットを一括取得する。"""
        results = {}
        numeric_ids = [aid for aid in appids if str(aid).isdigit()]
        if not numeric_ids:
            return results, False, ''
        country = STEAM_COUNTRY.get(language, 'US')
        steam_lang = STEAM_LANG[language]
        for start in range(0, len(numeric_ids), GETITEMS_BATCH_SIZE):
            self._check()
            chunk = numeric_ids[start:start + GETITEMS_BATCH_SIZE]
            requested = set(chunk)
            payload_req = {
                'ids': [{'appid': int(aid)} for aid in chunk],
                'context': {'language': steam_lang, 'country_code': country},
                'data_request': {'include_assets': True},
            }
            encoded = quote(json.dumps(payload_req, separators=(',', ':')), safe='')
            url = f'https://api.steampowered.com/IStoreBrowseService/GetItems/v1/?input_json={encoded}'
            with self.status_lock:
                self.status.update(appid=chunk[0], language=language)
            try:
                raw = self.network.request(url, image=False, batch=True)
                parsed = json.loads(raw)
            except Cancelled:
                raise
            except Exception as exc:
                kind = failure_kind(exc)
                self.paths.logger.warning('GetItems batch failed start=%d count=%d kind=%s error=%s', start, len(chunk), kind, type(exc).__name__)
                # 通信エラー・429・5xx・403等はappdetailsへ二重リトライせず即座に中断してSteam負荷と待ち時間を防ぐ
                if kind in ('rate_limited', 'network_error', 'server_error', 'forbidden'):
                    return results, True, kind
                if start == 0 and not results:
                    return {}, False, ''
                continue
            response = parsed.get('response') if isinstance(parsed, dict) else None
            if not isinstance(response, dict) or not isinstance(response.get('store_items'), list):
                # 旧appdetails形式モック等ではバッチ非対応とみなしてフォールバックへ委譲する
                if start == 0 and not results:
                    return {}, False, ''
                continue
            for item in response['store_items']:
                if not isinstance(item, dict) or item.get('success') != 1:
                    continue
                aid = str(item.get('appid') or '')
                if aid not in requested:
                    continue
                assets = item.get('assets') if isinstance(item.get('assets'), dict) else {}
                results[aid] = {
                    'name': item.get('name') or '',
                    'header_image': _getitems_header_url(item),
                    'last_modified': assets.get('last_modified') or 0,
                }
        return results, True, ''

    def _download_art_worker(self, url, default_url, target, fallback_target, appid, language, transport):
        """スレッド専用transportで単一ゲームのアートワークを並列取得・保存する。"""
        try:
            self._check()
            try:
                data, meta = self._fetch(url, image=True, method='GET', transport=transport)
                self._write_art_bytes(data, target)
                return {
                    'ok': True, 'fallback': False, 'placeholder': False,
                    'url': url, 'meta': meta,
                }
            except Cancelled:
                raise
            except Exception as exc:
                if failure_kind(exc) != 'not_found':
                    raise
                self.paths.logger.warning('Artwork failure app=%s language=%s url=%s http=%s error=%s destination=%s fallback=attempt',
                    appid, language, url, getattr(exc, 'code', 'none'), type(exc).__name__, target.name)
                if not default_url or default_url == url:
                    return {'ok': True, 'fallback': True, 'placeholder': True, 'url': url, 'meta': {}}
                try:
                    data, meta = self._fetch(default_url, image=True, method='GET', transport=transport)
                    self._write_art_bytes(data, fallback_target)
                    return {
                        'ok': True, 'fallback': True, 'placeholder': False,
                        'url': default_url, 'meta': meta,
                    }
                except Exception as fallback_exc:
                    if failure_kind(fallback_exc) != 'not_found':
                        raise
                    return {'ok': True, 'fallback': True, 'placeholder': True, 'url': default_url, 'meta': {}}
        except Cancelled:
            raise
        except Exception as exc:
            return {'ok': False, 'error': exc, 'url': url}

    def _download_artwork_batch(self, jobs, language, counts, ordered_total, done_base):
        """CDN画像ダウンロードを有限並列で実行し、完了順にメタデータを安全に反映する。"""
        from .transport import SteamTransport
        local_store = threading.local()
        transports = []
        transports_lock = threading.Lock()
        consecutive_failures = 0
        circuit = ''
        dirty = 0

        def worker(job):
            if not hasattr(local_store, 'transport'):
                t = SteamTransport()
                local_store.transport = t
                with transports_lock:
                    transports.append(t)
            return job, self._download_art_worker(
                job['url'], job['default_url'], job['target'], job['fallback_target'],
                job['appid'], language, local_store.transport,
            )

        try:
            with ThreadPoolExecutor(max_workers=ARTWORK_DOWNLOAD_WORKERS, thread_name_prefix='SSSM-art') as pool:
                pending = {pool.submit(worker, job): job for job in jobs}
                completed = done_base
                for future in as_completed(pending):
                    self._check()
                    completed += 1
                    job, res = future.result()
                    appid = job['appid']
                    local = job['local']
                    if res['ok']:
                        now_ts = time.time()
                        local['artwork_url'] = res['url']
                        if not res['placeholder']:
                            local['artwork_etag'] = res['meta'].get('etag', '')
                            local['artwork_last_modified'] = res['meta'].get('last_modified', '')
                            if job.get('asset_lm'):
                                local['artwork_asset_lm'] = job['asset_lm']
                        local['artwork_checked_at'] = now_ts
                        local['updated'] = now_ts
                        local['fallback'] = bool(job['fallback_flag'] or res['fallback'])
                        local['placeholder'] = bool(res['placeholder'])
                        with self.lock:
                            self.metadata.setdefault(appid, {}).setdefault('localized', {})[language] = local
                            self.revision += 1
                        dirty += 1
                        outcome = 'fallback' if local['fallback'] else 'success'
                        counts[outcome] += 1
                        consecutive_failures = 0
                        self.paths.logger.info('HTTP app=%s language=%s final=%s fallback=%s', appid, language, outcome,
                            'placeholder' if local['placeholder'] else 'default' if local['fallback'] else 'none')
                    else:
                        exc = res['error']
                        counts['failed'] += 1
                        kind = failure_kind(exc)
                        if kind in ('network_error', 'server_error'):
                            consecutive_failures += 1
                        else:
                            consecutive_failures = 0
                        if kind == 'rate_limited' or consecutive_failures >= 5:
                            circuit = kind
                            with self.status_lock:
                                self.status['issue'] = kind
                                self.status['offline'] = (kind == 'network_error')
                        self.paths.logger.warning('Artwork batch failure app=%s language=%s url=%s kind=%s error=%s',
                            appid, language, res['url'], kind, type(exc).__name__)
                    if dirty >= METADATA_SAVE_INTERVAL:
                        with self.lock:
                            _atomic_json(self.metadata_file, self.metadata)
                        dirty = 0
                    self._progress('metadata', completed, ordered_total, **counts)
                    if circuit:
                        for rest in pending:
                            rest.cancel()
                        break
        finally:
            if dirty:
                with self.lock:
                    _atomic_json(self.metadata_file, self.metadata)
            for t in transports:
                t.close()
        return circuit

    def _write_art_bytes(self, data, target):
        """受信した画像バイト列をデコード検証したうえで原子的置換保存する。"""
        try:
            with Image.open(io.BytesIO(data)) as image:
                image.load()
                image.thumbnail((640, 360))
                rgb = image.convert('RGB')
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError) as exc:
            # 破損画像エラーはネットワーク障害と明確に分離する
            raise CorruptImageError(str(exc)) from exc
        temp = target.with_suffix('.tmp')
        rgb.save(temp, 'JPEG', quality=88)
        os.replace(temp, target)
        self.paths.logger.debug('Artwork saved: %s', target.name)

    def _save_art(self, url, target):
        self._last_http_meta = None
        data = self.network.request(url, image=True)
        meta = dict(self._last_http_meta or {})
        self._write_art_bytes(data, target)
        return meta

    def refresh_metadata(self, language=None, force=False, artwork_only=False):
        language = language if language in STEAM_LANG else self.settings['language']
        ids = [appid for appid, g in self.games.items() if g['source'] == 'steam']
        counts = dict(success=0, failed=0, cached=0, fallback=0)
        consecutive_failures = 0
        circuit = ''
        stale_checks = 0
        now = time.time()
        self.paths.logger.info('Steam communication start: language=%s candidates=%d force=%s', language, len(ids), force)
        initial_sync = not any(isinstance(m.get('localized'), dict) and m['localized'] for m in self.metadata.values())
        with self.status_lock:
            self.status['initial'] = initial_sync

        # 対象分類: 未取得/破損(priority)、TTL超過(stale)、TTL内キャッシュ(fresh)
        priority_ids, image_only_ids, stale_list, fresh_ids = [], [], [], []
        for appid in ids:
            meta = self.metadata.get(appid, {})
            variants = meta.get('localized', {}) if isinstance(meta.get('localized'), dict) else {}
            old = variants.get(language, {})
            old = old if isinstance(old, dict) else {}
            target = self.artwork.path(appid, language)
            fallback_target = self.artwork.path(appid, 'default')
            negative = now - old.get('updated', 0) < 86400 and (old.get('unavailable') or old.get('placeholder'))
            art_valid = self.artwork.valid(target) or (old.get('fallback') and self.artwork.valid(fallback_target))
            has_entry = (old.get('name') or negative) and (art_valid or (negative and old.get('placeholder')))
            if not force and has_entry:
                checked_at = old.get('artwork_checked_at', old.get('updated', 0))
                if (now - checked_at >= ARTWORK_REFRESH_TTL) and not (negative and old.get('placeholder')):
                    stale_list.append((checked_at, appid))
                else:
                    fresh_ids.append(appid)
            elif not force and old.get('header_image') and (artwork_only or old.get('name')):
                # 画像欠損・破損のみでURLとタイトルが既知のゲームはStore API呼び出しを節約して直接画像だけ取得する
                image_only_ids.append(appid)
            else:
                priority_ids.append(appid)
        stale_list.sort(key=lambda item: item[0])
        stale_ids = [appid for _, appid in stale_list]

        if force:
            batch_targets = list(ids)
            fresh_ids = []
            image_only_ids = []
            priority_set = set(ids)
        else:
            batch_targets = priority_ids + stale_ids
            priority_set = set(priority_ids)

        ordered_total = len(ids)
        self._progress('metadata', 0, ordered_total, **counts)

        # 1) 高速バッチAPI(IStoreBrowseService/GetItems/v1)で全対象ゲームのタイトル・最新画像URLを一括確認
        batch_data, batch_supported, batch_error = ({}, False, '')
        if batch_targets:
            batch_data, batch_supported, batch_error = self._fetch_store_batch(batch_targets, language)
        elif image_only_ids:
            batch_supported = True

        if batch_supported:
            done = 0
            # TTL内の最新キャッシュは通信ゼロで維持
            counts['cached'] += len(fresh_ids)
            done += len(fresh_ids)
            self._progress('metadata', done, ordered_total, **counts)

            if batch_error:
                with self.status_lock:
                    self.status['issue'] = batch_error
                    self.status['offline'] = (batch_error == 'network_error' and len(batch_targets) >= 3)
                # すでに取得済みのバッチ分以外は失敗（キャッシュ保持）として計上し、二重リトライしない
                remaining_after_error = [aid for aid in batch_targets if aid not in batch_data]
                batch_targets = [aid for aid in batch_targets if aid in batch_data]
                counts['failed'] += len(remaining_after_error) + len(image_only_ids)
                done += len(remaining_after_error) + len(image_only_ids)
                image_only_ids = []
                self._progress('metadata', done, ordered_total, **counts)

            download_jobs = []
            fallback_ids = []
            dirty = 0

            # 画像欠損・破損のみでメタデータ既知のゲームはStore APIなしで直接DLキューへ積む
            for appid in image_only_ids:
                meta = self.metadata.setdefault(appid, {})
                variants = meta.setdefault('localized', {})
                old = variants.get(language, {}) if isinstance(variants.get(language), dict) else {}
                local = dict(old)
                default_url = f'https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg'
                target_url = old.get('header_image') or meta.get('header_image') or default_url
                download_jobs.append({
                    'appid': appid,
                    'url': target_url,
                    'default_url': default_url,
                    'target': self.artwork.path(appid, language),
                    'fallback_target': self.artwork.path(appid, 'default'),
                    'local': local,
                    'asset_lm': old.get('artwork_asset_lm') or 0,
                    'fallback_flag': False,
                })

            for appid in batch_targets:
                self._check()
                meta = self.metadata.setdefault(appid, {})
                variants = meta.setdefault('localized', {})
                if not isinstance(variants, dict):
                    variants = meta['localized'] = {}
                old = variants.get(language, {})
                old = old if isinstance(old, dict) else {}
                target = self.artwork.path(appid, language)
                fallback_target = self.artwork.path(appid, 'default')
                art_valid = self.artwork.valid(target) or (old.get('fallback') and self.artwork.valid(fallback_target))
                saved_url = old.get('artwork_url') or old.get('header_image') or meta.get('header_image') or ''
                item = batch_data.get(appid)
                if not item:
                    # 未取得・破損分のみappdetailsフォールバックへ回し、既存キャッシュ済みは不要通信しない
                    if appid in priority_set or force:
                        fallback_ids.append(appid)
                    else:
                        local = dict(old)
                        local['artwork_checked_at'] = time.time()
                        with self.lock:
                            variants[language] = local
                        dirty += 1
                        counts['cached'] += 1
                        done += 1
                        self._progress('metadata', done, ordered_total, **counts)
                    continue

                local = dict(old)
                local['placeholder'] = False
                if item.get('name') and not (artwork_only and old.get('name')):
                    local['name'] = item['name']
                local['unavailable'] = not bool(local.get('name'))
                default_url = f'https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg'
                new_url = item.get('header_image') or old.get('header_image') or meta.get('header_image') or default_url
                local['header_image'] = new_url
                new_lm = item.get('last_modified') or 0
                old_lm_ts = old.get('artwork_asset_lm') or 0
                url_changed = bool(saved_url and new_url != saved_url)
                lm_changed = bool(new_lm and old_lm_ts and new_lm != old_lm_ts)
                missing_validator = not _has_artwork_validator(old)

                if not force and art_valid and not url_changed and not lm_changed and not missing_validator:
                    # 画像URLもlast_modifiedも変化していないため再ダウンロード不要
                    local['artwork_url'] = new_url
                    if new_lm:
                        local['artwork_asset_lm'] = new_lm
                    local['artwork_checked_at'] = time.time()
                    with self.lock:
                        variants[language] = local
                        self.revision += 1
                    dirty += 1
                    counts['cached'] += 1
                    done += 1
                    self._progress('metadata', done, ordered_total, **counts)
                    continue

                # URL変化・last_modified変化・未取得・旧データ(検証子なし)・強制更新は並列CDN DLキューへ積む
                with self.lock:
                    variants[language] = local
                    self.revision += 1
                dirty += 1
                download_jobs.append({
                    'appid': appid,
                    'url': new_url,
                    'default_url': default_url,
                    'target': target,
                    'fallback_target': fallback_target,
                    'local': local,
                    'asset_lm': new_lm,
                    'fallback_flag': not bool(item.get('header_image')),
                })

            if dirty:
                with self.lock:
                    _atomic_json(self.metadata_file, self.metadata)

            if download_jobs:
                if len(download_jobs) == 1:
                    # 1件のみの場合はスレッドプールを作らず既存経路で直接ダウンロードする
                    job = download_jobs[0]
                    appid = job['appid']
                    local = job['local']
                    try:
                        try:
                            art_meta = self._save_art(job['url'], job['target'])
                            res_url = job['url']
                            res_fb = False
                            res_ph = False
                        except Cancelled:
                            raise
                        except Exception as exc:
                            if failure_kind(exc) != 'not_found':
                                raise
                            if not job['default_url'] or job['default_url'] == job['url']:
                                art_meta, res_url, res_fb, res_ph = {}, job['url'], True, True
                            else:
                                try:
                                    art_meta = self._save_art(job['default_url'], job['fallback_target'])
                                    res_url, res_fb, res_ph = job['default_url'], True, False
                                except Exception as fb_exc:
                                    if failure_kind(fb_exc) != 'not_found':
                                        raise
                                    art_meta, res_url, res_fb, res_ph = {}, job['default_url'], True, True
                        now_ts = time.time()
                        local['artwork_url'] = res_url
                        if not res_ph:
                            local['artwork_etag'] = art_meta.get('etag', '')
                            local['artwork_last_modified'] = art_meta.get('last_modified', '')
                            if job.get('asset_lm'):
                                local['artwork_asset_lm'] = job['asset_lm']
                        local['artwork_checked_at'] = now_ts
                        local['updated'] = now_ts
                        local['fallback'] = bool(job['fallback_flag'] or res_fb)
                        local['placeholder'] = bool(res_ph)
                        with self.lock:
                            self.metadata.setdefault(appid, {}).setdefault('localized', {})[language] = local
                            _atomic_json(self.metadata_file, self.metadata)
                            self.revision += 1
                        counts['fallback' if local['fallback'] else 'success'] += 1
                    except Cancelled:
                        raise
                    except Exception as exc:
                        counts['failed'] += 1
                        kind = failure_kind(exc)
                        if kind == 'rate_limited':
                            circuit = kind
                            with self.status_lock:
                                self.status['issue'] = kind
                                self.status['offline'] = False
                        self.paths.logger.warning('Artwork download failure app=%s language=%s url=%s kind=%s error=%s',
                            appid, language, job['url'], kind, type(exc).__name__)
                    done += 1
                    self._progress('metadata', done, ordered_total, **counts)
                else:
                    circuit = self._download_artwork_batch(download_jobs, language, counts, ordered_total, done)
                    done += len(download_jobs)

            if batch_error or not fallback_ids or circuit:
                if circuit and fallback_ids:
                    counts['failed'] += len(fallback_ids)
                    self._progress('metadata', ordered_total, ordered_total, **counts)
                return self._ok(completed=counts['success'], **counts)
            # GetItems未収載の未取得ゲームのみ従来のappdetails経路で補完する
            ordered_ids = fallback_ids
            done_offset = ordered_total - len(ordered_ids)
        else:
            ordered_ids = ids if force else (priority_ids + image_only_ids + stale_ids + fresh_ids)
            done_offset = 0

        for idx, appid in enumerate(ordered_ids, 1):
            n = done_offset + idx
            self._check()
            with self.status_lock:
                self.status.update(appid=appid, language=language)
            meta = self.metadata.setdefault(appid, {})
            variants = meta.setdefault('localized', {})
            if not isinstance(variants, dict):
                variants = meta['localized'] = {}
            old = variants.get(language, {})
            old = old if isinstance(old, dict) else {}
            target = self.artwork.path(appid, language)
            fallback_target = self.artwork.path(appid, 'default')
            now = time.time()
            negative = now - old.get('updated', 0) < 86400 and (old.get('unavailable') or old.get('placeholder'))
            art_valid = self.artwork.valid(target) or (old.get('fallback') and self.artwork.valid(fallback_target))
            checked_at = old.get('artwork_checked_at', old.get('updated', 0))
            is_stale = (now - checked_at) >= ARTWORK_REFRESH_TTL
            has_cached_entry = (old.get('name') or negative) and (art_valid or (negative and old.get('placeholder')))

            if not force and has_cached_entry and (not is_stale or stale_checks >= MAX_STALE_ARTWORK_CHECKS):
                counts['cached'] += 1
                self._progress('metadata', n, ordered_total, **counts)
                continue
            if circuit:
                counts['failed'] += 1
                self.paths.logger.info('HTTP app=%s language=%s final=deferred reason=%s cache=retained', appid, language, circuit)
                self._progress('metadata', n, ordered_total, **counts)
                continue

            stale_probe = bool(not force and has_cached_entry and is_stale)
            if stale_probe:
                stale_checks += 1

            # 旧型フラットgames.json互換のため、artwork_url未記録時はoldおよびトップレベルheader_imageを参照する
            saved_url = old.get('artwork_url') or old.get('header_image') or meta.get('header_image') or ''
            url = f'https://store.steampowered.com/api/appdetails?appids={appid}&l={STEAM_LANG[language]}'
            try:
                # 契機C(未取得/破損)かつ最近取得済みURLがある場合はStore通信を節約する。force=True時は必ず再確認する。
                if not force and not stale_probe and old.get('header_image') and (artwork_only or old.get('name')):
                    data = old
                else:
                    try:
                        payload = json.loads(self.network.request(url))
                    except Exception as exc:
                        if failure_kind(exc) != 'not_found':
                            raise
                        payload = {}
                    record = payload.get(appid, {})
                    data = record.get('data', {}) if record.get('success') else {}

                local = dict(old)
                local['placeholder'] = False
                if data.get('name') and not (artwork_only and old.get('name')):
                    local['name'] = data['name']
                local['unavailable'] = not bool(local.get('name'))
                new_url = data.get('header_image') or old.get('header_image') or meta.get('header_image') or f'https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg'
                local['header_image'] = new_url
                # アートワーク取得に失敗しても取得済みの言語別タイトルは先に保存する
                with self.lock:
                    variants[language] = local
                    _atomic_json(self.metadata_file, self.metadata)
                    self.revision += 1

                url = new_url
                url_changed = bool(saved_url and new_url != saved_url)
                needs_download = False

                if stale_probe and art_valid and not url_changed and saved_url:
                    old_etag = old.get('artwork_etag', '')
                    old_lm = old.get('artwork_last_modified', '')
                    # 旧バージョンから引き継いだ検証子なしキャッシュはHEADだけで最新扱いせず再取得して基準を記録する
                    if not old_etag and not old_lm:
                        needs_download = True
                    else:
                        # 契機B: URLが同一のためHEAD（405/501時は条件付きGET）で更新有無を確認する
                        head_done = False
                        try:
                            _, head_meta = self.network.request(new_url, image=True, method='HEAD', return_meta=True)
                            resp_etag = head_meta.get('etag', '')
                            resp_lm = head_meta.get('last_modified', '')
                            if (old_etag and resp_etag and resp_etag != old_etag) or (old_lm and resp_lm and resp_lm != old_lm):
                                needs_download = True
                            elif not resp_etag and not resp_lm:
                                needs_download = True
                            else:
                                if resp_etag:
                                    local['artwork_etag'] = resp_etag
                                if resp_lm:
                                    local['artwork_last_modified'] = resp_lm
                                head_done = True
                        except Cancelled:
                            raise
                        except Exception as head_exc:
                            if isinstance(head_exc, HTTPError) and head_exc.code in (405, 501):
                                cond_headers = {}
                                if old_etag:
                                    cond_headers['If-None-Match'] = old_etag
                                if old_lm:
                                    cond_headers['If-Modified-Since'] = old_lm
                                if cond_headers:
                                    body, cond_meta = self.network.request(new_url, image=True, method='GET', headers=cond_headers, return_meta=True)
                                    if cond_meta.get('status') == 200 and body:
                                        self._write_art_bytes(body, target)
                                        local['artwork_url'] = new_url
                                        local['artwork_etag'] = cond_meta.get('etag', '')
                                        local['artwork_last_modified'] = cond_meta.get('last_modified', '')
                                        local['artwork_checked_at'] = time.time()
                                        local['updated'] = local['artwork_checked_at']
                                        local['fallback'] = not bool(data.get('header_image'))
                                        with self.lock:
                                            variants[language] = local
                                            _atomic_json(self.metadata_file, self.metadata)
                                            self.revision += 1
                                        counts['success'] += 1
                                        consecutive_failures = 0
                                        self._progress('metadata', n, ordered_total, **counts)
                                        continue
                                    if cond_meta.get('etag'):
                                        local['artwork_etag'] = cond_meta['etag']
                                    if cond_meta.get('last_modified'):
                                        local['artwork_last_modified'] = cond_meta['last_modified']
                                head_done = True
                            elif failure_kind(head_exc) != 'not_found':
                                raise
                            else:
                                head_done = True

                        if head_done and not needs_download:
                            local['artwork_url'] = new_url
                            local['artwork_checked_at'] = time.time()
                            with self.lock:
                                variants[language] = local
                                _atomic_json(self.metadata_file, self.metadata)
                            counts['cached'] += 1
                            consecutive_failures = 0
                            self._progress('metadata', n, ordered_total, **counts)
                            continue

                try:
                    if force or url_changed or needs_download or not art_valid or (stale_probe and not saved_url):
                        art_meta = self._save_art(url, target)
                        local['artwork_url'] = url
                        local['artwork_etag'] = art_meta.get('etag', '')
                        local['artwork_last_modified'] = art_meta.get('last_modified', '')
                    else:
                        local['artwork_url'] = url
                    local['artwork_checked_at'] = time.time()
                    local['fallback'] = not bool(data.get('header_image'))
                except Cancelled:
                    raise
                except Exception as exc:
                    if failure_kind(exc) != 'not_found':
                        raise
                    self.paths.logger.warning('Artwork failure app=%s language=%s url=%s http=%s error=%s destination=%s fallback=attempt',
                        appid, language, url, getattr(exc, 'code', 'none'), type(exc).__name__, target.name)
                    url = f'https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg'
                    try:
                        if url == local['header_image']:
                            raise exc
                        art_meta = self._save_art(url, fallback_target)
                        local['artwork_url'] = url
                        local['artwork_etag'] = art_meta.get('etag', '')
                        local['artwork_last_modified'] = art_meta.get('last_modified', '')
                        local['artwork_checked_at'] = time.time()
                    except Exception as fallback_exc:
                        if failure_kind(fallback_exc) != 'not_found':
                            raise
                        local['placeholder'] = True
                        local['artwork_checked_at'] = time.time()
                    local['fallback'] = True
                local['updated'] = time.time()
                with self.lock:
                    variants[language] = local
                    _atomic_json(self.metadata_file, self.metadata)
                    self.revision += 1
                outcome = 'fallback' if local['fallback'] else 'success'
                counts[outcome] += 1
                self.paths.logger.info('HTTP app=%s language=%s final=%s fallback=%s', appid, language, outcome,
                    'placeholder' if local['placeholder'] else 'default' if local['fallback'] else 'none')
                consecutive_failures = 0
            except Cancelled:
                raise
            except Exception as exc:
                counts['failed'] += 1
                kind = failure_kind(exc)
                # 破損画像(corrupt_image)はオフライン誤爆を防ぐため連続失敗数へ加算しない
                if kind in ('network_error', 'server_error'):
                    consecutive_failures += 1
                else:
                    consecutive_failures = 0
                if kind == 'rate_limited':
                    circuit = kind
                    with self.status_lock:
                        self.status['issue'] = kind
                        self.status['offline'] = False
                elif consecutive_failures >= 3:
                    circuit = kind
                    with self.status_lock:
                        self.status['issue'] = kind
                        self.status['offline'] = (kind == 'network_error')
                elif consecutive_failures == 2 and idx < len(ordered_ids):
                    # 2連続の通信/サーバーエラー時は次アイテム前に追加クールダウンを挟む
                    self.network.wait(15, 'retry_wait')
                self.paths.logger.warning('Steam failure app=%s language=%s url=%s http=%s kind=%s error=%s destination=%s fallback=%s',
                    appid, language, url, getattr(exc, 'code', 'none'), kind, type(exc).__name__, target.name,
                    'cache' if target.is_file() or fallback_target.is_file() else 'placeholder')
            self._progress('metadata', n, ordered_total, **counts)
        return self._ok(completed=counts['success'], **counts)

    def refresh_thumbnails(self):
        self._clear_thumb_queue()
        sources = []
        for game in list(self.games.values()):
            root = Path(game['path'])
            try:
                sources.extend((root, p) for p in root.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS)
            except OSError:
                pass
        success = failed = 0
        for n, (root, source) in enumerate(sources, 1):
            self._check()
            try:
                target = self._thumbnail_path(root.resolve(), source.name, source.stat().st_mtime)
                with self.thumb_lock:
                    with Image.open(source) as image:
                        image.thumbnail((640, 360))
                        temporary = target.with_suffix('.tmp')
                        image.convert('RGB').save(temporary, 'JPEG', quality=82)
                    os.replace(temporary, target)
                success += 1
            except (OSError, ValueError):
                failed += 1
            self._progress('thumbnails', n, len(sources), success=success, failed=failed)
        return self._ok(completed=success, cache=self.cache_stats())

    def clear_cache(self, kind):
        if kind not in ('current', 'artwork', 'metadata', 'thumbnails', 'all'):
            return self._error('invalid_cache_kind', 'Invalid cache type')
        language = self.settings['language']
        if kind in ('thumbnails', 'all'):
            # サムネイル削除前にバックグラウンド生成キューを停止・排他同期する
            self._clear_thumb_queue()
            self.thumb_cancel.set()
        try:
            if kind in ('thumbnails', 'all'):
                with self.thumb_lock:
                    thumb_targets = [p for p in self.paths.thumbnails.rglob('*') if p.is_file()]
                    failed = 0
                    for n, path in enumerate(thumb_targets, 1):
                        self._check()
                        try:
                            path.resolve().relative_to(self.paths.cache.resolve())
                            path.unlink()
                        except (OSError, ValueError):
                            failed += 1
                        self._progress('clear', n, len(thumb_targets), success=n - failed, failed=failed)
                    if kind == 'thumbnails':
                        self.revision += 1
                        return self._ok(cache=self.cache_stats())
            targets = []
            if kind in ('current', 'artwork', 'all'):
                scope = self.artwork.root / language if kind == 'current' else self.artwork.root
                targets += list(scope.rglob('*.jpg'))
                targets += list(self.paths.metadata.glob(f'*_{language}.jpg' if kind == 'current' else '*.jpg'))
            failed = 0
            for n, path in enumerate(targets, 1):
                self._check()
                try:
                    # シンボリックリンクやジャンクション経由でユーザー画像を誤削除しないようキャッシュ配下を検証する
                    path.resolve().relative_to(self.paths.cache.resolve())
                    path.unlink()
                except (OSError, ValueError):
                    failed += 1
                self._progress('clear', n, len(targets), success=n - failed, failed=failed)
            if kind in ('metadata', 'all'):
                with self.lock:
                    self.metadata = {k: {'favorite': bool(v.get('favorite'))} for k, v in self.metadata.items()}
                    _atomic_json(self.metadata_file, self.metadata)
            if kind in ('current', 'artwork'):
                with self.lock:
                    for meta in self.metadata.values():
                        variants = meta.get('localized', {})
                        if isinstance(variants, dict):
                            for lang, local in variants.items():
                                if isinstance(local, dict) and (kind == 'artwork' or lang == language):
                                    local['updated'] = 0
                                    local['artwork_checked_at'] = 0
                                    local['fallback'] = False
                                    local['placeholder'] = False
                    _atomic_json(self.metadata_file, self.metadata)
            if kind == 'all':
                (self.paths.data / 'clear-webview-next-start').write_text('User requested cache clear', encoding='utf-8')
            self.revision += 1
            return self._ok(cache=self.cache_stats())
        finally:
            if kind in ('thumbnails', 'all'):
                self.thumb_cancel.clear()

    def cache_stats(self):
        files = []
        for folder in (self.paths.cache, self.paths.webview):
            for p in folder.rglob('*'):
                try:
                    if p.is_file():
                        files.append((p, p.stat()))
                except OSError:
                    pass
        size = sum(s.st_size for _, s in files)
        languages = {lang: _human_size(sum(s.st_size for p, s in files if p.name.endswith('_' + lang + '.jpg') or p.parent == self.artwork.root / lang)) for lang in STEAM_LANG}
        return dict(path=str(self.paths.cache), size=_human_size(size), bytes=size, files=len(files),
            thumbnails=sum(p.parent == self.paths.thumbnails for p, _ in files), metadata=len(self.metadata),
            artwork=sum(p.suffix == '.jpg' and (p.parent == self.paths.metadata or self.artwork.root in p.parents) for p, _ in files),
            webview=_human_size(sum(s.st_size for p, s in files if self.paths.webview in p.parents)), languages=languages,
            updated=time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(max((s.st_mtime for _, s in files), default=0))) if files else '')
