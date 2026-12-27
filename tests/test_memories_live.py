import io
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from sssm.backend import ensure_portable_layout
from sssm.operations import SSSMApi


class RC5Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.paths=ensure_portable_layout(Path(self.temp.name)/'Portable')
        self.api=SSSMApi(self.paths)
        self.api.settings['language']='ja'
        self.api.games={'123':dict(appid='123',name='Game 123',source='steam',count=1,size='1 KB')}
        buffer=io.BytesIO();Image.new('RGB',(32,16),'navy').save(buffer,'JPEG');self.jpeg=buffer.getvalue()

    def tearDown(self):
        self.api.shutdown()
        for h in list(self.paths.logger.handlers):h.close();self.paths.logger.removeHandler(h)
        self.temp.cleanup()

    def test_legacy_migration_and_old_games_json_no_download(self):
        # TTL内キャッシュの移行ではネットワーク通信が発生しないことを検証する
        now = time.time()
        old={'123':{'favorite':True,'localized':{'ja':{'name':'日本語名','updated':now},'en':{'name':'English','updated':now}}}}
        self.api.metadata_file.write_text(json.dumps(old),encoding='utf-8')
        for lang in ('ja','en'):(self.paths.metadata/f'123_{lang}.jpg').write_bytes(self.jpeg)
        self.api.metadata=old
        with patch.object(self.api,'_download',side_effect=AssertionError('network')) as network:
            for lang in ('ja','en','ja'):
                self.api.set_language(lang)
                result=self.api.refresh_metadata(lang)
                self.assertEqual(result['cached'],1)
                self.assertEqual(self.api._display_game(self.api.games['123'])['name'],old['123']['localized'][lang]['name'])
            network.assert_not_called()
        self.assertEqual((self.paths.cache/'artwork/ja/123.jpg').read_bytes(),self.jpeg)
        self.assertFalse((self.paths.metadata/'123_ja.jpg').exists())
        self.assertEqual(list(self.paths.cache.rglob('*.json')),[self.api.metadata_file])

    def test_failed_migration_keeps_old(self):
        old=self.paths.metadata/'123_ja.jpg';old.write_bytes(self.jpeg)
        with patch('sssm.artwork.os.replace',side_effect=OSError('read only')):
            self.assertEqual(self.api.artwork.path('123','ja'),old)
        self.assertEqual(old.read_bytes(),self.jpeg)

    def test_missing_image_reuses_title_and_header_no_store(self):
        self.api.metadata={'123':{'localized':{'ja':{'name':'日本語','header_image':'https://shared.steamstatic.com/123.jpg','updated':1}}}}
        def download(url,image=False):
            self.assertTrue(image,'No Store request needed')
            return self.jpeg
        with patch.object(self.api.network,'wait'),patch.object(self.api,'_download',side_effect=download) as network:
            result=self.api.refresh_metadata('ja')
        self.assertEqual(network.call_count,1)
        self.assertEqual(result['success'],1)

    def test_corrupt_image_is_refetched_but_local_name_not_localized(self):
        target=self.api.artwork.path('123','ja');target.write_bytes(b'corrupt')
        self.api.metadata={'123':{'local_name':'English local fallback'}}
        def download(url,image=False):
            return self.jpeg if image else b'{"123":{"success":false}}'
        with patch.object(self.api.network,'wait'),patch.object(self.api,'_download',side_effect=download):
            self.api.refresh_metadata('ja')
        local=self.api.metadata['123']['localized']['ja']
        self.assertNotIn('name',local)
        self.assertEqual(self.api._display_game(self.api.games['123'])['name'],'English local fallback')
        self.assertTrue(self.api.artwork.valid(target))

    def test_rate_limit_no_header_waits_at_least_120s(self):
        from urllib.error import HTTPError
        waits=[]
        with patch.object(self.api.network,'wait',side_effect=lambda seconds,phase:waits.append((seconds,phase))),patch.object(self.api,'_download',side_effect=[HTTPError('https://store.steampowered.com',429,'Limit',{},None),b'{}']):
            self.api.network.request('https://store.steampowered.com/api/appdetails')
        delay=next(seconds for seconds,phase in waits if phase=='rate_limited')
        self.assertGreaterEqual(delay,120);self.assertLessEqual(delay,150)
        self.assertGreaterEqual(self.api.network.slowdown,2.7)

    def test_memories_multiple_games_today_then_season_then_random(self):
        today=datetime.now()
        past=today.replace(year=today.year-1,day=min(today.day,28))
        # Use exact month/day safely even on February 29.
        if today.month==2 and today.day==29:past=today.replace(year=today.year-4)
        else:past=today.replace(year=today.year-1)
        self.api.games['456']=dict(appid='456',name='Other',source='steam',count=1)
        for appid in ('123','456'):
            self.api.shot_index[appid]={'a.jpg':dict(filename='a.jpg',timestamp=past.timestamp(),uri='file:///test.jpg',size=1)}
        shots=self.api.get_memories()['images'];self.assertEqual({s['appid'] for s in shots},{'123','456'})
        for entries in self.api.shot_index.values():entries['a.jpg']['timestamp']=(past+timedelta(days=2)).timestamp()
        self.assertEqual(len(self.api.get_memories()['images']),2)
        for entries in self.api.shot_index.values():entries['a.jpg']['timestamp']=(past+timedelta(days=60)).timestamp()
        self.assertEqual(len(self.api.get_memories()['images']),2)

    @unittest.skipUnless(os.name=='nt','Windows notifications')
    def test_windows_notifications_write_completion_and_new_app(self):
        import clr
        root=Path(self.temp.name)/'Steam/userdata/1/760/remote';folder=root/'123/screenshots';folder.mkdir(parents=True)
        self.api.games['123'].update(path=str(folder),count=0)
        self.api.allowed_roots.add(folder.resolve());self.api._index_folder('123',folder)
        self.api.start_live(root)
        self.assertEqual(self.api.live_status,'live_ready')
        path=folder/'new.jpg'
        with path.open('wb') as output:
            output.write(self.jpeg[:40]);output.flush();time.sleep(1.2)
            self.assertEqual(self.api.games['123']['count'],0)
            output.write(self.jpeg[40:]);output.flush()
        deadline=time.monotonic()+8
        while self.api.games['123']['count']!=1 and time.monotonic()<deadline:time.sleep(.1)
        self.assertEqual(self.api.games['123']['count'],1)
        self.assertEqual(len(self.api.list_screenshots('123')['images']),1)
        newer=root/'456/screenshots';newer.mkdir(parents=True);(newer/'capture.jpg').write_bytes(self.jpeg)
        deadline=time.monotonic()+8
        while self.api.games.get('456',{}).get('count')!=1 and time.monotonic()<deadline:time.sleep(.1)
        self.assertEqual(self.api.games['456']['count'],1)
        path.unlink()
        deadline=time.monotonic()+8
        while '123' in self.api.games and time.monotonic()<deadline:time.sleep(.1)
        self.assertNotIn('123',self.api.games)

if __name__=='__main__':unittest.main()
