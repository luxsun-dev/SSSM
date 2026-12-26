<div align="center">

<img src="assets/logo.svg" alt="SSSM logo" width="96" height="96">

# SSSM — 撮ったゲーム画面を、もっと手軽に見返す

**Steam スクリーンショットをゲーム別・日付別・思い出として楽しめる、軽量・ポータブルな Windows デスクトップアプリ**

[English README](README_en.md) · [リリース・ダウンロード](https://github.com/luxsun-dev/SSSM/releases) · [ビルド手順](BUILDING.md) · [ライセンス (MIT)](LICENSE)

![License: MIT](https://img.shields.io/badge/License-MIT-4da8e8.svg)
![Platform: Windows 10/11 x64](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-1e293b.svg)
![Portable](https://img.shields.io/badge/Distribution-Portable%20ZIP-22c55e.svg)
![Languages: 9](https://img.shields.io/badge/Languages-9-7c6cff.svg)

</div>

---

> **安心してお使いいただくために**
>
> SSSM は **ソースコードと Portable 実行ファイル（EXE）の両方** を [MIT License](LICENSE) のオープンソースとして公開しています。広告・トラッキング・独自サーバーへのアップロードは一切ありません。スクリーンショットはお使いの PC の中だけに残ります。

---

## スクリーンショット

### ライブラリ（ゲーム一覧）
![SSSM ライブラリ画面](docs/images/library.png)

### 日付別ギャラリー
![SSSM 詳細ギャラリー画面](docs/images/detail.png)

### 拡大ビューア
![SSSM ライトボックスビューア](docs/images/viewer.png)

### 思い出（Memories）
![SSSM 思い出スライドショー画面](docs/images/memories.png)

### 設定（配信者モード ON）
![SSSM 設定画面](docs/images/settings.png)

---

## 特徴・主な機能

- **Steam 自動検出 & マルチアカウント対応** — インストール済みの Steam とローカルアカウントを自動で見つけ、いつでも切り替え可能。手動フォルダの追加にも対応。
- **高速・バッチ更新のゲーム情報取得** — Steam の `IStoreBrowseService/GetItems/v1` による一括取得（API キー不要）と並列画像ダウンロードで、数百本規模のライブラリでも素早くタイトル・最新アートワークを更新。レート制限やタイムアウトにも自動で間隔調整・回復します。
- **ゲーム画像の自動鮮度更新** — シーズン変更などでゲーム公式サムネイルが差し替わった場合も、URL・`last_modified`・`ETag` 比較で自動検知して再取得します。
- **快適な絞り込み・並び替え** — 検索（`Ctrl+K`）、お気に入り（★）、ソース別フィルタ（すべて／お気に入り／Steam／手動フォルダ）、お気に入り優先ソート。
- **リアルタイム反映** — F12 等で新しく撮影した Steam スクリーンショットを自動検知し、再起動なしで一覧へ Push 反映。
- **見やすい日付別ギャラリー** — 日付グループの折りたたみ、サムネイル表示密度 3 段階（小／中／大）、日付・ファイル名絞り込み、オンデマンド軽量サムネイル生成。
- **充実した拡大ビューア** — ズーム（ホイール／`+`・`−`／ダブルクリック）、フィット・100% 切替、ドラッグ移動、前後プリロード、詳細情報パネル（`I`）、クリップボードコピー（`Ctrl+C`）、エクスプローラーで選択、Windows ごみ箱への安全な削除。
- **一括選択操作** — 全選択／選択解除、`Shift+クリック` での範囲選択。
- **思い出（Memories）** — 複数ゲーム・過去の年から振り返る自動スライドショー（速度 3 段階調整）。非表示ゲームは常に除外されます。
- **プライバシー機能** — **配信者モード**（画面上のパス・アカウント名・ファイル名をマスク）および **非表示ゲーム管理**。
- **完全ポータブル設計** — 設定・キャッシュ・ログ・WebView2 プロファイルをすべて `data/` に保存。レジストリや AppData を汚しません。
- **9 言語対応** — 日本語 / English / 简体中文 / 繁體中文 / Русский / Español / Português (Brasil) / Deutsch / 한국어。

---

## 動作環境

- **OS**: Windows 10 / 11（64bit）
- **ランタイム**: Microsoft Edge WebView2 Runtime（x64）
- **フレームワーク**: Microsoft .NET Framework 4.8 以降（x64 対応。4.8.1 可）
- Portable 版に Python のインストールやインストーラーは不要です。

> ※未署名実行ファイルのため、初回起動時に Windows SmartScreen の警告が表示される場合があります。ダウンロード元と `.sha256` チェックサムをご確認のうえ実行してください。

---

## インストール・使い方

1. [GitHub Releases](https://github.com/luxsun-dev/SSSM/releases) から `SSSM_Portable_v<バージョン>.zip` をダウンロードします。
2. ZIP 全体を書き込み可能なフォルダへ展開します。
3. `SSSM_Portable/SSSM.exe` を起動します。

`SSSM.exe`、`SSSMUpdater.exe`、`SSSM.exe.config`、`LICENSE`、`_internal/` は同じフォルダ内に保ってください。Steam の録画・動画には対応していません。

### キーボードショートカット（拡大ビューア）

| キー | 動作 |
| --- | --- |
| `←` / `→` | 前後のスクリーンショットへ移動 |
| `Home` / `End` | 先頭 / 末尾へ移動 |
| `+` / `-` / マウスホイール | 拡大 / 縮小 |
| `0` / `F` | フィット表示にリセット |
| `I` | 詳細情報パネルの表示切替 |
| `Ctrl+C` | クリップボードへコピー |
| `Delete` | ごみ箱へ移動（確認ダイアログあり） |
| `Escape` | ビューアを閉じる |

---

## ポータブルデータと手動アップデート

すべてのユーザーデータは `SSSM.exe` と同じ階層の **`data/`** に保存されます。

- 別のフォルダや PC へ移動するときは、フォルダごと移動すれば設定・お気に入り・キャッシュをそのまま引き継げます。
- **手動アップデート時は古いフォルダへの直接上書き展開を避けてください**（二重フォルダ化や旧 `_internal/` の残骸混入を防ぐため）。
  1. **おすすめ**: 新しい ZIP を空のフォルダへ展開し、旧フォルダの **`data/` フォルダだけ** を新しい `SSSM.exe` と同じ階層へコピーして起動してください。
  2. **同じ場所を使う場合**: `data/` を保護したうえで、`data/` 以外の本体ファイル・フォルダをすべて削除してから新しい一式を配置してください。

---

## プライバシーと通信について

- 広告・トラッキング・独自アカウント・Steam API キーの入力は不要です。
- Steam のログイン情報を要求することはありません。
- スクリーンショット画像はローカル PC 内に留まり、外部サーバーへ送信されません。
- **発生する通信（HTTPS のみ）**:
  - Steam（`api.steampowered.com` / `store.steampowered.com` / `*.steamstatic.com`）: ゲームタイトル・公式アートワークの取得
  - GitHub（`api.github.com` / `github.com`）: アプリ更新の確認・ダウンロード
- オフライン環境でも、ローカルのスクリーンショット閲覧はそのまま利用できます。
- 診断ログ（`data/logs/sssm.log`）にはローカルパス等が含まれる場合があります。不具合報告などで共有する前に内容を確認し、個人情報を削除してください。

---

## ソースからのビルド

ご自身で検証・ビルドしたい場合は [BUILDING.md](BUILDING.md) をご覧ください。

---

## 貢献・不具合報告

不具合報告・改善提案・Pull Request は [Issues / Pull Requests](https://github.com/luxsun-dev/SSSM/issues) から受け付けています。詳細は [CONTRIBUTING.md](CONTRIBUTING.md) をご確認ください。

---

## ライセンス

SSSM は [MIT License](LICENSE)（`Copyright (c) 2026 luxsun-dev`）のもとで公開されています。  
同梱のサードパーティコンポーネントのライセンス表記は [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) を参照してください。
