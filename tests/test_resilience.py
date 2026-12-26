import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from PIL import Image

from sssm.backend import ensure_portable_layout
from sssm.bridge import Bridge
from sssm.network import failure_kind
from sssm.operations import ARTWORK_REFRESH_TTL, MAX_STALE_ARTWORK_CHECKS, SSSMApi


def _jpeg_bytes(color="navy", size=(32, 18)) -> bytes:
    """テスト用の有効なJPEGバイト列を生成する。"""
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


def _mock_transport_response(status=200, body=b"", headers=None):
    """SteamTransport.open が返すコンテキストマネージャを模擬する。"""
    chunks = [body, b""] if body else [b""]
    resp = MagicMock()
    resp.status = status
    resp.headers = headers or {}
    resp.read1.side_effect = lambda _n: chunks.pop(0) if chunks else b""
    resp.read.return_value = b""
    ctx = MagicMock()
    ctx.__enter__.return_value = resp
    ctx.__exit__.return_value = False
    return ctx


class R2ResilienceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paths = ensure_portable_layout(self.root / "portable")
        self.api = SSSMApi(self.paths)
        self.api.settings["language"] = "ja"
        self.jpeg_a = _jpeg_bytes("navy")
        self.jpeg_b = _jpeg_bytes("crimson")

    def tearDown(self):
        self.api.shutdown()
        for handler in list(self.paths.logger.handlers):
            handler.close()
            self.paths.logger.removeHandler(handler)
        self.temp.cleanup()

    def test_mixed_429_timeout_503_recovery_and_slowdown_escalation(self):
        """429・TimeoutError・503が混在しても有限リトライとslowdown引き上げで回復できること。"""
        self.api.games = {"10": dict(appid="10", source="steam", name="Game 10", count=1)}
        attempts = {"store": 0, "image": 0}
        waits = []

        def fake_fetch(url, image=False, method="GET", headers=None):
            if not image:
                attempts["store"] += 1
                if attempts["store"] == 1:
                    raise TimeoutError("timed out")
                if attempts["store"] == 2:
                    raise HTTPError(url, 503, "Service Unavailable", {}, None)
                if attempts["store"] == 3:
                    raise HTTPError(url, 429, "Too Many Requests", {"Retry-After": "5"}, None)
                payload = json.dumps({
                    "10": {"success": True, "data": {"name": "回復ゲーム", "header_image": "https://shared.steamstatic.com/10/h.jpg"}}
                }).encode("utf-8")
                return payload, {"status": 200, "etag": "", "last_modified": ""}
            attempts["image"] += 1
            if attempts["image"] == 1:
                raise TimeoutError("cdn slow")
            return self.jpeg_a, {"status": 200, "etag": '"v1"', "last_modified": "Mon, 01 Jan 2024 00:00:00 GMT"}

        with patch.object(self.api.network, "wait", side_effect=lambda s, p: waits.append((s, p))), \
             patch.object(self.api, "_fetch", side_effect=fake_fetch):
            result = self.api.refresh_metadata("ja")

        self.assertEqual(result["success"], 1)
        self.assertEqual(result["failed"], 0)
        self.assertFalse(self.api.status.get("offline", False))
        self.assertGreaterEqual(self.api.network.slowdown, 2.7)
        self.assertIn((5.0, "rate_limited"), waits)
        self.assertTrue(any(p == "retry_wait" for _, p in waits))
        local = self.api.metadata["10"]["localized"]["ja"]
        self.assertEqual(local["artwork_etag"], '"v1"')
        self.assertEqual(local["artwork_url"], "https://shared.steamstatic.com/10/h.jpg")

    def test_consecutive_server_errors_trigger_cooldown_and_circuit_without_offline(self):
        """連続503エラーはバッチGetItemsの有限リトライ後にoffline=Falseのままサーキットブレーカ発動すること。"""
        self.api.games = {str(i): dict(appid=str(i), source="steam", name=f"G{i}", count=1) for i in range(5)}
        waits = []
        with patch.object(self.api.network, "wait", side_effect=lambda s, p: waits.append((s, p))), \
             patch.object(self.api, "_download", side_effect=HTTPError("https://api.steampowered.com", 503, "Busy", {}, None)) as dl:
            result = self.api.refresh_metadata("ja")

        self.assertEqual(result["failed"], 5)
        self.assertEqual(dl.call_count, 4)  # 1バッチ × 4試行（appdetailsへの二重リトライなし）
        self.assertEqual(self.api.status["issue"], "server_error")
        self.assertFalse(self.api.status["offline"])

    def test_corrupt_images_do_not_trip_offline_circuit_breaker(self):
        """破損画像が3連続してもcorrupt_imageとして分離されoffline誤爆しないこと。"""
        self.api.games = {str(i): dict(appid=str(i), source="steam", name=f"G{i}", count=1) for i in range(4)}

        def fake_download(url, image=False):
            if not image:
                appid = parse_qs(urlsplit(url).query)["appids"][0]
                return json.dumps({
                    appid: {"success": True, "data": {"name": f"Game {appid}", "header_image": f"https://shared.steamstatic.com/{appid}/h.jpg"}}
                }).encode("utf-8")
            return b"not-a-valid-jpeg-image"

        with patch.object(self.api.network, "wait"), patch.object(self.api, "_download", side_effect=fake_download):
            result = self.api.refresh_metadata("ja")

        self.assertEqual(result["failed"], 4)
        self.assertFalse(self.api.status.get("offline", False))
        self.assertNotIn("issue", self.api.status)
        from PIL import UnidentifiedImageError
        self.assertEqual(failure_kind(UnidentifiedImageError("bad")), "corrupt_image")

    def test_force_true_with_artwork_only_rechecks_appdetails_and_updates_changed_url(self):
        """force=True(artwork_only=True含む)でGetItemsを再確認し、URL変化時に既存有効画像があっても置換すること。"""
        self.api.games = {"123": dict(appid="123", source="steam", name="Game 123", count=1)}
        target = self.api.artwork.path("123", "ja")
        target.write_bytes(self.jpeg_a)
        old_rev = self.api.revision
        self.api.metadata["123"] = {
            "localized": {
                "ja": {
                    "name": "既存タイトル",
                    "header_image": "https://shared.steamstatic.com/123/old.jpg",
                    "artwork_url": "https://shared.steamstatic.com/123/old.jpg",
                    "updated": time.time(),
                    "artwork_checked_at": time.time(),
                }
            }
        }
        calls = []

        def fake_fetch(url, image=False, method="GET", headers=None, transport=None):
            calls.append((method, image, url))
            if not image:
                return json.dumps({
                    "response": {
                        "store_items": [{
                            "appid": 123,
                            "success": 1,
                            "name": "新タイトル",
                            "assets": {
                                "asset_url_format": "steam/apps/123/${FILENAME}?t=999",
                                "header": "newhash/header.jpg",
                                "last_modified": 999,
                            },
                        }]
                    }
                }).encode("utf-8"), {"status": 200, "etag": "", "last_modified": ""}
            return self.jpeg_b, {"status": 200, "etag": '"new-etag"', "last_modified": ""}

        with patch.object(self.api.network, "wait"), patch.object(self.api, "_fetch", side_effect=fake_fetch):
            result = self.api.refresh_metadata("ja", force=True, artwork_only=True)

        self.assertEqual(result["success"], 1)
        self.assertEqual(len(calls), 2)
        self.assertIn("IStoreBrowseService/GetItems", calls[0][2])
        self.assertEqual(
            calls[1][2],
            "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/123/newhash/header.jpg?t=999",
        )
        self.assertGreater(self.api.revision, old_rev)
        local = self.api.metadata["123"]["localized"]["ja"]
        self.assertEqual(local["name"], "既存タイトル")
        self.assertEqual(local["artwork_etag"], '"new-etag"')
        self.assertEqual(local["artwork_asset_lm"], 999)
        # 原子的置換により新しい赤色画像へ更新されていること
        with Image.open(target) as img:
            self.assertGreater(img.getpixel((0, 0))[0], 150)

    def test_ttl_stale_check_prioritizes_unfetched_caps_at_25_and_detects_etag_change(self):
        """TTL超過時は未取得を優先した上で上限25件のみ鮮度確認し、HEADのETag変化で再DLすること。"""
        now = time.time()
        # 26件のTTL超過済みキャッシュ + 1件の未取得 + 1件のTTL内キャッシュを用意
        self.api.games = {}
        for i in range(26):
            aid = str(1000 + i)
            self.api.games[aid] = dict(appid=aid, source="steam", name=f"Stale {aid}", count=1)
            self.api.artwork.path(aid, "ja").write_bytes(self.jpeg_a)
            self.api.metadata[aid] = {
                "localized": {
                    "ja": {
                        "name": f"Stale {aid}",
                        "header_image": f"https://shared.steamstatic.com/{aid}/h.jpg",
                        "artwork_url": f"https://shared.steamstatic.com/{aid}/h.jpg",
                        "artwork_etag": '"old-etag"',
                        "updated": now - ARTWORK_REFRESH_TTL - (1000 - i),
                        "artwork_checked_at": now - ARTWORK_REFRESH_TTL - (1000 - i),
                    }
                }
            }
        # 未取得ゲーム
        self.api.games["9999"] = dict(appid="9999", source="steam", name="Unfetched", count=1)
        # TTL内の最新キャッシュ（通信0件のはず）
        self.api.games["8888"] = dict(appid="8888", source="steam", name="Fresh", count=1)
        self.api.artwork.path("8888", "ja").write_bytes(self.jpeg_a)
        self.api.metadata["8888"] = {
            "localized": {
                "ja": {
                    "name": "Fresh",
                    "header_image": "https://shared.steamstatic.com/8888/h.jpg",
                    "artwork_url": "https://shared.steamstatic.com/8888/h.jpg",
                    "updated": now - 60,
                    "artwork_checked_at": now - 60,
                }
            }
        }

        order_seen = []

        def fake_fetch(url, image=False, method="GET", headers=None):
            if not image:
                appid = parse_qs(urlsplit(url).query)["appids"][0]
                order_seen.append(appid)
                return json.dumps({
                    appid: {"success": True, "data": {"name": f"Name {appid}", "header_image": f"https://shared.steamstatic.com/{appid}/h.jpg"}}
                }).encode("utf-8"), {"status": 200, "etag": "", "last_modified": ""}
            if method == "HEAD":
                # 最古の1000だけETag変更を返す
                etag = '"new-etag"' if "/1000/" in url else '"old-etag"'
                return b"", {"status": 200, "etag": etag, "last_modified": ""}
            return self.jpeg_b, {"status": 200, "etag": '"new-etag"', "last_modified": ""}

        with patch.object(self.api.network, "wait"), patch.object(self.api, "_fetch", side_effect=fake_fetch):
            result = self.api.refresh_metadata("ja", force=False)

        # 未取得9999が最初に処理され、その後TTL超過のうち最古25件のみチェックされる
        self.assertEqual(order_seen[0], "9999")
        self.assertEqual(len(order_seen), 1 + MAX_STALE_ARTWORK_CHECKS)
        self.assertNotIn("8888", order_seen)
        self.assertNotIn("1025", order_seen)
        self.assertEqual(result["success"], 2)  # 9999 + 1000(ETag変化)
        self.assertEqual(result["cached"], 26)  # 8888 + 24件(ETag一致) + 1件(上限超過スキップ)
        self.assertEqual(self.api.metadata["1000"]["localized"]["ja"]["artwork_etag"], '"new-etag"')

    def test_head_405_fallback_to_conditional_get_304_200_and_no_validators(self):
        """HEADが405/501のとき条件付きGETへフォールバックし、304は維持、200は更新、検証子無し旧キャッシュは再取得すること。"""
        now = time.time()
        self.api.games = {
            "1": dict(appid="1", source="steam", name="G1", count=1),
            "2": dict(appid="2", source="steam", name="G2", count=1),
            "3": dict(appid="3", source="steam", name="G3", count=1),
        }
        for aid in ("1", "2", "3"):
            self.api.artwork.path(aid, "ja").write_bytes(self.jpeg_a)
        self.api.metadata = {
            "1": {"localized": {"ja": {"name": "G1", "header_image": "https://shared.steamstatic.com/1/h.jpg",
                                       "artwork_url": "https://shared.steamstatic.com/1/h.jpg",
                                       "artwork_etag": '"etag-1"', "updated": now - ARTWORK_REFRESH_TTL - 10}}},
            "2": {"localized": {"ja": {"name": "G2", "header_image": "https://shared.steamstatic.com/2/h.jpg",
                                       "artwork_url": "https://shared.steamstatic.com/2/h.jpg",
                                       "artwork_last_modified": "Wed, 01 Jan 2025 00:00:00 GMT", "updated": now - ARTWORK_REFRESH_TTL - 10}}},
            "3": {"localized": {"ja": {"name": "G3", "header_image": "https://shared.steamstatic.com/3/h.jpg",
                                       "artwork_url": "https://shared.steamstatic.com/3/h.jpg",
                                       "updated": now - ARTWORK_REFRESH_TTL - 10}}},
        }
        seen_headers = []

        def fake_fetch(url, image=False, method="GET", headers=None):
            if not image:
                appid = parse_qs(urlsplit(url).query)["appids"][0]
                return json.dumps({
                    appid: {"success": True, "data": {"name": f"G{appid}", "header_image": f"https://shared.steamstatic.com/{appid}/h.jpg"}}
                }).encode("utf-8"), {"status": 200, "etag": "", "last_modified": ""}
            if method == "HEAD":
                code = 405 if "/1/" in url else 501
                raise HTTPError(url, code, "Not Allowed", {}, None)
            seen_headers.append((url, dict(headers or {})))
            if "/1/" in url:
                return b"", {"status": 304, "etag": '"etag-1"', "last_modified": ""}
            return self.jpeg_b, {"status": 200, "etag": '"etag-new"', "last_modified": "Thu, 02 Jan 2025 00:00:00 GMT"}

        with patch.object(self.api.network, "wait"), patch.object(self.api, "_fetch", side_effect=fake_fetch):
            result = self.api.refresh_metadata("ja", force=False)

        # ゲーム1は304維持、ゲーム2は200更新、ゲーム3は検証子なし旧データのため再取得して検証子を記録する
        self.assertEqual((result["success"], result["cached"]), (2, 1))
        self.assertEqual(seen_headers[0][1].get("If-None-Match"), '"etag-1"')
        self.assertEqual(seen_headers[1][1].get("If-Modified-Since"), "Wed, 01 Jan 2025 00:00:00 GMT")
        self.assertGreater(self.api.metadata["3"]["localized"]["ja"]["artwork_checked_at"], now - 5)
        self.assertEqual(self.api.metadata["3"]["localized"]["ja"]["artwork_etag"], '"etag-new"')
        self.assertEqual(self.api.metadata["2"]["localized"]["ja"]["artwork_etag"], '"etag-new"')

    def test_getitems_batch_268_games_updates_changed_and_skips_unchanged(self):
        """268件の古いキャッシュを6回のGetItemsバッチで全件確認し、変更分のみ並列再取得すること。"""
        stale_ts = time.time() - ARTWORK_REFRESH_TTL - 86400
        self.api.games = {}
        self.api.metadata = {}
        for i in range(268):
            aid = str(2000 + i)
            self.api.games[aid] = dict(appid=aid, source="steam", name=f"Game {aid}", count=1)
            self.api.artwork.path(aid, "ja").write_bytes(self.jpeg_a)
            url = f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{aid}/header.jpg?t=100"
            meta = {"name": f"Game {aid}", "header_image": url, "artwork_url": url, "artwork_asset_lm": 100, "updated": stale_ts, "artwork_checked_at": stale_ts}
            if i == 0:
                # 旧版データ模擬（検証子なし・旧cdn URL）: オーバーウォッチS4→S6更新ケース
                meta = {"name": "オーバーウォッチ", "header_image": f"https://cdn.akamai.steamstatic.com/steam/apps/{aid}/header.jpg", "updated": stale_ts}
            self.api.metadata[aid] = {"localized": {"ja": meta}}

        batch_calls = []
        image_calls = []

        def fake_fetch(url, image=False, method="GET", headers=None, transport=None):
            if not image:
                batch_calls.append(url)
                raw_json = parse_qs(urlsplit(url).query)["input_json"][0]
                ids = [x["appid"] for x in json.loads(raw_json)["ids"]]
                items = []
                for num in ids:
                    if num == 2000:
                        items.append({
                            "appid": num, "success": 1, "name": "「オーバーウォッチ®」",
                            "assets": {"asset_url_format": f"steam/apps/{num}/${{FILENAME}}?t=999", "header": "s6hash/header_alt_assets_24.jpg", "last_modified": 999},
                        })
                    elif num == 2200:
                        items.append({
                            "appid": num, "success": 1, "name": f"Game {num}",
                            "assets": {"asset_url_format": f"steam/apps/{num}/${{FILENAME}}?t=200", "header": "header.jpg", "last_modified": 200},
                        })
                    else:
                        items.append({
                            "appid": num, "success": 1, "name": f"Game {num}",
                            "assets": {"asset_url_format": f"steam/apps/{num}/${{FILENAME}}?t=100", "header": "header.jpg", "last_modified": 100},
                        })
                return json.dumps({"response": {"store_items": items}}).encode("utf-8"), {"status": 200, "etag": "", "last_modified": ""}
            image_calls.append(url)
            return self.jpeg_b, {"status": 200, "etag": '"s6"', "last_modified": ""}

        with patch.object(self.api.network, "wait"), patch.object(self.api, "_fetch", side_effect=fake_fetch):
            result = self.api.refresh_metadata("ja", force=False)

        # 268件 / 50件バッチ = 6リクエストのみ、25件上限に阻まれず2000と2200の両方を更新
        self.assertEqual(len(batch_calls), 6)
        self.assertEqual(len(image_calls), 2)
        self.assertEqual(result["success"], 2)
        self.assertEqual(result["cached"], 266)
        self.assertEqual(self.api.metadata["2000"]["localized"]["ja"]["name"], "「オーバーウォッチ®」")
        self.assertEqual(self.api.metadata["2000"]["localized"]["ja"]["artwork_asset_lm"], 999)
        with Image.open(self.api.artwork.path("2000", "ja")) as img:
            self.assertGreater(img.getpixel((0, 0))[0], 150)

    def test_legacy_head_without_validators_redownloads_instead_of_poisoning(self):
        """旧データ(ETag/Last-Modified空)に対してHEADが200+ETagを返してもスキップせず再取得すること。"""
        stale_ts = time.time() - ARTWORK_REFRESH_TTL - 10
        self.api.games = {"2357570": dict(appid="2357570", source="steam", name="OW", count=1)}
        target = self.api.artwork.path("2357570", "ja")
        target.write_bytes(self.jpeg_a)
        self.api.metadata = {
            "2357570": {
                "localized": {
                    "ja": {
                        "name": "OW",
                        "header_image": "https://cdn.akamai.steamstatic.com/steam/apps/2357570/header.jpg",
                        "updated": stale_ts,
                    }
                }
            }
        }
        methods = []

        def fake_fetch(url, image=False, method="GET", headers=None):
            if not image:
                return json.dumps({
                    "2357570": {"success": True, "data": {"name": "OW", "header_image": "https://cdn.akamai.steamstatic.com/steam/apps/2357570/header.jpg"}}
                }).encode("utf-8"), {"status": 200, "etag": "", "last_modified": ""}
            methods.append(method)
            if method == "HEAD":
                return b"", {"status": 200, "etag": '"server-s6"', "last_modified": "Sat, 07 Nov 2026 00:15:06 GMT"}
            return self.jpeg_b, {"status": 200, "etag": '"server-s6"', "last_modified": "Sat, 07 Nov 2026 00:15:06 GMT"}

        with patch.object(self.api.network, "wait"), patch.object(self.api, "_fetch", side_effect=fake_fetch):
            result = self.api.refresh_metadata("ja", force=False)

        self.assertEqual(result["success"], 1)
        self.assertIn("GET", methods)
        self.assertEqual(self.api.metadata["2357570"]["localized"]["ja"]["artwork_etag"], '"server-s6"')
        with Image.open(target) as img:
            self.assertGreater(img.getpixel((0, 0))[0], 150)

    def test_fresh_cache_makes_zero_network_calls_and_legacy_flat_games_json_compat(self):
        """TTL内キャッシュは通信0件を維持し、旧型フラットgames.jsonでもフォールバック参照とURL変化検知ができること。"""
        # 旧型フラット形式（localizedキー無し）
        self.api.games = {"620": dict(appid="620", source="steam", name="Game 620", count=1)}
        self.api.metadata = {"620": {"name": "Portal 2 Flat", "header_image": "https://shared.steamstatic.com/620/old.jpg", "favorite": True}}
        self.assertEqual(self.api._display_game(self.api.games["620"])["name"], "Portal 2 Flat")

        def fake_fetch(url, image=False, method="GET", headers=None):
            if not image:
                return json.dumps({
                    "620": {"success": True, "data": {"name": "Portal 2 JA", "header_image": "https://shared.steamstatic.com/620/new.jpg"}}
                }).encode("utf-8"), {"status": 200, "etag": "", "last_modified": ""}
            return self.jpeg_a, {"status": 200, "etag": '"p2"', "last_modified": ""}

        with patch.object(self.api.network, "wait"), patch.object(self.api, "_fetch", side_effect=fake_fetch):
            result = self.api.refresh_metadata("ja")
        self.assertEqual(result["success"], 1)
        # 旧トップレベル互換キーを破壊せず、localized[ja]へ保存される
        self.assertEqual(self.api.metadata["620"]["header_image"], "https://shared.steamstatic.com/620/old.jpg")
        self.assertTrue(self.api.metadata["620"]["favorite"])
        self.assertEqual(self.api.metadata["620"]["localized"]["ja"]["artwork_url"], "https://shared.steamstatic.com/620/new.jpg")

        # 直後の通常更新はTTL未満のため通信0件
        with patch.object(self.api, "_fetch", side_effect=AssertionError("unexpected network")):
            cached_result = self.api.refresh_metadata("ja")
        self.assertEqual(cached_result["cached"], 1)

    def test_transport_timeout_15_head_proxy_and_isolated_host_close(self):
        """transport.pyがtimeout=15・HEAD・プロキシ引き渡し・対象ホスト限定クローズを満たすこと。"""
        from sssm.transport import REQUEST_TIMEOUT_SECONDS, SteamTransport
        self.assertEqual(REQUEST_TIMEOUT_SECONDS, 15)

        with patch("sssm.transport.urllib.request.getproxies", return_value={}), \
             patch("sssm.transport.http.client.HTTPSConnection") as factory:
            conn_store = MagicMock()
            conn_cdn = MagicMock()
            resp_store = MagicMock(status=200, headers={})
            resp_cdn = MagicMock(status=200, headers={})
            conn_store.getresponse.return_value = resp_store
            conn_cdn.getresponse.return_value = resp_cdn
            factory.side_effect = [conn_store, conn_cdn]

            transport = SteamTransport()
            with transport.open("https://store.steampowered.com/api/appdetails", {}, method="HEAD"):
                pass
            conn_store.request.assert_called_with("HEAD", "/api/appdetails", headers={})
            factory.assert_any_call("store.steampowered.com", timeout=15)

            with transport.open("https://shared.steamstatic.com/header.jpg", {}, method="GET"):
                pass
            self.assertIn("store.steampowered.com", transport.connections)
            self.assertIn("shared.steamstatic.com", transport.connections)

            # store側のみエラーを発生させてもCDN側のkeep-alive接続は維持されること
            conn_store.getresponse.side_effect = TimeoutError("store timeout")
            with self.assertRaises(TimeoutError):
                with transport.open("https://store.steampowered.com/api/appdetails", {}):
                    pass
            self.assertNotIn("store.steampowered.com", transport.connections)
            self.assertIn("shared.steamstatic.com", transport.connections)
            transport.close()

        # プロキシ設定時もtimeout=15とmethodが渡ること
        mock_opener = MagicMock()
        mock_opener.open.return_value = _mock_transport_response(200).__enter__()
        with patch("sssm.transport.urllib.request.getproxies", return_value={"https": "https://proxy.local:8443"}), \
             patch("sssm.transport.urllib.request.build_opener", return_value=mock_opener):
            proxy_transport = SteamTransport()
            with proxy_transport.open("https://store.steampowered.com/api/appdetails", {"Accept": "*/*"}, method="HEAD"):
                pass
            req_arg = mock_opener.open.call_args.args[0]
            self.assertEqual(req_arg.get_method(), "HEAD")
            self.assertEqual(mock_opener.open.call_args.kwargs["timeout"], 15)

    def test_reveal_image_validation_and_explorer_launch(self):
        """reveal_imageがパストラバーサルを拒否し、正当な画像でexplorer.exe /selectを起動すること。"""
        shot_dir = self.root / "manual_shots"
        shot_dir.mkdir()
        shot = shot_dir / "capture.jpg"
        shot.write_bytes(self.jpeg_a)
        self.api.games = {"m1": dict(appid="m1", source="manual", name="Manual", path=str(shot_dir), count=1)}
        self.api.allowed_roots = {shot_dir.resolve()}

        bridge = Bridge(self.api)
        self.assertFalse(bridge.reveal_image("m1", "..\\secret.jpg")["ok"])
        self.assertFalse(bridge.reveal_image("m1", "missing.jpg")["ok"])
        with patch("sssm.backend.subprocess.Popen") as popen:
            ok = bridge.reveal_image("m1", "capture.jpg")
        self.assertTrue(ok["ok"])
        popen.assert_called_once_with(["explorer.exe", f"/select,{shot.resolve()}"])

    def test_ondemand_thumbnails_push_events_and_settings_normalization(self):
        """オンデマンドサムネイル生成・thumbnail_ready Push・clear_cache競合回避・設定正規化が動作すること。"""
        shot_dir = self.root / "shots"
        shot_dir.mkdir()
        (shot_dir / "a.jpg").write_bytes(self.jpeg_a)
        (shot_dir / "b.jpg").write_bytes(self.jpeg_b)
        self.api.games = {"777": dict(appid="777", source="manual", name="Game 777", path=str(shot_dir), count=2, size="1 KB", latest=0)}
        self.api.allowed_roots = {shot_dir.resolve()}

        pushed = []
        mock_window = MagicMock()
        mock_window.evaluate_js.side_effect = lambda script: pushed.append(script)
        self.api.bind_window(mock_window)

        # list_screenshots自体はImage.openを呼ばず即返却し、バックグラウンドで2件生成してPushすること
        with patch("sssm.library.Image.open", wraps=Image.open) as open_spy:
            listed = self.api.list_screenshots("777")
            self.assertTrue(listed["ok"])
            self.assertEqual(len(listed["images"]), 2)
            # 初回は未生成のため元URIを返す
            self.assertEqual(listed["images"][0]["thumb_uri"], listed["images"][0]["uri"])

        deadline = time.monotonic() + 5
        while len(pushed) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(pushed), 2)
        self.assertIn("thumbnail_ready", pushed[0])
        self.assertGreaterEqual(open_spy.call_count, 2)

        # 生成済みサムネイルはlist_screenshotsで即thumb_uriへ切り替わる
        listed_after = self.api.list_screenshots("777")
        self.assertNotEqual(listed_after["images"][0]["thumb_uri"], listed_after["images"][0]["uri"])

        # clear_cache('thumbnails') と queue_thumbnails が競合せず正常完了する
        cleared = self.api.clear_cache("thumbnails")
        self.assertTrue(cleared["ok"])
        self.assertEqual(cleared["cache"]["thumbnails"], 0)
        bridge = Bridge(self.api)
        queued = bridge.queue_thumbnails("777", ["a.jpg"])
        self.assertTrue(queued["ok"])
        self.assertEqual(queued["queued"], 1)

        # 設定正規化とM2互換設定の保存・取得
        self.assertTrue(bridge.set_shot_density("large")["ok"])
        self.assertTrue(bridge.set_favorite_first(True)["ok"])
        state = bridge.get_initial_state()
        self.assertEqual(state["shot_density"], "large")
        self.assertTrue(state["favorite_first"])
        self.assertFalse(bridge.set_shot_density("invalid")["ok"])

        # ウィンドウ破棄中・未設定時はPushが安全にno-opとなること
        self.api._closing = True
        before = len(pushed)
        self.api._emit_ui_event({"type": "library_changed", "appids": ["777"], "revision": 1, "live_status": "live_ready"})
        self.assertEqual(len(pushed), before)

    @unittest.skipUnless(os.name == "nt", "Windows notifications")
    def test_steam_watcher_pushes_library_changed_event(self):
        """SteamWatcherの変化検知時にlibrary_changedイベントがPush通知されること。"""
        import clr  # noqa: F401
        remote = self.root / "Steam/userdata/1/760/remote"
        folder = remote / "555/screenshots"
        folder.mkdir(parents=True)
        pushed = []
        mock_window = MagicMock()
        mock_window.evaluate_js.side_effect = lambda script: pushed.append(script)
        self.api.bind_window(mock_window)
        self.api.start_live(remote)
        self.assertEqual(self.api.live_status, "live_ready")
        (folder / "snap.jpg").write_bytes(self.jpeg_a)
        deadline = time.monotonic() + 8
        while not any("library_changed" in s for s in pushed) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertTrue(any("library_changed" in s and '"555"' in s for s in pushed))


if __name__ == "__main__":
    unittest.main()
