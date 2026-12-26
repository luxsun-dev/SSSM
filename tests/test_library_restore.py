import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch, MagicMock
from sssm.backend import ensure_portable_layout
from sssm.operations import SSSMApi
from sssm.transport import SteamTransport, validate

class RC6Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.api=SSSMApi(ensure_portable_layout(Path(self.temp.name)))
        self.api.games={str(i):dict(appid=str(i),name='Game '+str(i),source='steam',count=1) for i in range(3)}
    def tearDown(self):
        self.api.shutdown();self.api.transport.close()
        for h in list(self.api.paths.logger.handlers):h.close();self.api.paths.logger.removeHandler(h)
        self.temp.cleanup()
    def test_privacy_and_hidden_persist_without_changing_paths(self):
        self.api.settings['steam_path']='D:/Private/Steam'
        self.api.set_streamer_mode(True);self.api.set_game_hidden('1',True)
        settings=json.loads(self.api.paths.settings.read_text())
        self.assertTrue(settings['streamer_mode']);self.assertEqual(settings['hidden_appids'],['1'])
        self.assertEqual(settings['steam_path'],'D:/Private/Steam')
        self.api.games['1']['count']=29
        self.assertTrue(self.api._display_game(self.api.games['1'])['hidden'])
        self.api.set_streamer_mode(False)
        self.assertTrue(self.api._display_game(self.api.games['1'])['hidden'])
        self.api.set_game_hidden('1',False)
        self.assertEqual(self.api._display_game(self.api.games['1'])['count'],29)
    def fill(self,month=None,count=50):
        now=datetime.now()
        for appid in self.api.games:
            self.api.shot_index[appid]={str(n):dict(filename=str(n),timestamp=datetime(now.year-1-n%3,month or now.month,1+n%25).timestamp(),uri='file:///synthetic.jpg',size=1) for n in range(count)}
    def test_memories_month_diversity_cap_and_hidden(self):
        self.fill();self.api.set_game_hidden('1',True)
        result=self.api.get_memories()['images']
        self.assertEqual(len(result),30)
        self.assertEqual({s['appid'] for s in result},{'0','2'})
        self.assertGreater(len({datetime.fromtimestamp(s['timestamp']).year for s in result}),1)
        self.assertTrue(all(datetime.fromtimestamp(s['timestamp']).month==datetime.now().month for s in result))
        self.assertTrue(all(a['appid']!=b['appid'] for a,b in zip(result,result[1:])))
    def test_memories_sparse_month_expands_history_and_handles_empty(self):
        self.fill(month=(datetime.now().month+5)%12+1,count=4)
        self.assertEqual(len(self.api.get_memories()['images']),12)
        for appid in self.api.games:self.api.set_game_hidden(appid,True)
        self.assertEqual(self.api.get_memories()['images'],[])
    def test_transport_reuses_connection_and_rejects_external_redirect(self):
        for url in ['http://store.steampowered.com/','https://evil.test/','https://store.steampowered.com.evil.test/','https://user@store.steampowered.com/']:
            with self.assertRaises(ValueError):validate(url)
        with patch('sssm.transport.urllib.request.getproxies',return_value={}),patch('sssm.transport.http.client.HTTPSConnection') as factory:
            conn=factory.return_value;response=MagicMock();response.status=200;conn.getresponse.return_value=response
            transport=SteamTransport()
            for _ in range(2):
                with transport.open('https://store.steampowered.com/api/appdetails',{}) as stream:pass
            self.assertEqual(factory.call_count,1)
            response.status=302;response.headers={'Location':'https://evil.test/'}
            with self.assertRaises(ValueError):
                with transport.open('https://store.steampowered.com/api/appdetails',{}):pass
            self.assertEqual(transport.connections,{})
    def test_store_and_artwork_pacing_are_separate_with_global_429(self):
        with patch.object(self.api,'_download',return_value=b'{}'),patch.object(self.api.network,'wait'):
            self.api.network.request('https://store.steampowered.com/api/appdetails')
            self.assertGreater(self.api.network.next_request[False],0)
            self.assertEqual(self.api.network.next_request[True],0)

if __name__=='__main__':unittest.main()
