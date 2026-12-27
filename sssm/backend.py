from __future__ import annotations

import ctypes
import hashlib
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from PIL import Image

from . import __version__
from .language import choose_language

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
IGNORED_APPIDS = {"228980"}
SUPPORTED_LANGUAGES = ("en", "ja", "zh-CN", "zh-TW", "ru", "es", "pt-BR", "de", "ko")
SUPPORTED_DENSITIES = ("small", "medium", "large")


def executable_dir() -> Path:
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent


def resource_path(relative: str) -> Path:
    root = Path(getattr(sys, "_MEIPASS", executable_dir()))
    return (root / relative).resolve()


@dataclass
class PortablePaths:
    root: Path
    data: Path
    settings: Path
    cache: Path
    thumbnails: Path
    metadata: Path
    logs: Path
    webview: Path
    work: Path
    logger: logging.Logger


def ensure_portable_layout(root: Path | None = None) -> PortablePaths:
    root = (root or executable_dir()).resolve()
    data = root / "data"
    folders = {
        "cache": data / "cache", "thumbnails": data / "cache" / "thumbnails",
        "metadata": data / "cache" / "metadata", "logs": data / "logs",
        "webview": data / "webview", "work": data / "work",
    }
    for folder in (data, *folders.values()):
        folder.mkdir(parents=True, exist_ok=True)
    probe = data / ".write-test"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink()
    logger = logging.getLogger(f"sssm.{root}")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = RotatingFileHandler(folders["logs"] / "sssm.log", maxBytes=2*1024*1024, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    return PortablePaths(root, data, data / "settings.json", logger=logger, **folders)


def _atomic_json(path: Path, value: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return default


# M2拡張設定（表示密度・お気に入り優先）を含む後方互換デフォルト設定
DEFAULT_SETTINGS = {
    "language": None,
    "theme": "dark",
    "steam_path": None,
    "selected_account": None,
    "manual_folders": [],
    "shot_density": "medium",
    "favorite_first": False,
}


def detect_steam_paths() -> list[Path]:
    if os.name != "nt":
        return []
    import winreg
    candidates: list[str] = []
    keys = (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamExe"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
    )
    for hive, key_name, value_name in keys:
        for view in (0, winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, key_name, 0, winreg.KEY_READ | view) as key:
                    value = str(winreg.QueryValueEx(key, value_name)[0])
                    candidates.append(str(Path(value).parent) if value.lower().endswith("steam.exe") else value)
            except OSError:
                continue
    seen, found = set(), []
    for candidate in candidates:
        path = Path(candidate.replace("/", os.sep)).expanduser()
        try:
            path = path.resolve()
        except OSError:
            continue
        key = os.path.normcase(str(path))
        if key not in seen and (path / "userdata").is_dir():
            seen.add(key)
            found.append(path)
    return found


def _safe_child(root: Path, candidate: Path) -> Path | None:
    try:
        root_real, candidate_real = root.resolve(), candidate.resolve()
        return candidate_real if os.path.commonpath((root_real, candidate_real)) == str(root_real) else None
    except (OSError, ValueError):
        return None


def _persona_name(account: Path) -> str | None:
    try:
        text = (account / "config" / "localconfig.vdf").read_text(encoding="utf-8", errors="ignore")
        match = re.search(r'"PersonaName"\s+"([^"\r\n]{1,80})"', text, re.I)
        return match.group(1) if match else None
    except OSError:
        return None


def _human_size(value: int) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return "0 B"


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p), ("wFunc", ctypes.c_uint), ("pFrom", ctypes.c_wchar_p),
                ("pTo", ctypes.c_wchar_p), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", ctypes.c_int),
                ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_wchar_p)]


def recycle_files(files: Iterable[Path]) -> int:
    existing = [str(path) for path in files if path.is_file()]
    if not existing:
        return 0
    operation = _SHFILEOPSTRUCTW(wFunc=3, pFrom="\0".join(existing) + "\0\0", fFlags=0x0040 | 0x0010 | 0x0400)
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    if result or operation.fAnyOperationsAborted:
        raise OSError(f"Recycle operation failed ({result})")
    return len(existing)


class SSSMApi:
    """設定・パス検証・ファイル操作などの共通基盤を提供する基底APIクラス。"""

    def __init__(self, paths: PortablePaths):
        self.paths, self.window = paths, None
        self._closing = False
        self.lock = threading.RLock()
        saved = _load_json(paths.settings, {})
        self.settings = {**DEFAULT_SETTINGS, **(saved if isinstance(saved, dict) else {})}
        if self.settings["language"] not in SUPPORTED_LANGUAGES:
            self.settings["language"] = choose_language(paths.settings)
        self._normalize_settings()
        self.metadata_file = paths.metadata / "games.json"
        self.metadata = _load_json(self.metadata_file, {})
        if not isinstance(self.metadata, dict):
            self.metadata = {}
        self.metadata = {key: value for key, value in self.metadata.items() if isinstance(value, dict)}
        legacy = paths.root / "games_cache.json"
        if not self.metadata and legacy.is_file():
            migrated = _load_json(legacy, {})
            if isinstance(migrated, dict):
                self.metadata = migrated
                _atomic_json(self.metadata_file, self.metadata)
                paths.logger.info("Migrated legacy games_cache.json into portable data cache")
        self.games: dict[str, dict[str, Any]] = {}
        self.allowed_roots: set[Path] = set()

    def _normalize_settings(self) -> None:
        """新規追加設定や不正値を安全なデフォルト値へ正規化する。"""
        if self.settings.get("shot_density") not in SUPPORTED_DENSITIES:
            self.settings["shot_density"] = "medium"
        self.settings["favorite_first"] = bool(self.settings.get("favorite_first", False))
        if not isinstance(self.settings.get("manual_folders"), list):
            self.settings["manual_folders"] = []

    def bind_window(self, window: Any) -> None:
        """WebViewウィンドウ参照を紐付ける。"""
        self.window = window
        self._closing = False

    def _emit_ui_event(self, payload: dict[str, Any]) -> None:
        """バックグラウンド状態変化をUI側へPush通知する（ウィンドウ未設定・破棄中は安全に無視）。"""
        window = self.window
        if window is None or self._closing:
            return
        script = f"window.sssmOnEvent && window.sssmOnEvent({json.dumps(payload, ensure_ascii=False)})"
        try:
            evaluate = getattr(window, "evaluate_js", None)
            if callable(evaluate):
                evaluate(script)
        except Exception as exc:
            self.paths.logger.debug("UIイベントPushをスキップ: %s", type(exc).__name__)

    @staticmethod
    def _ok(**values: Any) -> dict[str, Any]:
        return {"ok": True, **values}

    def _error(self, code: str, message: str) -> dict[str, Any]:
        self.paths.logger.warning("%s: %s", code, message)
        return {"ok": False, "error": code, "message": message}

    def _save_settings(self) -> None:
        self._normalize_settings()
        _atomic_json(self.paths.settings, self.settings)

    def _steam_path(self) -> Path | None:
        configured = self.settings.get("steam_path")
        if configured and (Path(configured) / "userdata").is_dir():
            return Path(configured).resolve()
        detected = detect_steam_paths()
        if detected:
            self.settings["steam_path"] = str(detected[0])
            self._save_settings()
            return detected[0]
        return None

    def get_locale(self, language: str) -> dict[str, Any]:
        if language not in SUPPORTED_LANGUAGES:
            language = "en"
        primary = _load_json(resource_path(f"locales/{language}.json"), {})
        fallback = _load_json(resource_path("locales/en.json"), {})
        return self._ok(language=language, strings={**fallback, **primary})

    def _thumbnail_path(self, root: Path, filename: str, modified: float) -> Path:
        key = hashlib.sha256(f"{root}|{filename}|{modified}".encode("utf-8")).hexdigest()
        return self.paths.thumbnails / f"{key}.jpg"

    def toggle_favorite(self, appid: str) -> dict[str, Any]:
        appid = str(appid)
        if appid not in self.games:
            return self._error("game_not_found", "Game not found.")
        meta = self.metadata.setdefault(appid, {})
        meta["favorite"] = not bool(meta.get("favorite"))
        _atomic_json(self.metadata_file, self.metadata)
        self.games[appid]["favorite"] = meta["favorite"]
        return self._ok(favorite=meta["favorite"])

    def set_language(self, language: str) -> dict[str, Any]:
        if language not in SUPPORTED_LANGUAGES:
            return self._error("invalid_language", "Unsupported language.")
        self.settings["language"] = language
        self._save_settings()
        return self._ok(language=language)

    def set_theme(self, theme: str) -> dict[str, Any]:
        if theme not in {"system", "dark", "light"}:
            return self._error("invalid_theme", "Unsupported theme.")
        self.settings["theme"] = theme
        self._save_settings()
        return self._ok(theme=theme)

    def set_shot_density(self, density: str) -> dict[str, Any]:
        """スクリーンショット一覧のサムネイル表示密度を保存する。"""
        if density not in SUPPORTED_DENSITIES:
            return self._error("invalid_density", "Unsupported thumbnail density.")
        with self.lock:
            self.settings["shot_density"] = density
            self._save_settings()
        return self._ok(shot_density=density)

    def set_favorite_first(self, enabled: bool) -> dict[str, Any]:
        """ライブラリ一覧のお気に入り優先表示設定を保存する。"""
        with self.lock:
            self.settings["favorite_first"] = enabled is True
            self._save_settings()
        return self._ok(favorite_first=self.settings["favorite_first"])

    def set_account(self, account: str) -> dict[str, Any]:
        if str(account) not in {x["id"] for x in self._accounts(self._steam_path())}:
            return self._error("account_not_found", "Steam account not found.")
        self.settings["selected_account"] = str(account)
        self._save_settings()
        return self._ok()

    def choose_steam_folder(self) -> dict[str, Any]:
        if not self.window:
            return self._error("window_unavailable", "Window is unavailable.")
        import webview
        chosen = self.window.create_file_dialog(webview.FileDialog.FOLDER)
        if not chosen:
            return self._ok(cancelled=True)
        path = Path(chosen[0]).resolve()
        if not (path / "userdata").is_dir():
            return self._error("invalid_steam_folder", "The selected folder does not contain Steam userdata.")
        self.settings.update({"steam_path": str(path), "selected_account": None})
        self._save_settings()
        return self._ok(path=str(path))

    def redetect_steam(self) -> dict[str, Any]:
        detected = detect_steam_paths()
        self.settings.update({"steam_path": str(detected[0]) if detected else None, "selected_account": None})
        self._save_settings()
        return self._ok(path=str(detected[0]) if detected else "")

    def add_screenshot_folder(self) -> dict[str, Any]:
        if not self.window:
            return self._error("window_unavailable", "Window is unavailable.")
        import webview
        chosen = self.window.create_file_dialog(webview.FileDialog.FOLDER)
        if not chosen:
            return self._ok(cancelled=True)
        path, folders = str(Path(chosen[0]).resolve()), list(self.settings.get("manual_folders", []))
        if path not in folders:
            folders.append(path)
            self.settings["manual_folders"] = folders
            self._save_settings()
        return self._ok(path=path, folders=folders)

    def remove_screenshot_folder(self, folder: str) -> dict[str, Any]:
        folders = list(self.settings.get("manual_folders", []))
        if folder not in folders:
            return self._error("folder_not_found", "Folder not found.")
        folders.remove(folder)
        self.settings["manual_folders"] = folders
        self._save_settings()
        return self._ok(folders=folders)

    def _validated_files(self, appid: str, filenames: list[str]) -> tuple[Path, list[Path]] | None:
        game = self.games.get(str(appid))
        if not game or not isinstance(filenames, list) or len(filenames) > 1000:
            return None
        root = Path(game["path"]).resolve()
        if root not in self.allowed_roots:
            return None
        files = []
        for raw in filenames:
            if not isinstance(raw, str) or Path(raw).name != raw:
                return None
            path = _safe_child(root, root / raw)
            if path is None or path.suffix.lower() not in IMAGE_EXTENSIONS:
                return None
            files.append(path)
        return root, files

    def delete_images(self, appid: str, filenames: list[str]) -> dict[str, Any]:
        validated = self._validated_files(appid, filenames)
        if not validated:
            return self._error("invalid_file", "One or more screenshot paths are invalid.")
        try:
            root, screenshots = validated
            screenshots = list(dict.fromkeys(screenshots))
            targets = list(screenshots)
            if self.games[str(appid)].get("source") == "steam":
                for screenshot in screenshots:
                    thumbnail = _safe_child(root, root / "thumbnails" / screenshot.name)
                    if thumbnail is None:
                        return self._error("invalid_file", "A Steam thumbnail path is invalid.")
                    if thumbnail.is_file():
                        targets.append(thumbnail)
            # UI上の削除件数にはSteam連動サムネイルを含めず本体枚数のみを数える
            deleted = sum(path.is_file() for path in screenshots)
            # バックグラウンドサムネイル生成のファイルオープン競合を防ぐためキュー除外とロック同期を行う
            drop_fn = getattr(self, "_drop_queued_thumbnails", None)
            if callable(drop_fn):
                drop_fn(str(appid), [p.name for p in screenshots])
            thumb_lock = getattr(self, "thumb_lock", None)
            if thumb_lock is not None:
                with thumb_lock:
                    recycle_files(list(dict.fromkeys(targets)))
            else:
                recycle_files(list(dict.fromkeys(targets)))
            # 削除直後に件数を再集計し、0枚になったゲームは即座にライブラリから除外して永続化する
            index_fn = getattr(self, "_index_folder", None)
            remaining = None
            removed = False
            if callable(index_fn):
                entries = index_fn(str(appid), root, prune_empty=True)
                remaining = len(entries)
                removed = str(appid) not in self.games
                save_fn = getattr(self, "save_library", None)
                if callable(save_fn):
                    save_fn()
                self._emit_ui_event({
                    "type": "library_changed",
                    "appids": [str(appid)],
                    "revision": getattr(self, "revision", 0),
                    "live_status": getattr(self, "live_status", "live_ready"),
                })
            return self._ok(deleted=deleted, remaining=remaining, removed=removed)
        except OSError:
            self.paths.logger.exception("Recycle Bin operation failed")
            return self._error("delete_failed", "Screenshots could not be moved to the Recycle Bin.")

    def open_folder(self, appid: str) -> dict[str, Any]:
        game = self.games.get(str(appid))
        if not game:
            return self._error("game_not_found", "Game not found.")
        root = Path(game["path"]).resolve()
        if root not in self.allowed_roots:
            return self._error("path_not_allowed", "Folder is outside the allowed locations.")
        os.startfile(root)
        return self._ok()

    def open_image(self, appid: str, filename: str) -> dict[str, Any]:
        validated = self._validated_files(appid, [filename])
        if not validated or not validated[1][0].is_file():
            return self._error("file_not_found", "Screenshot not found.")
        os.startfile(validated[1][0])
        return self._ok()

    def reveal_image(self, appid: str, filename: str) -> dict[str, Any]:
        """許可ルート内のスクリーンショットをエクスプローラーで選択表示する。"""
        validated = self._validated_files(appid, [filename])
        if not validated or not validated[1][0].is_file():
            return self._error("file_not_found", "Screenshot not found.")
        target = validated[1][0]
        try:
            subprocess.Popen(["explorer.exe", f"/select,{target}"])
            return self._ok()
        except OSError:
            self.paths.logger.exception("Explorer reveal failed")
            return self._error("open_failed", "The screenshot could not be revealed in Explorer.")

    def copy_image(self, appid: str, filename: str) -> dict[str, Any]:
        validated = self._validated_files(appid, [filename])
        if not validated or not validated[1][0].is_file():
            return self._error("file_not_found", "Screenshot not found.")
        try:
            image = Image.open(validated[1][0]).convert("RGB")
            output = io.BytesIO()
            image.save(output, "BMP")
            dib = output.getvalue()[14:]
            kernel32, user32 = ctypes.windll.kernel32, ctypes.windll.user32
            kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
            kernel32.GlobalAlloc.restype = ctypes.c_void_p
            kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
            user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
            user32.SetClipboardData.restype = ctypes.c_void_p
            handle = kernel32.GlobalAlloc(0x0002, len(dib))
            locked = kernel32.GlobalLock(handle)
            if not handle or not locked:
                raise OSError("clipboard allocation failed")
            ctypes.memmove(locked, dib, len(dib))
            kernel32.GlobalUnlock(handle)
            if not user32.OpenClipboard(None):
                raise OSError("clipboard unavailable")
            try:
                user32.EmptyClipboard()
                if not user32.SetClipboardData(8, handle):
                    raise OSError("clipboard write failed")
                handle = None
            finally:
                user32.CloseClipboard()
                if handle:
                    kernel32.GlobalFree(handle)
            return self._ok()
        except Exception:
            self.paths.logger.exception("Copy failed")
            return self._error("copy_failed", "The screenshot could not be copied.")

    def open_data_folder(self) -> dict[str, Any]:
        os.startfile(self.paths.data)
        return self._ok()

    def open_logs_folder(self) -> dict[str, Any]:
        os.startfile(self.paths.logs)
        return self._ok()

    def open_external_url(self, url: str) -> dict[str, Any]:
        if not isinstance(url, str) or not any(url.startswith(p) for p in ("https://github.com/",)):
            return self._error("url_not_allowed", "External URL is not allowed.")
        os.startfile(url)
        return self._ok()
