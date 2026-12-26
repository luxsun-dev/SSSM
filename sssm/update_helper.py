"""Run from data/updates/runtime so the installed helper can also be replaced."""
import ctypes
from ctypes import wintypes
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from .updater import stage_archive


def wait_for_exit(pid, timeout_ms=120000):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:
            return
        raise OSError('Cannot verify application exit')
    try:
        if kernel.WaitForSingleObject(handle, timeout_ms) != 0:
            raise TimeoutError('Application still running')
    finally:
        kernel.CloseHandle(handle)


def apply_files(root, stage, job, replace=os.replace):
    """Replace top-level app entries, rolling back in reverse on any failure."""
    root, stage, job = map(Path, (root, stage, job))
    backup = job / 'backup'
    backup.mkdir(exist_ok=False)
    journal, moved = job / 'journal.json', []
    try:
        for source in sorted(stage.iterdir()):
            if source.name.lower() == 'data':
                raise ValueError('Cannot replace portable data')
            target = root / source.name
            if target.is_symlink() or (target.exists() and not target.resolve().is_relative_to(root.resolve())):
                raise ValueError('Application path is a link')
            old = backup / source.name
            record = {'name': source.name, 'backup': False, 'installed': False}
            moved.append(record)
            if target.exists():
                replace(target, old)
                record['backup'] = True
            journal.write_text(json.dumps(moved), encoding='utf-8')
            replace(source, target)
            record['installed'] = True
            journal.write_text(json.dumps(moved), encoding='utf-8')
    except Exception:
        failures = []
        for record in reversed(moved):
            target = root / record['name']
            try:
                if record['installed']:
                    if target.is_dir():
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                if record['backup']:
                    os.replace(backup / record['name'], target)
            except OSError:
                failures.append(record['name'])
        if failures:
            raise RuntimeError('Rollback incomplete; backup retained')
        raise


def main():
    job_file = Path(sys.argv[1]).resolve()
    record = json.loads(job_file.read_text(encoding='utf-8'))
    root = Path(record['root']).resolve()
    updates = root / 'data' / 'updates'
    job = job_file.parent
    if not job.is_relative_to(updates.resolve()) or job_file.name != 'apply.json':
        raise ValueError('Invalid portable job')
    # This helper only accepts files inside the one already downloaded job.
    archive = job / record['archive']
    if archive.parent.resolve() != job or archive.suffix != '.zip':
        raise ValueError('Invalid archive')
    result = {'status': 'error'}
    try:
        wait_for_exit(int(record['pid']))
        stage = job / 'verified'
        stage_archive(archive, record['sha256'], stage, record['version'])
        apply_files(root, stage, job)
        result = {'status': 'updated', 'version': record['version']}
    except Exception as exc:
        result['error'] = type(exc).__name__
    (updates / 'result.json').write_text(json.dumps(result), encoding='utf-8')
    if result.get('error') not in ('TimeoutError', 'RuntimeError'):
        try:
            process = subprocess.Popen([str(root / 'SSSM.exe')], cwd=root)
            result['restart_pid'] = process.pid
        except OSError:
            result.update(status='error', error='RestartError')
            (updates / 'result.json').write_text(json.dumps(result), encoding='utf-8')
    with (updates / 'updater.log').open('a', encoding='utf-8') as log:
        log.write(json.dumps(result) + '\n')
    return 0 if result['status'] == 'updated' else 1
