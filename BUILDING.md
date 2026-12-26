# SSSM のビルド手順

## 必要環境

- Windows 10 / 11（x64）
- Python 3.12（x64）— ビルドスクリプトは `.build/python312/python.exe` を使用する再現性の高い構成です。

## 初回環境準備

1. 公式 Python 3.12（Windows x64 embeddable package）を `.build/python312/` へ展開し、`pip` を導入します。
2. 依存パッケージをインストールします：

```powershell
.\build.ps1 -Setup
```

依存バージョンは `requirements.txt` に固定されています。

## リリースビルド（Portable ZIP 生成）

`version_info.txt` は `.gitignore` 対象であり、`scripts/build_release.py` の実行時に自動生成されます。必ず `build.ps1` または `scripts/build_release.py` 経由でビルドしてください。

```powershell
.\build.ps1
```

単体テストの実行後、PyInstaller（onedir 方式）で `SSSM.exe`・`SSSMUpdater.exe` を生成し、以下を出力します：

- `release/SSSM_Portable_v<VERSION>.zip`
- `release/SSSM_Portable_v<VERSION>.zip.sha256`
- `release/build-<VERSION>.json`
- 展開済みディレクトリ: `.build/dist-<VERSION>/SSSM_Portable`

同じバージョンの ZIP がすでに存在する場合は上書きを拒否します。新しい配布版を作る際は `sssm/__init__.py` の `__version__` を更新してください。

## テストビルド（ZIP なし・高速確認）

```powershell
.\build.ps1 -TestBuild
```

`.build/test-dist/SSSM_Portable` のみを生成します。

## テストの実行

```powershell
# Python 単体テスト
.\.build\python312\python.exe -m unittest discover -s tests -v

# UI 進捗制御テスト（Node.js）
node tests\progress_ui.cjs
```

## リポジトリに含めないファイル

`.build/`、`data/`、`release/`、`dist/`、`build/`、ログ、個人設定、`version_info.txt` は `.gitignore` で除外されています。
