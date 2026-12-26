import io
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from sssm.updater import UpdateService, select_release, stage_archive, digest, validate_download_url, SafeRedirect
from sssm.update_helper import apply_files
from sssm.release_config import REPOSITORY_URL


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'data').mkdir()
        (self.root / 'data/settings.json').write_text('private settings')
        (self.root / 'SSSM.exe').write_bytes(b'old')

    def tearDown(self):
        self.temp.cleanup()

    def archive(self, extra=None):
        archive = self.root / 'test.zip'
        with zipfile.ZipFile(archive, 'w') as output:
            for name, content in {'SSSM.exe': b'new', 'SSSMUpdater.exe': b'helper', 'release.json': b'{"version":"1.0.1"}', **(extra or {})}.items():
                info=zipfile.ZipInfo('SSSM_Portable/' + name)
                info.filename='SSSM_Portable/' + name
                output.writestr(info, content)
        return archive

    def test_version_channels_draft_and_numeric_order(self):
        releases = [{'tag_name': value} for value in ['v1.0.0', 'v1.0.1', 'v1.0.2-beta.1', 'v1.0.2-rc.1']]
        releases.append({'tag_name':'v9.0.0','draft':True})
        self.assertIsNone(select_release([releases[0]], '1.0.0'))
        self.assertEqual(select_release(releases, '1.0.0')['tag_name'], 'v1.0.1')
        self.assertEqual(select_release(releases, '1.0.0-beta.1')['tag_name'], 'v1.0.2-rc.1')
        self.assertEqual(select_release([{'tag_name':'v1.0.0-beta.10'},{'tag_name':'v1.0.0-beta.2'}], '1.0.0-beta.1')['tag_name'], 'v1.0.0-beta.10')
        self.assertIsNone(select_release([{'tag_name':'v1.0.1','prerelease':True}], '1.0.0'))

    def test_hash_mismatch_does_not_touch_app(self):
        archive = self.archive()
        with self.assertRaises(ValueError):
            stage_archive(archive, '0'*64, self.root/'stage', '1.0.1')
        self.assertFalse((self.root/'stage').exists())
        self.assertEqual((self.root/'SSSM.exe').read_bytes(), b'old')

    def test_unsafe_paths_and_data_are_rejected(self):
        for name in ['../outside', '/absolute', 'data/settings.json', '_internal/../../outside', '_internal/C:bad', '_internal/NUL.txt', '_internal/test.', '_internal/a\\b']:
            archive = self.archive({name:b'unsafe'})
            with self.assertRaises(ValueError, msg=name):
                stage_archive(archive, digest(archive), self.root/'stage', '1.0.1')
        self.assertEqual((self.root/'data/settings.json').read_text(), 'private settings')

    def test_apply_and_helper_replacement_preserve_data(self):
        archive = self.archive()
        stage = self.root/'stage'
        stage_archive(archive, digest(archive), stage, '1.0.1')
        job = self.root/'data/updates/job';job.mkdir(parents=True)
        apply_files(self.root, stage, job)
        self.assertEqual((self.root/'SSSM.exe').read_bytes(), b'new')
        self.assertEqual((self.root/'SSSMUpdater.exe').read_bytes(), b'helper')
        self.assertEqual((self.root/'data/settings.json').read_text(), 'private settings')

    def test_apply_replaces_license_and_internal_while_preserving_data(self):
        # LICENSE および _internal/ 配下の置換時にも data/ が保護されることを検証する
        (self.root / 'LICENSE').write_text('old terms', encoding='utf-8')
        internal = self.root / '_internal'
        internal.mkdir()
        (internal / 'stale.dll').write_bytes(b'stale')
        archive = self.archive({
            'LICENSE': b'MIT License\n\nCopyright (c) 2026 luxsun-dev\n',
            '_internal/runtime.dll': b'new-runtime',
        })
        stage = self.root / 'stage'
        stage_archive(archive, digest(archive), stage, '1.0.1')
        job = self.root / 'data/updates/job'
        job.mkdir(parents=True)
        apply_files(self.root, stage, job)
        self.assertIn('MIT License', (self.root / 'LICENSE').read_text(encoding='utf-8'))
        self.assertFalse((self.root / '_internal/stale.dll').exists())
        self.assertEqual((self.root / '_internal/runtime.dll').read_bytes(), b'new-runtime')
        self.assertEqual((self.root / 'data/settings.json').read_text(), 'private settings')

    def test_failed_replacement_rolls_back(self):
        stage = self.root/'stage';stage.mkdir()
        (stage/'SSSM.exe').write_bytes(b'new')
        (stage/'SSSMUpdater.exe').write_bytes(b'new helper')
        job = self.root/'data/updates/job';job.mkdir(parents=True)
        def replace(source, destination):
            if Path(source).name == 'SSSMUpdater.exe':
                raise PermissionError('simulated sharing violation')
            os.replace(source, destination)
        with self.assertRaises(PermissionError):
            apply_files(self.root, stage, job, replace=replace)
        self.assertEqual((self.root/'SSSM.exe').read_bytes(), b'old')
        self.assertEqual((self.root/'data/settings.json').read_text(), 'private settings')

    def test_empty_and_daily_check(self):
        calls=[]
        service=UpdateService(self.root,'1.0.0',logging.getLogger('test'),lambda url:calls.append(url) or b'[]')
        self.assertEqual(service.check()['status'],'empty')
        self.assertEqual(service.check()['status'],'quiet')
        self.assertEqual(len(calls),1)
        self.assertEqual(service.check(True)['status'],'empty')
        self.assertEqual(len(calls),2)

    def test_download_failure_keeps_current_application(self):
        def fail(*args):
            raise OSError('offline')
        service=UpdateService(self.root,'1.0.0',logging.getLogger('test'),fail)
        filename='SSSM_Portable_v1.0.1.zip'
        service.release={'tag_name':'v1.0.1','assets':[{'name':n,'browser_download_url':REPOSITORY_URL+'/releases/download/v1.0.1/'+n} for n in [filename,filename+'.sha256']]}
        with self.assertRaises(OSError):service.prepare()
        self.assertEqual((self.root/'SSSM.exe').read_bytes(),b'old')
        self.assertEqual((self.root/'data/settings.json').read_text(),'private settings')

    def test_complete_download_verifies_and_stages_without_replacing(self):
        archive = self.archive()
        payload = archive.read_bytes()
        filename = 'SSSM_Portable_v1.0.1.zip'
        checksum = digest(archive)
        def download(url, destination=None, limit=None):
            destination.write_bytes((checksum+'  '+filename+'\n').encode() if url.endswith('.sha256') else payload)
        service=UpdateService(self.root,'1.0.0',logging.getLogger('test'),download)
        service.release={'tag_name':'v1.0.1','assets':[{'name':n,'browser_download_url':REPOSITORY_URL+'/releases/download/v1.0.1/'+n} for n in [filename,filename+'.sha256']]}
        job, stage, downloaded, expected, tag=service.prepare()
        self.assertEqual((stage/'SSSM.exe').read_bytes(), b'new')
        self.assertEqual((self.root/'SSSM.exe').read_bytes(), b'old')
        self.assertTrue(job.is_relative_to(self.root/'data/updates'))
        self.assertEqual(digest(downloaded), expected)

    def test_url_boundaries(self):
        validate_download_url(REPOSITORY_URL+'/releases/download/v1.0.1/a.zip')
        for url in ['http://github.com/a','https://evil.test/a',REPOSITORY_URL+'.evil.test/releases/download/a','https://user@github.com/a']:
            with self.assertRaises(ValueError):validate_download_url(url)

    def test_metadata_mismatch_leaves_installed_files(self):
        archive=self.archive()
        with self.assertRaises(ValueError):stage_archive(archive,digest(archive),self.root/'stage','1.1.0')
        self.assertEqual((self.root/'SSSM.exe').read_bytes(),b'old')
