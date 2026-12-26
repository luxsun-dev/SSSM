"""TLS検証およびリダイレクト制限付きの逐次HTTPS keep-alive通信層。"""
import http.client
from contextlib import contextmanager
import urllib.request
from urllib.error import HTTPError
from urllib.parse import urlsplit, urljoin

# Steam混雑時・スロットリング時の遅延応答で不必要にタイムアウトしないよう15秒を確保
REQUEST_TIMEOUT_SECONDS = 15


def validate(url):
    parts = urlsplit(url)
    host = parts.hostname or ''
    if parts.scheme != 'https' or parts.username or parts.password or parts.port not in (None, 443) or not any(
        host == domain or host.endswith('.' + domain) for domain in ('steampowered.com', 'steamstatic.com', 'steamcdn-a.akamaihd.net')):
        raise ValueError('Untrusted Steam URL')
    return parts


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _NotModifiedResponse:
    """プロキシ経由で受け取ったHTTP 304応答を直結経路と同じインタフェースで扱うラッパー。"""

    def __init__(self, error):
        self._error = error
        self.status = 304
        self.headers = error.headers or {}

    def read(self, amt=None):
        return b''

    def read1(self, n=-1):
        return b''

    def close(self):
        try:
            self._error.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
        return False


class SteamTransport:
    def __init__(self):
        self.connections = {}
        self.proxy_opener = urllib.request.build_opener(SafeRedirect()) if urllib.request.getproxies() else None

    def _close_host(self, host):
        """失敗した対象ホストの接続のみを閉じて他のkeep-alive接続を維持する。"""
        if not host:
            return
        conn = self.connections.pop(host, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    @contextmanager
    def open(self, url, headers, method='GET'):
        method = str(method or 'GET').upper()
        if method not in ('GET', 'HEAD'):
            raise ValueError('Unsupported HTTP method')
        active_host = [urlsplit(url).hostname or '']
        try:
            with self._open(url, headers, method=method, active_host=active_host) as response:
                yield response
        except Exception:
            self._close_host(active_host[0])
            raise

    def _open(self, url, headers, method='GET', active_host=None):
        validate(url)
        if self.proxy_opener:
            req = urllib.request.Request(url, headers=headers, method=method)
            try:
                return self.proxy_opener.open(req, timeout=REQUEST_TIMEOUT_SECONDS)
            except HTTPError as exc:
                if exc.code == 304:
                    # urllib標準のHTTPErrorProcessorは304をHTTPError送出するため、正常304応答へ変換する
                    return _NotModifiedResponse(exc)
                raise
        for _ in range(4):
            parts = validate(url)
            host = parts.hostname
            if active_host is not None:
                active_host[0] = host
            if host not in self.connections:
                if len(self.connections) >= 8:
                    self.close()
                self.connections[host] = http.client.HTTPSConnection(host, timeout=REQUEST_TIMEOUT_SECONDS)
            conn = self.connections[host]
            try:
                conn.request(method, parts.path + ('?' + parts.query if parts.query else ''), headers=headers)
                response = conn.getresponse()
            except (OSError, http.client.HTTPException):
                self._close_host(host)
                raise
            if response.status in (301, 302, 303, 307, 308):
                location = response.headers.get('Location', '')
                response.close()
                self._close_host(host)
                url = urljoin(url, location)
                validate(url)
                continue
            if response.status >= 400:
                error = HTTPError(url, response.status, response.reason, response.headers, None)
                response.close()
                self._close_host(host)
                raise error
            return response
        raise ValueError('Too many redirects')

    def close(self):
        for conn in tuple(self.connections.values()):
            try:
                conn.close()
            except Exception:
                pass
        self.connections.clear()
