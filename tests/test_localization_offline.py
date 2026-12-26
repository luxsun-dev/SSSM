import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from sssm.backend import ensure_portable_layout
from sssm.operations import SSSMApi
from sssm.bridge import Bridge
from sssm.language import choose_language
from sssm.startup import initial_document

class RC3Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.paths = ensure_portable_layout(Path(self.temp.name)/'日本語 Portable')
        self.api = SSSMApi(self.paths)
        self.api.games['123'] = dict(appid='123',source='steam',name='Game 123',favorite=False,count=1)

    def tearDown(self):
        for handler in list(self.paths.logger.handlers):
            handler.close()
            self.paths.logger.removeHandler(handler)
        self.temp.cleanup()

    def test_bridge_exposes_only_actions_not_native_runtime(self):
        bridge = Bridge(self.api)
        for forbidden in ('window','paths','metadata','lock','native','__dict__'):
            self.assertNotIn(forbidden, dir(bridge))
        with self.assertRaises(AttributeError):
            getattr(bridge,'window')
        from sssm import __version__
        self.assertEqual(bridge.get_initial_state()['version'],__version__)

    def test_first_frame_uses_windows_language_and_saved_choice_wins(self):
        with patch('sssm.language.windows_language',return_value='ja-JP'):
            self.assertEqual(choose_language(self.paths.settings),'ja')
            self.api.set_language('en')
            self.assertEqual(choose_language(self.paths.settings),'en')
        self.api.set_language('ja')
        initial_document(self.paths,self.api)
        html = (self.paths.work/'startup.html').read_text(encoding='utf-8')
        self.assertIn('<html lang="ja"',html)
        self.assertIn('SSSMを起動しています',html)

    def test_language_round_trip_reuses_verified_artwork_without_network(self):
        image = io.BytesIO()
        Image.new('RGB',(32,16),'navy').save(image,'JPEG')
        def download(url,image=False):
            if image:
                return artwork
            return json.dumps({'123':{'success':True,'data':{'name':url.split('l=')[-1],
                'header_image':'https://cdn.akamai.steamstatic.com/steam/apps/123/header.jpg'}}}).encode()
        artwork = image.getvalue()
        with patch.object(self.api.network,'wait'), patch.object(self.api,'_download',side_effect=download):
            self.api.refresh_metadata('ja')
            self.api.refresh_metadata('en')
        with patch.object(self.api,'_download',side_effect=AssertionError('Unexpected network access')) as network:
            result = self.api.refresh_metadata('ja')
            self.assertEqual(result['cached'],1)
            network.assert_not_called()
        self.assertTrue((self.paths.cache/'artwork/ja/123.jpg').is_file())
        self.assertTrue((self.paths.cache/'artwork/en/123.jpg').is_file())

    def test_offline_circuit_breaker_keeps_local_games(self):
        for n in range(4):
            self.api.games[str(n)] = dict(appid=str(n),source='steam',name='Test',favorite=False,count=1)
        with patch.object(self.api.network,'wait'), patch.object(self.api,'_download',side_effect=TimeoutError('offline')) as network:
            result = self.api.refresh_metadata('en')
        self.assertEqual(result['failed'],5)
        self.assertTrue(self.api.status['offline'])
        # バッチGetItemsは1バッチ×4試行で早期にサーキットブレーカ発動し、appdetailsへの二重リトライを行わない
        self.assertEqual(network.call_count,4)
        self.assertEqual(len(self.api.games),5)
