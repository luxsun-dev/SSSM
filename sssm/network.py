"""Steam APIレート制限・タイムアウト耐性を持つ適応的リクエスト制御。"""
import math
import random
import time
import http.client
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from PIL import Image, UnidentifiedImageError


def failure_kind(exc):
    """例外種別をリトライ・サーキットブレーカ判定用の分類へ正規化する。"""
    # UnidentifiedImageErrorはOSErrorを継承するためネットワーク障害より先に破損画像として判定する
    if isinstance(exc, (UnidentifiedImageError, Image.DecompressionBombError, SyntaxError)) or exc.__class__.__name__ == 'CorruptImageError':
        return 'corrupt_image'
    if isinstance(exc, HTTPError):
        if exc.code == 429:
            return 'rate_limited'
        if exc.code == 404:
            return 'not_found'
        if exc.code == 403:
            return 'forbidden'
        if exc.code == 501:
            # 501 Not ImplementedはリトライせずHEAD→条件付きGETフォールバックへ即時移行させる
            return 'http_error'
        return 'server_error' if 500 <= exc.code < 600 else 'http_error'
    if isinstance(exc, (TimeoutError, ConnectionError, URLError, OSError, http.client.HTTPException)):
        return 'network_error'
    return 'invalid_response'


def retry_after(value, now=None):
    if not value:
        return None
    try:
        seconds = float(value) if str(value).strip().isdigit() else parsedate_to_datetime(value).timestamp() - (time.time() if now is None else now)
        return max(0, seconds) if math.isfinite(seconds) else None
    except (ValueError, TypeError, OverflowError):
        return None


class RequestPolicy:
    def __init__(self, api):
        self.api = api
        self.next_request = {False: 0, True: 0, 'batch': 0}
        self.cooldown = 0
        self.slowdown = 1
        self.last_limit = 0

    def wait(self, seconds, phase):
        deadline = time.monotonic() + seconds
        with self.api.status_lock:
            self.api.status.update(phase=phase, wait_until=deadline)
        try:
            while True:
                self.api._check()
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.api.stop.wait(min(.25, left))
        finally:
            with self.api.status_lock:
                self.api.status.update(phase='metadata', wait_until=0)
                if phase in ('rate_limited', 'retry_wait'):
                    estimator = getattr(self.api, 'remaining_time', None)
                    if estimator is not None:
                        estimator.reset()
                    self.api.status['eta'] = None

    def request(self, url, image=False, method='GET', headers=None, return_meta=False, batch=False):
        """レート制限・指数バックオフ・自動slowdown調整付きでSteamへリクエストを送る。"""
        api = self.api
        method = str(method or 'GET').upper()
        bucket = 'batch' if batch else image
        for attempt in range(6):
            api._check()
            if self.cooldown > time.monotonic():
                self.wait(self.cooldown - time.monotonic(), 'rate_limited')
            self.wait(max(0, self.next_request[bucket] - time.monotonic()), 'request_wait')
            try:
                if method == 'GET' and not headers:
                    if hasattr(api, '_last_http_meta'):
                        api._last_http_meta = None
                    result = api._download(url, image=image)
                    meta = dict(getattr(api, '_last_http_meta', None) or {})
                else:
                    result, meta = api._fetch(url, image=image, method=method, headers=headers)
                if time.monotonic() - self.last_limit > 120:
                    self.slowdown = max(1, self.slowdown * .95)
                api.paths.logger.info('HTTP app=%s language=%s method=%s status=%s retry=%d final=received',
                    api.status.get('appid'), api.status.get('language'), method, meta.get('status', 200), attempt)
                return (result, meta) if return_meta else result
            except Exception as exc:
                api._check()
                kind = failure_kind(exc)
                value = exc.headers.get('Retry-After') if isinstance(exc, HTTPError) and exc.headers else None
                delay = retry_after(value)
                limit = 5 if kind == 'rate_limited' else 3 if kind in ('server_error', 'network_error') else 0
                retryable = kind in ('rate_limited', 'server_error', 'network_error')
                if kind == 'rate_limited':
                    self.slowdown = min(8.0, max(2.7, self.slowdown * 2.0))
                    self.last_limit = time.monotonic()
                elif kind in ('server_error', 'network_error'):
                    # タイムアウトや5xx発生時もSteam混雑の兆候として後続間隔を自動的に広げる
                    self.slowdown = min(6.0, max(1.8, self.slowdown * 1.5))
                    self.last_limit = time.monotonic()
                if delay is None:
                    if kind == 'rate_limited':
                        delay = min(900, 120 * (2 ** attempt)) + random.uniform(0, 30)
                    elif kind in ('server_error', 'network_error'):
                        delay = min(60, 3 * (2 ** attempt)) + random.uniform(0, 2.0)
                    else:
                        delay = 0
                if kind == 'rate_limited':
                    self.cooldown = time.monotonic() + delay
                if not retryable:
                    delay = 0
                api.paths.logger.warning('HTTP app=%s language=%s method=%s status=%s kind=%s retry=%d Retry-After=%s backoff=%.2f final=%s',
                    api.status.get('appid'), api.status.get('language'), method, getattr(exc, 'code', 'none'), kind, attempt,
                    'valid' if retry_after(value) is not None else 'absent/invalid', delay,
                    'retry scheduled' if retryable and attempt < limit else 'unavailable')
                if not retryable or attempt >= limit:
                    raise
                with api.status_lock:
                    api.status.update(retry=attempt + 1, http_status=getattr(exc, 'code', None))
                self.wait(delay, kind if kind == 'rate_limited' else 'retry_wait')
                api.paths.logger.info('HTTP app=%s language=%s retry=%d retry resumed',
                    api.status.get('appid'), api.status.get('language'), attempt + 1)
            finally:
                # バッチAPIは0.35s+jitter、appdetailsは1.85s+jitter、画像CDNは0.15s+jitterを基準とする
                if batch:
                    base = 0.35
                    jitter = random.uniform(0, 0.15)
                elif image:
                    base = 0.15
                    jitter = random.uniform(0, 0.10)
                else:
                    base = 1.85
                    jitter = random.uniform(0, 0.25)
                interval = base * self.slowdown
                if not image and not batch and self.slowdown > 1:
                    interval = max(2.0, interval)
                self.next_request[bucket] = time.monotonic() + interval + jitter
