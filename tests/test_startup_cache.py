import json
import tempfile
import unittest
import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from sssm.backend import ensure_portable_layout
from sssm.operations import SSSMApi


class CachedStartupTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.steam=self.root/'Steam'
        self.shots=self.steam/'userdata/1/760/remote/123/screenshots'
        self.shots.mkdir(parents=True)
        Image.new('RGB',(8,8)).save(self.shots/'test.jpg')
        self.paths=ensure_portable_layout(self.root/'app')
        self.paths.settings.write_text(json.dumps(dict(steam_path=str(self.steam),selected_account='1',language='ja',manual_folders=[],hidden_appids=['123'],streamer_mode=True)))
        self.api=SSSMApi(self.paths)

    def tearDown(self):
        self.api.shutdown()
        for handler in list(self.paths.logger.handlers):
            handler.close();self.paths.logger.removeHandler(handler)
        self.temp.cleanup()

    def test_cached_library_available_without_scan_or_cache_walk(self):
        self.api.scan_library()
        self.api.toggle_favorite('123')
        self.api.shutdown()
        with patch.object(SSSMApi,'_steam_path',side_effect=AssertionError('startup scan')), patch.object(SSSMApi,'cache_stats',side_effect=AssertionError('cache walk')):
            restored=SSSMApi(self.paths)
            state=restored.get_initial_state()
            self.assertTrue(state['cached_library'])
            self.assertEqual(state['games'][0]['count'],1)
            self.assertTrue(state['games'][0]['hidden'])
            self.assertTrue(state['games'][0]['favorite'])
            self.assertTrue(state['streamer_mode'])
            restored.shutdown()

    def test_scan_does_not_blank_cached_library_and_handles_removed_folder(self):
        self.api.scan_library()
        original=self.api._index_folder
        def index(*args):
            self.assertIn('123',self.api.games)
            return original(*args)
        with patch.object(self.api,'_index_folder',side_effect=index):self.api.scan_library()
        self.shots.rename(self.shots.with_name('moved'))
        self.api.scan_library()
        self.assertEqual(self.api.games,{})
        self.assertEqual(self.api.status['warning'],'library_check_warning')

    def test_bad_cache_and_changed_settings_fall_back(self):
        self.api.scan_library()
        self.api.settings['selected_account']='2';self.api._save_settings()
        restored=SSSMApi(self.paths)
        self.assertFalse(restored.cached_library)
        restored.shutdown()

        (self.paths.cache/'library.json').write_text('{broken')
        restored=SSSMApi(self.paths)
        self.assertFalse(restored.cached_library)
        self.assertEqual(restored.startup_notice,'library_check_warning')
        restored.shutdown()

    def test_hidden_still_excluded_from_early_memories(self):
        self.api.scan_library();self.api.shutdown()
        restored=SSSMApi(self.paths)
        self.assertEqual(restored.get_memories()['images'],[])
        restored.shutdown()


class BuildModeTests(unittest.TestCase):
    def test_unpacked_mode_does_not_touch_existing_release(self):
        spec=importlib.util.spec_from_file_location('build_release_test',Path('scripts/build_release.py'))
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            # リリース必須ファイル一式（MIT LICENSE を含む）を仮配置してビルド処理を検証する
            for name in ['main.py','updater_main.py','SSSM.spec','SSSM.exe.config','requirements.txt','assets/icon.ico','web/app.js','README.md','README_en.md','LICENSE','THIRD_PARTY_NOTICES.md']:
                p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('MIT License\n' if name=='LICENSE' else '',encoding='utf-8')
            (root/'release').mkdir()
            existing=root/'release'/f'SSSM_Portable_v{module.__version__}.zip'
            existing.write_bytes(b'keep existing release')
            def build(command,**kwargs):
                self.assertIn('PyInstaller',command)
                self.assertNotIn('--clean',command)
                output=root/'.build/test-dist/SSSM_Portable';output.mkdir(parents=True)
                (output/'SSSM.exe').write_bytes(b'fixture')
            previous=Path.cwd()
            try:
                with patch.object(module.platform,'machine',return_value='AMD64'),patch.object(module,'ROOT',root),patch.object(sys,'argv',['build_release.py','--test-build']),patch.object(sys,'executable',str(root/'.build/python312/python.exe')),patch.object(module.subprocess,'run',side_effect=build) as run,patch.dict(module.os.environ):
                    module.main()
                    self.assertEqual(run.call_count,1)
                self.assertEqual(existing.read_bytes(),b'keep existing release')
                self.assertEqual(len(list((root/'release').iterdir())),1)
                # Portable出力先に MIT LICENSE が同梱されていることを検証する
                copied_license = root/'.build/test-dist/SSSM_Portable/LICENSE'
                self.assertTrue(copied_license.exists())
                self.assertIn('MIT License', copied_license.read_text(encoding='utf-8'))
            finally:
                import os
                os.chdir(previous)
                tempfile.tempdir=None
