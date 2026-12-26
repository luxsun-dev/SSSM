"""検証済み言語別アートワークキャッシュと安全な遅延移行処理。"""
import os
import shutil
import threading
from PIL import Image


class ArtworkCache:
    def __init__(self, paths):
        self.paths = paths
        self.root = paths.cache / 'artwork'
        self.verified = {}
        self.lock = threading.RLock()

    def valid(self, path):
        try:
            path.resolve().relative_to(self.paths.cache.resolve())
            stat = path.stat()
            signature = (stat.st_size, stat.st_mtime_ns)
            if not 0 < stat.st_size <= 3 * 1024 * 1024:
                return False
            if self.verified.get(str(path)) == signature:
                return True
            with Image.open(path) as image:
                if image.width * image.height > 16_000_000:
                    return False
                image.load()
            self.verified[str(path)] = signature
            return True
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            return False

    def path(self, appid, language):
        if not str(appid).isdigit() or language not in ('en', 'ja', 'zh-CN', 'zh-TW', 'ru', 'es', 'pt-BR', 'de', 'ko', 'default'):
            raise ValueError('Invalid artwork identity')
        target = self.root / language / (str(appid) + '.jpg')
        with self.lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.resolve().relative_to(self.paths.cache.resolve())
            if not self.valid(target):
                legacy = self.paths.metadata / f'{appid}_{language}.jpg'
                if language == 'default' and not legacy.exists():
                    legacy = self.paths.metadata / f'{appid}.jpg'
                if self.valid(legacy):
                    temporary = target.with_suffix('.migrate')
                    try:
                        shutil.copy2(legacy, temporary)
                        if temporary.read_bytes() != legacy.read_bytes() or not self.valid(temporary):
                            raise OSError('Migration verification failed')
                        os.replace(temporary, target)
                        # 新キャッシュへの置換検証が完了してから旧ファイルを削除する
                        legacy.unlink()
                        self.paths.logger.info('Artwork migrated app=%s language=%s', appid, language)
                    except OSError:
                        try:
                            temporary.unlink(missing_ok=True)
                        except OSError:
                            pass
                        self.paths.logger.warning('Artwork migration deferred app=%s language=%s; legacy retained', appid, language)
                        return legacy
            return target
