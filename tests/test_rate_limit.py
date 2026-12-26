import io
import json
import tempfile
import threading
import time
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from PIL import Image
from sssm.backend import ensure_portable_layout
from sssm.operations import SSSMApi, Cancelled
from sssm.network import retry_after
from sssm.messages import LANGUAGES, messages


class RC4Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.paths = ensure_portable_layout(Path(self.temp.name))
        self.api = SSSMApi(self.paths)
        self.api.settings['language'] = 'ja'
        self.api.games = {str(n):dict(appid=str(n), source='steam', name='Game', count=1) for n in range(113)}
        image = io.BytesIO()
        Image.new('RGB',(20,10),'blue').save(image,'JPEG')
        self.image = image.getvalue()
        self.calls = Counter()
        self.waits = []
        self.wait_patch = patch.object(self.api.network,'wait',side_effect=lambda seconds,phase:self.waits.append((seconds,phase)))
        self.wait_patch.start()

    def tearDown(self):
        self.wait_patch.stop()
        for handler in list(self.paths.logger.handlers):
            handler.close()
            self.paths.logger.removeHandler(handler)
        self.temp.cleanup()

    def response(self, url, image=False):
        self.calls[url] += 1
        if image:
            return self.image
        appid = parse_qs(urlsplit(url).query)['appids'][0]
        return json.dumps({appid:{'success':True,'data':{'name':'Localized '+appid,
            'header_image':f'https://shared.steamstatic.com/{appid}/localized.jpg'}}}).encode()

    def assert_total(self, result):
        self.assertEqual(sum(result[key] for key in ('success','cached','fallback','failed')),113)
        self.assertEqual(self.api.status['completed'],113)

    def test_a_112_success_one_404_placeholder_and_negative_cache(self):
        def response(url,image=False):
            if image and ('/112/' in url):
                raise HTTPError(url,404,'Not Found',{},None)
            return self.response(url,image)
        with patch.object(self.api,'_download',side_effect=response):
            result = self.api.refresh_metadata('ja')
        self.assert_total(result)
        self.assertEqual((result['success'],result['fallback'],result['failed']),(112,1,0))
        self.assertTrue(self.api.metadata['112']['localized']['ja']['placeholder'])
        with patch.object(self.api,'_download',side_effect=AssertionError('network')) as network:
            result = self.api.refresh_metadata('ja')
            self.assertEqual(result['cached'],113)
            network.assert_not_called()

    def test_b_87_then_429_retries_same_item_preserves_queue(self):
        limited = False
        def response(url,image=False):
            nonlocal limited
            if 'appids=87&' in url and not limited:
                limited = True
                self.assertEqual(len(self.api.metadata),88)
                raise HTTPError(url,429,'Too Many Requests',{'Retry-After':'14'},None)
            return self.response(url,image)
        with patch.object(self.api,'_download',side_effect=response):
            result = self.api.refresh_metadata('ja')
        self.assert_total(result)
        self.assertEqual(result['success'],113)
        self.assertFalse(self.api.status.get('offline',False))
        self.assertIn((14,'rate_limited'),self.waits)
        self.assertGreater(self.api.network.slowdown,1)
        self.assertTrue((self.paths.cache/'artwork/ja/112.jpg').is_file())

    def test_restart_87_cached_fetches_only_missing_26(self):
        for n in range(87):
            self.api.metadata[str(n)] = {'localized':{'ja':{'name':'Cached','updated':time.time()}}}
            (self.paths.metadata/f'{n}_ja.jpg').write_bytes(self.image)
        self.api.metadata_file.write_text(json.dumps(self.api.metadata),encoding='utf-8')
        restarted = SSSMApi(self.paths)
        restarted.games = self.api.games
        with patch.object(restarted.network,'wait'), patch.object(restarted,'_download',side_effect=self.response):
            result = restarted.refresh_metadata('ja')
        self.assertEqual((result['cached'],result['success']),(87,26))
        self.assertEqual(sum('api/appdetails' in url for url in self.calls),26)

    def test_exhausted_429_is_finite_not_offline_and_all_accounted(self):
        with patch.object(self.api,'_download',side_effect=HTTPError('https://store.steampowered.com',429,'Limit',{},None)) as call:
            result = self.api.refresh_metadata('ja')
        self.assertEqual(call.call_count,6)
        self.assert_total(result)
        self.assertEqual(self.api.status['issue'],'rate_limited')
        self.assertFalse(self.api.status['offline'])

    def test_http_classification_and_retry_limits(self):
        self.api.games = {'0':self.api.games['0']}
        for error,calls,offline in [(HTTPError('https://store.steampowered.com',403,'Forbidden',{},None),1,False),
                                  (HTTPError('https://store.steampowered.com',503,'Unavailable',{},None),4,False),
                                  (TimeoutError(),4,False)]:
            with self.subTest(error=type(error).__name__),patch.object(self.api,'_download',side_effect=error) as call:
                result = self.api.refresh_metadata('ja')
                self.assertEqual(result['failed'],1)
                self.assertEqual(call.call_count,calls)
                self.assertEqual(self.api.status.get('offline',False),offline)

    def test_retry_after_formats(self):
        self.assertEqual(retry_after('120'),120)
        self.assertEqual(retry_after('Thu, 01 Jan 1970 00:02:00 GMT',now=60),60)
        self.assertEqual(retry_after('Thu, 01 Jan 1970 00:00:00 GMT',now=60),0)
        self.assertIsNone(retry_after('invalid'))

    def test_wait_countdown_and_cancel(self):
        self.wait_patch.stop()
        caught = []
        def waiting():
            try:
                self.api.network.wait(120,'rate_limited')
            except Cancelled:
                caught.append(True)
        thread = threading.Thread(target=waiting)
        thread.start()
        try:
            deadline=time.monotonic()+2
            while self.api.status.get('phase')!='rate_limited' and time.monotonic()<deadline:
                time.sleep(.01)
            status = self.api.operation_status()['status']
            self.assertGreater(status['wait_seconds'],115)
            self.api.cancel_refresh()
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertTrue(caught)
        finally:
            self.api.stop.set()
            thread.join(2)

    def test_duplicate_job_is_not_started(self):
        entered, release = threading.Event(), threading.Event()
        def operation(*args,**kwargs):
            entered.set()
            release.wait(2)
        with patch.object(self.api,'refresh_metadata',side_effect=operation) as refresh:
            self.api.begin_operation('metadata')
            self.assertTrue(entered.wait(1))
            self.assertTrue(self.api.begin_operation('metadata')['busy'])
            release.set()
            self.assertTrue(self.api.job_lock.acquire(timeout=2))
            self.api.job_lock.release()
            self.assertEqual(refresh.call_count,1)
            self.assertFalse(self.api.status['running'])

    def test_clear_current_invalidates_placeholder_but_keeps_screenshots(self):
        shot = Path(self.temp.name)/'original.jpg'
        shot.write_bytes(self.image)
        self.api.metadata['0']={'localized':{'ja':{'placeholder':True,'updated':time.time()},'en':{'updated':100}}}
        self.api.clear_cache('current')
        self.assertEqual(self.api.metadata['0']['localized']['ja']['updated'],0)
        self.assertEqual(self.api.metadata['0']['localized']['en']['updated'],100)
        self.assertEqual(shot.read_bytes(),self.image)

    def test_all_messages_translated_with_matching_parameters(self):
        import re
        locales = [messages(lang) for lang in LANGUAGES]
        for locale in locales:
            self.assertEqual(set(locale), set(locales[0]))
        for key in locales[0]:
            values = [locale[key] for locale in locales]
            self.assertEqual(len(values),9,key)
            self.assertTrue(all(values),key)
            parameters=re.findall(r'\{\w+\}',values[0])
            for value in values:
                self.assertEqual(re.findall(r'\{\w+\}',value),parameters,key)
        for language in LANGUAGES:
            self.assertIn('rate_limit_body',messages(language))
            locale=json.loads((Path('locales')/(language+'.json')).read_text(encoding='utf-8'))
            self.assertTrue(locale['cache_safe'])

if __name__ == '__main__':
    unittest.main()
