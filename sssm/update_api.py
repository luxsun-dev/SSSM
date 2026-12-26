"""Asynchronous update operations keep the WebView bridge and startup responsive."""
import json
import os
import shutil
import subprocess
import sys
import threading
from . import __version__
from .release_config import REPOSITORY_URL
from .updater import UpdateService


class UpdateMixin:
    def init_updates(self):
        self.update_lock = threading.Lock()
        self.update_state = {'status': 'idle'}
        self.update_service = None
        result_file = self.paths.root / 'data/updates/result.json'
        try:
            result = json.loads(result_file.read_text(encoding='utf-8'))
            if result.get('status') in ('error', 'updated'):
                self.update_state = {'status': result['status'], 'manual': True, 'recovered': True}
                result_file.replace(result_file.with_name('last-result.json'))
        except (OSError, ValueError, AttributeError):
            pass

    def update_status(self):
        return self._ok(**dict(self.update_state))

    def check_updates(self, manual=False):
        if manual is not True and self.update_state.get('recovered'):
            return self._ok(**self.update_state)
        if not self.update_lock.acquire(blocking=False):
            return self._ok(status='busy')
        self.update_state = {'status': 'checking', 'manual': manual is True}
        def run():
            try:
                if self.update_service is None:
                    self.update_service = UpdateService(self.paths.root, __version__, self.paths.logger)
                self.update_state = {**self.update_service.check(manual is True), 'manual': manual is True}
            except Exception as exc:
                self.paths.logger.warning('Update check failed: %s', type(exc).__name__)
                self.update_state = {'status': 'error', 'manual': manual is True}
            finally:
                self.update_lock.release()
        threading.Thread(target=run, daemon=True, name='SSSM-update-check').start()
        return self._ok(status='checking')

    def open_release_notes(self):
        return self.open_external_url(REPOSITORY_URL + '/releases')

    def install_update(self):
        if not getattr(sys, 'frozen', False):
            return self._ok(status='source_build')
        if not self.update_service or not self.update_service.release or not self.update_lock.acquire(blocking=False):
            return self._ok(status='busy')
        self.update_state = {'status': 'downloading', 'manual': True}
        def run():
            try:
                job, stage, archive, checksum, tag = self.update_service.prepare()
                runtime = job / 'runtime'
                runtime.mkdir()
                shutil.copy2(self.paths.root / 'SSSMUpdater.exe', runtime / 'SSSMUpdater.exe')
                shutil.copytree(self.paths.root / '_internal', runtime / '_internal')
                record = dict(root=str(self.paths.root), archive=archive.name, sha256=checksum, version=tag, pid=os.getpid())
                job_file = job / 'apply.json'
                job_file.write_text(json.dumps(record), encoding='utf-8')
                subprocess.Popen([str(runtime / 'SSSMUpdater.exe'), str(job_file)], cwd=runtime)
                self.quit_app()
            except Exception as exc:
                self.paths.logger.warning('Update preparation failed: %s', type(exc).__name__)
                self.update_state = {'status': 'error', 'manual': True}
            finally:
                self.update_lock.release()
        threading.Thread(target=run, daemon=True, name='SSSM-update-download').start()
        return self._ok(status='downloading')
