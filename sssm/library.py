"""インメモリのスクリーンショット索引、Windows監視通知、オンデマンドサムネイル、およびローカル思い出機能。"""
from collections import OrderedDict
from datetime import datetime, date
from pathlib import Path
import json
import os
import random
import re
import threading
import time
from PIL import Image
from .backend import IMAGE_EXTENSIONS, IGNORED_APPIDS, _human_size, _safe_child, _atomic_json


def local_names(steam):
    """ローカルマニフェスト由来のゲーム名はフォールバック専用とし、UI言語の取得済みキャッシュには混ぜない。"""
    names = {}
    if not steam:
        return names
    libraries = {steam}
    try:
        text = (steam / 'steamapps/libraryfolders.vdf').read_text(encoding='utf-8', errors='replace')
        libraries.update(Path(p.replace('\\\\', '\\')) for p in re.findall(r'"path"\s+"([^"\r\n]+)"', text))
    except OSError:
        pass
    for library in libraries:
        for manifest in (library / 'steamapps').glob('appmanifest_*.acf'):
            try:
                text = manifest.read_text(encoding='utf-8', errors='replace')
                app = re.search(r'"appid"\s+"(\d+)"', text)
                name = re.search(r'"name"\s+"([^"\r\n]+)"', text)
                if app and name:
                    names[app[1]] = name[1]
            except OSError:
                pass
    return names


class LibraryMixin:
    def init_library(self):
        self.shot_index = {}
        self.library_revision = 0
        self.live_status = 'live_starting'
        self.live_watcher = None
        self.library_context = None
        self.cached_library = False
        self.startup_notice = ''
        self.cached_stats = dict(path=str(self.paths.cache), size='0 B', bytes=0,
            thumbnails=0, metadata=len(self.metadata), artwork=0, files=0, webview='0 B', languages={}, updated='')
        # サムネイル生成用の独立ロック・独立キュー（job_lockやself.lockと競合させない）
        self.thumb_lock = threading.RLock()
        self.thumb_queue_lock = threading.Lock()
        self.thumb_queue = OrderedDict()
        self.thumb_wake = threading.Event()
        self.thumb_cancel = threading.Event()
        self.thumb_stop = threading.Event()
        self.thumb_generation = 0
        self.thumb_thread = None

    def _ensure_thumb_worker(self):
        """オンデマンドサムネイル生成スレッドを必要時に起動する。"""
        if self.thumb_stop.is_set():
            return
        if self.thumb_thread is None or not self.thumb_thread.is_alive():
            self.thumb_thread = threading.Thread(target=self._thumb_worker, daemon=True, name='SSSM-thumbnails')
            self.thumb_thread.start()

    def _enqueue_thumbnails(self, items, priority=False):
        """未生成サムネイルを重複排除してバックグラウンドキューへ積む。"""
        if self.thumb_stop.is_set() or not items:
            return
        with self.thumb_queue_lock:
            gen = self.thumb_generation
            if priority:
                for appid, root, filename, modified, target in reversed(items):
                    key = (appid, filename)
                    self.thumb_queue[key] = (appid, root, filename, modified, target, gen)
                    self.thumb_queue.move_to_end(key, last=False)
            else:
                for appid, root, filename, modified, target in items:
                    key = (appid, filename)
                    if key not in self.thumb_queue:
                        self.thumb_queue[key] = (appid, root, filename, modified, target, gen)
            self._ensure_thumb_worker()
            self.thumb_wake.set()

    def _drop_queued_thumbnails(self, appid, filenames):
        """削除対象ファイルのサムネイル生成予約をキューから取り除く。"""
        with self.thumb_queue_lock:
            for filename in filenames:
                self.thumb_queue.pop((str(appid), filename), None)

    def _clear_thumb_queue(self):
        """世代番号を進めて既存のサムネイル生成キューを無効化する。"""
        with self.thumb_queue_lock:
            self.thumb_generation += 1
            self.thumb_queue.clear()

    def _thumb_worker(self):
        """1枚ずつthumb_lock下でサムネイルを原子的生成し、完了イベントをUIへPushする。"""
        while not self.thumb_stop.is_set():
            self.thumb_wake.wait(timeout=1.0)
            if self.thumb_stop.is_set():
                break
            with self.thumb_queue_lock:
                if not self.thumb_queue:
                    self.thumb_wake.clear()
                    continue
                _, (appid, root, filename, modified, target, gen) = self.thumb_queue.popitem(last=False)
            if self.thumb_stop.is_set() or self.thumb_cancel.is_set() or gen != self.thumb_generation:
                continue
            source = _safe_child(root, root / filename)
            if source is None or not source.is_file():
                continue
            ready = False
            with self.thumb_lock:
                if self.thumb_stop.is_set() or self.thumb_cancel.is_set() or gen != self.thumb_generation:
                    continue
                if target.is_file():
                    ready = True
                else:
                    temp = target.with_name(f"{target.stem}.{threading.get_ident()}.tmp")
                    try:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with Image.open(source) as image:
                            image.thumbnail((640, 360), Image.Resampling.LANCZOS)
                            if image.mode != 'RGB':
                                image = image.convert('RGB')
                            image.save(temp, 'JPEG', quality=82, optimize=True)
                        if self.thumb_stop.is_set() or self.thumb_cancel.is_set() or gen != self.thumb_generation:
                            temp.unlink(missing_ok=True)
                            continue
                        os.replace(temp, target)
                        ready = True
                    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                        try:
                            temp.unlink(missing_ok=True)
                        except OSError:
                            pass
            if ready and not self.thumb_stop.is_set() and not self.thumb_cancel.is_set() and gen == self.thumb_generation:
                self._emit_ui_event({
                    'type': 'thumbnail_ready',
                    'appid': appid,
                    'filename': filename,
                    'thumb_uri': target.as_uri(),
                })

    def queue_thumbnails(self, appid, filenames=None):
        """UI表示範囲などの未生成サムネイルを優先キューへ登録する。"""
        appid = str(appid)
        with self.lock:
            game = self.games.get(appid)
        if not game:
            return self._error('game_not_found', 'Game not found')
        root = Path(game['path']).resolve()
        if root not in self.allowed_roots:
            return self._error('path_not_allowed', 'Folder not allowed')
        entries = self.shot_index.get(appid)
        if entries is None:
            entries = self._index_folder(appid, root)
        items = []
        if filenames is not None:
            validated = self._validated_files(appid, filenames)
            if not validated:
                return self._error('invalid_file', 'One or more screenshot paths are invalid.')
            for path in validated[1]:
                shot = entries.get(path.name)
                if shot is None:
                    try:
                        stat = path.stat()
                        shot = {'filename': path.name, 'timestamp': stat.st_mtime}
                    except OSError:
                        continue
                thumb = self._thumbnail_path(root, shot['filename'], shot['timestamp'])
                if not thumb.is_file():
                    items.append((appid, root, shot['filename'], shot['timestamp'], thumb))
        else:
            for shot in sorted(entries.values(), key=lambda s: (s['timestamp'], s['filename']), reverse=True):
                thumb = self._thumbnail_path(root, shot['filename'], shot['timestamp'])
                if not thumb.is_file():
                    items.append((appid, root, shot['filename'], shot['timestamp'], thumb))
        if items:
            self._enqueue_thumbnails(items, priority=True)
        return self._ok(queued=len(items))

    def _library_context(self):
        return {key: self.settings.get(key) for key in ('steam_path', 'selected_account', 'manual_folders')}

    def restore_library(self):
        """起動時はSteamフォルダを直接走査せず、小さなローカルサマリのみを読み込む。"""
        try:
            saved = json.loads((self.paths.cache / 'library.json').read_text(encoding='utf-8'))
            if saved.get('schema') != 1 or saved.get('context') != self._library_context():
                return
            restored = {}
            for game in saved['games']:
                appid = game['appid']
                path = Path(game['path'])
                if game['source'] == 'steam' and appid.isdigit():
                    expected = Path(self.settings['steam_path']) / 'userdata' / str(self.settings['selected_account']) / '760/remote' / appid / 'screenshots'
                    valid = os.path.normcase(str(path)) == os.path.normcase(str(expected))
                else:
                    valid = game['source'] == 'manual' and str(path) in self.settings.get('manual_folders', [])
                if not valid or not path.is_absolute() or not isinstance(game['count'], int) or game['count'] < 0:
                    raise ValueError('Invalid library entry')
                if not isinstance(game['name'], str) or not isinstance(game['latest'], (int, float)):
                    raise ValueError('Invalid library summary')
                # スクリーンショットが0枚になったゲームは復元しない
                if game['count'] == 0:
                    continue
                restored[appid] = game
            self.games = restored
            self.allowed_roots = {Path(g['path']) for g in restored.values()}
            self.account_cache = saved.get('accounts', [])
            self.cached_stats.update(saved.get('cache', {}))
            self.library_context = self._library_context()
            self.cached_library = True
            self.revision += 1
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.startup_notice = 'library_check_warning'

    def save_library(self):
        try:
            with self.lock:
                _atomic_json(self.paths.cache / 'library.json', dict(schema=1, context=self._library_context(),
                    games=list(self.games.values()), accounts=self.account_cache, cache=self.cached_stats))
            self.library_context = self._library_context()
        except OSError:
            self.paths.logger.warning('Library summary could not be saved')

    def get_cache_stats(self):
        self.cached_stats = self.cache_stats()
        return self._ok(cache=self.cached_stats)

    def _prune_empty_game(self, appid):
        """スクリーンショットが0枚になったゲームを一覧・監視対象から除外する。"""
        with self.lock:
            removed = self.games.pop(appid, None) is not None
            self.shot_index.pop(appid, None)
            if removed:
                self.allowed_roots = {Path(g['path']).resolve() for g in self.games.values()}
                self.library_revision += 1
                self.revision += 1
        return removed

    def _index_folder(self, appid, root, prune_empty=False):
        entries = {}
        watcher = self.live_watcher
        pending = set()
        if watcher:
            with watcher.lock:
                pending = set(watcher.pending)
        try:
            for path in root.iterdir():
                if str(path) in pending:
                    old = self.shot_index.get(appid, {}).get(path.name)
                    if old:
                        entries[path.name] = old
                    continue
                if path.suffix.lower() not in IMAGE_EXTENSIONS or not path.is_file() or _safe_child(root, path) is None:
                    continue
                try:
                    stat = path.stat()
                    entries[path.name] = {'filename': path.name, 'timestamp': stat.st_mtime, 'size': stat.st_size, 'uri': path.as_uri()}
                except OSError:
                    continue
        except OSError:
            pass
        if prune_empty and not entries:
            self._prune_empty_game(appid)
            return entries
        with self.lock:
            changed = self.shot_index.get(appid) != entries
            self.shot_index[appid] = entries
            game = self.games.get(appid)
            if game:
                game.update(count=len(entries), size=_human_size(sum(x['size'] for x in entries.values())),
                            latest=max((x['timestamp'] for x in entries.values()), default=0))
                if changed:
                    self.library_revision += 1
                    game['shot_revision'] = self.library_revision
                    self.revision += 1
        return entries

    def list_screenshots(self, appid):
        """一覧取得では一括Image.openを行わず、既存サムネイルのみ即返却し未生成分をバックグラウンドへ積む。"""
        appid = str(appid)
        with self.lock:
            game = self.games.get(appid)
        if not game:
            return self._error('game_not_found', 'Game not found')
        root = Path(game['path']).resolve()
        if root not in self.allowed_roots:
            return self._error('path_not_allowed', 'Folder not allowed')
        entries = self._index_folder(appid, root, prune_empty=True)
        if appid not in self.games:
            self.save_library()
            return self._ok(images=[], game=None, removed=True)
        ordered = sorted(entries.values(), key=lambda s: (s['timestamp'], s['filename']), reverse=True)
        result = []
        missing = []
        for shot in ordered:
            item = dict(shot)
            thumb = self._thumbnail_path(root, item['filename'], item['timestamp'])
            if thumb.is_file():
                item['thumb_uri'] = thumb.as_uri()
            else:
                item['thumb_uri'] = item['uri']
                missing.append((appid, root, item['filename'], item['timestamp'], thumb))
            result.append(item)
        if missing:
            self._enqueue_thumbnails(missing, priority=False)
        return self._ok(images=result, game=self._display_game(self.games[appid]))

    def get_memories(self):
        # キャッシュ起動直後に思い出を開いた場合でも全ライブラリを対象に含める
        for appid, game in list(self.games.items()):
            if appid not in self.shot_index and game.get('path') and appid not in self.settings.get('hidden_appids', []):
                self._index_folder(appid, Path(game['path']))
        today = date.today()
        buckets = [[], [], [], []]
        with self.lock:
            for appid, entries in self.shot_index.items():
                game = self.games.get(appid)
                if not game or game['source'] != 'steam' or appid in self.settings.get('hidden_appids', []):
                    continue
                for shot in entries.values():
                    captured = datetime.fromtimestamp(shot['timestamp']).date()
                    if captured > today:
                        continue
                    same = captured.year < today.year and captured.month == today.month
                    # うるう年基準(2000年)を用いて2月29日や年跨ぎの距離計算を安全に行う
                    distance = abs((date(2000, captured.month, captured.day) - date(2000, today.month, today.day)).days)
                    around = captured.year < today.year and min(distance, 366 - distance) <= 31
                    buckets[0 if same else 1 if around else 2 if captured.year < today.year else 3].append((appid, shot))
            # 狭い期間候補を優先しつつゲーム・日付の偏りを避けて最大30枚を選出する
            chosen = []
            for bucket in buckets:
                pool = {}
                random.shuffle(bucket)
                for appid, shot in bucket:
                    pool.setdefault(appid, []).append(shot)
                while pool and len(chosen) < 30:
                    for appid in random.sample(list(pool), len(pool)):
                        chosen.append((appid, pool[appid].pop()))
                        if not pool[appid]:
                            del pool[appid]
                        if len(chosen) == 30:
                            break
                if len(chosen) >= 12:
                    break
            grouped = {}
            random.shuffle(chosen)
            for appid, shot in chosen:
                day = datetime.fromtimestamp(shot['timestamp']).date()
                grouped.setdefault(appid, {}).setdefault(day, []).append(shot)
            result = []
            previous = None
            while grouped and len(result) < 30:
                apps = list(grouped)
                random.shuffle(apps)
                if len(apps) > 1 and apps[0] == previous:
                    apps[0], apps[1] = apps[1], apps[0]
                for appid in apps:
                    days = grouped[appid]
                    day = random.choice(list(days))
                    shot = days[day].pop()
                    result.append(dict(shot, appid=appid, name=self._display_game(self.games[appid])['name']))
                    previous = appid
                    if not days[day]:
                        del days[day]
                    if not days:
                        del grouped[appid]
                    if len(result) == 30:
                        break
        return self._ok(images=result)

    def start_live(self, remote):
        if self.live_watcher:
            self.live_watcher.close()
            self.live_watcher = None
        if not remote or not remote.is_dir():
            self.live_status = 'live_unavailable'
            return
        try:
            self.live_watcher = SteamWatcher(self, remote.resolve())
            self.live_status = 'live_ready'
        except Exception as exc:
            self.live_status = 'live_unavailable'
            self.paths.logger.warning('Screenshot watcher unavailable: %s', type(exc).__name__)

    def shutdown(self):
        self._closing = True
        self.stop.set()
        self.thumb_stop.set()
        self.thumb_cancel.set()
        self.thumb_wake.set()
        if self.thumb_thread and self.thumb_thread.is_alive():
            self.thumb_thread.join(timeout=2)
        if self.live_watcher:
            self.live_watcher.close()
        if self.library_context == self._library_context() and not self.job_lock.locked():
            self.save_library()
        if hasattr(self, 'transport'):
            self.transport.close()


class SteamWatcher:
    """WindowsのFileSystemWatcherによる変更通知のみを用い、ドライブ定期ポーリングは行わない。"""
    def __init__(self, api, remote):
        from System.IO import FileSystemWatcher, NotifyFilters
        self.api, self.remote = api, remote
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.lock = threading.Lock()
        self.pending = {}
        self.resync = False
        self.watcher = FileSystemWatcher(str(remote))
        self.watcher.IncludeSubdirectories = True
        self.watcher.NotifyFilter = NotifyFilters.FileName | NotifyFilters.DirectoryName | NotifyFilters.Size | NotifyFilters.LastWrite
        self.watcher.InternalBufferSize = 32768
        self.handlers = (self.changed, self.renamed, self.error)
        self.watcher.Created += self.handlers[0]
        self.watcher.Changed += self.handlers[0]
        self.watcher.Deleted += self.handlers[0]
        self.watcher.Renamed += self.handlers[1]
        self.watcher.Error += self.handlers[2]
        self.thread = threading.Thread(target=self.run, daemon=True, name='SSSM-screenshots')
        self.thread.start()
        self.watcher.EnableRaisingEvents = True

    def queue(self, path):
        try:
            parts = Path(path).resolve().relative_to(self.remote).parts
            if not parts or not parts[0].isdigit() or parts[0] in IGNORED_APPIDS:
                return
            if len(parts) > 1 and parts[1] != 'screenshots':
                return
            if len(parts) > 2 and (len(parts) != 3 or Path(parts[2]).suffix.lower() not in IMAGE_EXTENSIONS):
                return
            with self.lock:
                self.pending[str(Path(path))] = (time.monotonic(), None)
            self.wake.set()
        except (OSError, ValueError):
            pass

    def changed(self, sender, event):
        self.queue(str(event.FullPath))

    def renamed(self, sender, event):
        self.queue(str(event.OldFullPath))
        self.queue(str(event.FullPath))

    def error(self, sender, event):
        with self.lock:
            self.resync = True
        self.api.paths.logger.warning('Screenshot notification overflow/error; scoped reconciliation scheduled')
        self.wake.set()

    def run(self):
        while not self.stop.is_set():
            self.wake.wait()
            self.wake.clear()
            if self.stop.wait(.5):
                break
            # スキャン実行中はスナップショット競合を避けるためジョブ完了後に再照合する
            if self.api.status.get('running') and self.api.status.get('operation') == 'scan':
                self.wake.set()
                continue
            try:
                apps = set()
                with self.lock:
                    pending = dict(self.pending)
                    resync = self.resync
                    self.resync = False
                for raw, (since, previous) in pending.items():
                    path = Path(raw)
                    try:
                        if path.is_file():
                            stat = path.stat()
                            signature = (stat.st_size, stat.st_mtime_ns)
                            if previous != signature or time.monotonic() - since < .5:
                                with self.lock:
                                    if self.pending.get(raw) == (since, previous):
                                        self.pending[raw] = (since, signature)
                                continue
                            with Image.open(path) as image:
                                image.load()
                        apps.add(path.resolve().relative_to(self.remote).parts[0])
                        with self.lock:
                            if self.pending.get(raw) == (since, previous):
                                self.pending.pop(raw, None)
                    except (OSError, ValueError, SyntaxError):
                        if time.monotonic() - since > 120:
                            with self.lock:
                                self.pending.pop(raw, None)
                            self.api.paths.logger.warning('Screenshot still unreadable after write grace period')
                if resync:
                    apps.update(p.name for p in self.remote.iterdir() if p.is_dir() and p.name.isdigit())
                changed_apps = sorted(apps)
                pending_apps = set()
                with self.lock:
                    for raw in self.pending:
                        try:
                            parts = Path(raw).resolve().relative_to(self.remote).parts
                            if parts and parts[0].isdigit():
                                pending_apps.add(parts[0])
                        except (OSError, ValueError):
                            pass
                pruned_any = False
                for appid in changed_apps:
                    root = self.remote / appid / 'screenshots'
                    with self.api.lock:
                        if appid not in self.api.games and root.is_dir():
                            self.api.games[appid] = dict(appid=appid, name='Game ' + appid, source='steam', path=str(root), count=0, size='0 B', latest=0)
                            self.api.allowed_roots.add(root.resolve())
                    entries = self.api._index_folder(appid, root, prune_empty=(appid not in pending_apps))
                    if not entries and appid not in self.api.games:
                        pruned_any = True
                    self.api.paths.logger.info('Screenshot live update app=%s count=%s', appid, len(entries))
                if pruned_any:
                    self.api.save_library()
                if changed_apps:
                    # UI側のアイドル常時ポーリング廃止に伴い変更内容を直接Push通知する
                    self.api._emit_ui_event({
                        'type': 'library_changed',
                        'appids': changed_apps,
                        'revision': self.api.revision,
                        'live_status': self.api.live_status,
                    })
            except Exception as exc:
                self.api.paths.logger.warning('Screenshot watcher reconcile error=%s', type(exc).__name__)
                self.api.live_status = 'live_unavailable'
            with self.lock:
                if self.pending:
                    self.wake.set()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.watcher.EnableRaisingEvents = False
        self.watcher.Dispose()
        self.thread.join(timeout=2)
