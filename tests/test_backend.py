import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from sssm.backend import ensure_portable_layout
from sssm.operations import SSSMApi


def _http_response(body: bytes, content_type: str):
    """SteamTransport.open が返すレスポンスを模擬するヘルパー。"""
    chunks = [body, b""]
    resp = MagicMock()
    resp.status = 200
    resp.headers = {"Content-Type": content_type}
    resp.read1.side_effect = lambda _n: chunks.pop(0) if chunks else b""
    ctx = MagicMock()
    ctx.__enter__.return_value = resp
    ctx.__exit__.return_value = False
    return ctx


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.steam = self.root / "Steam"
        self.shots = self.steam / "userdata" / "76561190000000001" / "760" / "remote" / "123" / "screenshots"
        self.shots.mkdir(parents=True)
        Image.new("RGB", (32, 18), "navy").save(self.shots / "safe.jpg")
        config = self.steam / "userdata" / "76561190000000001" / "config"
        config.mkdir()
        (config / "localconfig.vdf").write_text('"PersonaName" "Player One"', encoding="utf-8")
        paths = ensure_portable_layout(self.root / "portable")
        paths.settings.write_text(json.dumps({"steam_path": str(self.steam), "selected_account": "76561190000000001", "language": "en"}), encoding="utf-8")
        self.api = SSSMApi(paths)

    def tearDown(self):
        # サムネイル生成スレッド等による一時ファイルロックを残さず終了する
        self.api.shutdown()
        for handler in list(self.api.paths.logger.handlers):
            handler.close()
            self.api.paths.logger.removeHandler(handler)
        self.temp.cleanup()

    def test_portable_layout_and_account_discovery(self):
        scan = self.api.scan_library()
        self.assertTrue(scan["ok"])
        self.assertEqual(scan["accounts"][0]["name"], "Player One")
        state = self.api.get_initial_state()
        self.assertTrue(state["ok"])
        self.assertEqual(state["accounts"][0]["name"], "Player One")
        self.assertTrue(str(self.api.paths.data).startswith(str(self.root / "portable")))

    def test_scan_and_list_screenshots(self):
        games = self.api.scan_library()["games"]
        self.assertEqual(len(games), 1)
        self.assertEqual(games[0]["appid"], "123")
        shots = self.api.list_screenshots("123")["images"]
        self.assertEqual(shots[0]["filename"], "safe.jpg")

    def test_path_traversal_is_rejected(self):
        self.api.scan_library()
        self.assertIsNone(self.api._validated_files("123", ["..\\private.jpg"]))
        self.assertFalse(self.api.delete_images("123", ["..\\private.jpg"])["ok"])

    def test_delete_targets_only_validated_file(self):
        self.api.scan_library()
        with patch("sssm.backend.recycle_files", return_value=1) as recycle:
            result = self.api.delete_images("123", ["safe.jpg"])
        self.assertTrue(result["ok"])
        self.assertEqual(recycle.call_args.args[0][0], self.shots / "safe.jpg")
        self.assertEqual(result["deleted"], 1)

    def test_delete_recycles_matching_steam_thumbnails_and_counts_screenshots(self):
        thumbs = self.shots / "thumbnails"
        thumbs.mkdir()
        for path in (self.shots / "second.jpg", self.shots / "keep.jpg",
                     thumbs / "safe.jpg", thumbs / "second.jpg", thumbs / "keep.jpg"):
            path.write_bytes((self.shots / "safe.jpg").read_bytes())
        self.api.scan_library()
        expected = {self.shots / name for name in
                    ("safe.jpg", "second.jpg", "thumbnails/safe.jpg", "thumbnails/second.jpg")}

        def recycle_mock(files):
            self.assertEqual(set(files), expected)
            self.assertEqual(len(files), 4)
            for file in files:
                file.unlink()
            return len(files)

        with patch("sssm.backend.recycle_files", side_effect=recycle_mock):
            result = self.api.delete_images("123", ["safe.jpg", "second.jpg", "safe.jpg"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["deleted"], 2)
        self.assertTrue(all(not path.exists() for path in expected))
        self.assertTrue((self.shots / "keep.jpg").is_file())
        self.assertTrue((thumbs / "keep.jpg").is_file())

    def test_delete_preserves_manual_folder_thumbnails(self):
        thumbs = self.shots / "thumbnails"
        thumbs.mkdir()
        (thumbs / "safe.jpg").write_bytes(b"manual thumbnail")
        self.api.scan_library()
        self.api.games["123"]["source"] = "manual"
        with patch("sssm.backend.recycle_files", return_value=1) as recycle:
            self.assertTrue(self.api.delete_images("123", ["safe.jpg"])["ok"])
        self.assertEqual(recycle.call_args.args[0], [self.shots / "safe.jpg"])

    def test_language_and_favorite_persist(self):
        self.api.scan_library()
        self.assertTrue(self.api.set_language("de")["ok"])
        self.assertTrue(self.api.toggle_favorite("123")["favorite"])
        self.assertEqual(json.loads(self.api.paths.settings.read_text(encoding="utf-8"))["language"], "de")

    def test_game_name_and_art_switch_with_language_cache(self):
        # 言語別の有効なJPEGキャッシュをArtworkCache経由でartwork_key切替検証する
        self.api.metadata["123"] = {
            "localized": {
                "en": {"name": "English Game", "header_image": "https://shared.steamstatic.com/en.jpg"},
                "ja": {"name": "日本語ゲーム", "header_image": "https://shared.steamstatic.com/ja.jpg"},
            }
        }
        buf_en = io.BytesIO()
        Image.new("RGB", (32, 18), "red").save(buf_en, "JPEG")
        buf_ja = io.BytesIO()
        Image.new("RGB", (32, 18), "green").save(buf_ja, "JPEG")
        (self.api.paths.metadata / "123_en.jpg").write_bytes(buf_en.getvalue())
        (self.api.paths.metadata / "123_ja.jpg").write_bytes(buf_ja.getvalue())

        english = self.api.scan_library()["games"][0]
        self.assertEqual(english["name"], "English Game")
        self.assertTrue(english["artwork_key"].startswith("artwork/en/123.jpg:"))
        self.assertTrue(self.api.get_artwork("123", english["artwork_key"])["image"].startswith("data:image/jpeg;base64,"))

        self.api.set_language("ja")
        japanese = self.api.scan_library()["games"][0]
        self.assertEqual(japanese["name"], "日本語ゲーム")
        self.assertTrue(japanese["artwork_key"].startswith("artwork/ja/123.jpg:"))
        self.assertTrue(self.api.get_artwork("123", japanese["artwork_key"])["image"].startswith("data:image/jpeg;base64,"))

    def test_metadata_refresh_writes_requested_language_cache(self):
        self.api.scan_library()
        payload = json.dumps({
            "response": {
                "store_items": [
                    {
                        "appid": 123,
                        "success": 1,
                        "name": "日本語ゲーム",
                        "assets": {
                            "asset_url_format": "steam/apps/123/${FILENAME}?t=1700000000",
                            "header": "hash123/header.jpg",
                            "last_modified": 1700000000,
                        },
                    }
                ]
            }
        }).encode("utf-8")
        buf = io.BytesIO()
        Image.new("RGB", (32, 18), "blue").save(buf, "JPEG")
        responses = [
            _http_response(payload, "application/json"),
            _http_response(buf.getvalue(), "image/jpeg"),
        ]
        with patch.object(self.api.network, "wait"), patch.object(self.api.transport, "open", side_effect=responses) as transport_open:
            result = self.api.refresh_metadata("ja")
        self.assertEqual(result["completed"], 1)
        self.assertEqual(self.api.metadata["123"]["localized"]["ja"]["name"], "日本語ゲーム")
        art_file = self.api.artwork.path("123", "ja")
        self.assertTrue(art_file.is_file())
        self.assertTrue(self.api.artwork.valid(art_file))
        self.assertIn("japanese", transport_open.call_args_list[0].args[0])

    def test_cache_clear_preserves_favorites(self):
        self.api.scan_library()
        self.api.toggle_favorite("123")
        result = self.api.clear_cache("all")
        self.assertTrue(result["ok"])
        self.assertTrue(self.api.metadata["123"]["favorite"])

    def test_delete_all_screenshots_prunes_empty_game_and_restore_skips_zero(self):
        """ゲーム内の全スクリーンショット削除で即座に一覧から除外され、再起動復元でも0枚ゲームが出ないこと。"""
        self.api.scan_library()
        self.assertIn("123", self.api.games)

        def recycle_mock(files):
            for file in files:
                if file.is_file():
                    file.unlink()
            return len(files)

        with patch("sssm.backend.recycle_files", side_effect=recycle_mock):
            result = self.api.delete_images("123", ["safe.jpg"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(result["remaining"], 0)
        self.assertTrue(result["removed"])
        self.assertNotIn("123", self.api.games)
        self.assertNotIn("123", self.api.shot_index)

        # キャッシュファイルに万が一0枚ゲームが保存されていてもrestore_libraryで無視されること
        lib_file = self.api.paths.cache / "library.json"
        saved = json.loads(lib_file.read_text(encoding="utf-8"))
        saved["games"] = [dict(appid="123", name="Empty", source="steam", path=str(self.shots.resolve()), count=0, size="0 B", latest=0)]
        lib_file.write_text(json.dumps(saved), encoding="utf-8")
        reloaded = SSSMApi(self.api.paths)
        self.assertNotIn("123", reloaded.games)
        reloaded.shutdown()

    def test_list_screenshots_prunes_externally_emptied_game(self):
        """外部でフォルダ内の画像を全削除した後に一覧取得すると0枚ゲームを除外すること。"""
        self.api.scan_library()
        (self.shots / "safe.jpg").unlink()
        res = self.api.list_screenshots("123")
        self.assertTrue(res["ok"])
        self.assertTrue(res["removed"])
        self.assertIsNone(res["game"])
        self.assertEqual(res["images"], [])
        self.assertNotIn("123", self.api.games)

    def test_display_game_marks_delisted_steam_games_unavailable(self):
        """ストアから削除・配信終了したSteamゲームのみunavailable=Trueとして識別できること。"""
        self.api.scan_library()
        self.api.metadata["123"] = {"localized": {"ja": {"unavailable": True, "fallback": True}}}
        self.api.set_language("ja")
        shown = self.api._display_game(self.api.games["123"])
        self.assertTrue(shown["unavailable"])

        self.api.metadata["123"]["localized"]["ja"] = {"name": "Active Game", "unavailable": False}
        shown_active = self.api._display_game(self.api.games["123"])
        self.assertFalse(shown_active["unavailable"])

    def test_thumbnail_rebuild_and_preferred_uri(self):
        self.api.scan_library()
        result = self.api.refresh_thumbnails()
        self.assertEqual(result["completed"], 1)
        shot = self.api.list_screenshots("123")["images"][0]
        self.assertNotEqual(shot["thumb_uri"], shot["uri"])
        self.assertTrue(Path(shot["thumb_uri"].replace("file:///", "")).exists())


if __name__ == "__main__":
    unittest.main()
