<div align="center">

<img src="assets/logo.svg" alt="SSSM logo" width="96" height="96">

# SSSM — Steam Screenshot Manager

**A lightweight, portable Windows app to revisit your Steam screenshots by game, date, and Memories.**

[日本語 README](README.md) · [Releases](https://github.com/luxsun-dev/SSSM/releases) · [Build from Source](BUILDING.md) · [License (MIT)](LICENSE)

![License: MIT](https://img.shields.io/badge/License-MIT-4da8e8.svg)
![Platform: Windows 10/11 x64](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-1e293b.svg)
![Portable](https://img.shields.io/badge/Distribution-Portable%20ZIP-22c55e.svg)
![Languages: 9](https://img.shields.io/badge/Languages-9-7c6cff.svg)

</div>

---

## For Fellow Screenshot Enthusiasts

> Kept hitting F12 and now you have thousands—or tens of thousands—of screenshots?  
> **Struggling to revisit favorite moments or track down screenshots from rare delisted games and long-gone demos?**
>
> **SSSM** is a fast, clean, portable Windows desktop browser built for Steam players who love taking and revisiting screenshots.  
> It also includes a built-in **in-app auto-updater** (`Settings → About → Check for updates`), so you can stay up to date in one click.

> [!IMPORTANT]
> **Windows SmartScreen Notice on First Launch**
>
> Because SSSM is an **independent, free, open-source app without a paid digital code-signing certificate**, Windows SmartScreen (**"Windows protected your PC"**) may appear on first launch—a common warning for unsigned indie software on Windows.
>
> - The **full source code** and release **`.sha256` checksums** are published in this repository so you can inspect everything or build from source yourself via [BUILDING.md](BUILDING.md).
> - If you choose to use the prebuilt Portable ZIP, please verify the download and unblock it **at your own discretion** (do not disable Windows security globally):
>   1. On the SmartScreen dialog: click **More info** → **Run anyway**.
>   2. Or before extracting: right-click the downloaded `.zip` → **Properties** → check **Unblock** → **OK**, then extract.

> [!NOTE]
> **Open Source for Transparency & Safety**  
> Both the **full source code** and **portable executable (EXE)** are published under the [MIT License](LICENSE). There are no ads, no tracking, no account required, and your screenshots never leave your PC.

---

## Screenshots

### Library
![SSSM Library View](docs/images/library.png)

### Date-grouped Gallery
![SSSM Detail Gallery](docs/images/detail.png)

### Lightbox Viewer
![SSSM Lightbox Viewer](docs/images/viewer.png)

### Memories
![SSSM Memories Slideshow](docs/images/memories.png)

### Settings (Streamer Mode ON)
![SSSM Settings View](docs/images/settings.png)

---

## Key Features

- **Automatic Steam detection & multi-account support** — Detects Steam and local accounts automatically, plus optional manual folders.
- **Fast batch metadata & artwork refresh** — Uses Steam's `IStoreBrowseService/GetItems/v1` (no API key required) plus bounded parallel CDN downloads to check hundreds of games in seconds, with adaptive rate-limit and timeout recovery.
- **Automatic artwork change detection** — Detects updated official game headers via URL, `last_modified`, and `ETag` validation. Games without official artwork display a clean, universal textless "no artwork" placeholder.
- **Delisted game filter & badge** — Search (`Ctrl+K`), favorites (★), favorites-first sorting, and source filters (**All / Favorites / Steam / Manual / Delisted**) so you can view only rare delisted games, removed demos, and past playtests (marked with a subtle `Delisted` badge).
- **Realtime capture sync & automatic empty-game cleanup** — Detects new F12 Steam screenshots and pushes them to the UI without restarting; games with all screenshots deleted (0 remaining) are automatically removed from the library.
- **Clean date-grouped gallery** — Collapsible date groups, thumbnail density toggle (Small / Medium / Large), filename/date filter, and on-demand lightweight thumbnail caching.
- **Enhanced lightbox viewer** — Zoom (wheel / `+`·`−` / double-click), Fit / 100% toggle, pan, neighbor preloading, metadata details panel (`I`), copy to clipboard (`Ctrl+C`), Reveal in Explorer, and safe Windows Recycle Bin deletion.
- **Multi-selection** — Select all, Clear selection, and `Shift+click` range selection.
- **Memories** — Multi-game, cross-year slideshow with 3 speed presets (hidden games are always excluded).
- **Privacy controls** — **Streamer Mode** masks local paths, account names, and filenames in the UI; **Hidden Games** lets you tuck titles away.
- **In-app auto-updater** — Check for new GitHub Releases and update in one click while preserving your `data/` folder.
- **Fully portable** — Settings, caches, logs, and WebView2 profile stay inside `data/` beside `SSSM.exe`.
- **9 languages** — 日本語 / English / 简体中文 / 繁體中文 / Русский / Español / Português (Brasil) / Deutsch / 한국어.

---

## Requirements

- Windows 10 / 11 (x64)
- Microsoft Edge WebView2 Runtime (x64)
- Microsoft .NET Framework 4.8 or later (x64; 4.8.1 works)
- No Python installation or installer required for the Portable package.

---

## Installation

1. Download `SSSM_Portable_v<VERSION>.zip` from [GitHub Releases](https://github.com/luxsun-dev/SSSM/releases).
2. Extract the entire archive to a writable folder.
3. Run `SSSM_Portable/SSSM.exe`.

Keep `SSSM.exe`, `SSSMUpdater.exe`, `SSSM.exe.config`, `LICENSE`, and `_internal/` together. Steam recordings and videos are not supported.

### Windows SmartScreen Notice

Because SSSM is an **independent, free, open-source app without a paid digital code-signing certificate**, Windows SmartScreen ("Windows protected your PC") may appear on first launch.

- Full source code is publicly available in this repository, and every release includes a `.sha256` checksum file.
- You can inspect the code or build from source yourself via [BUILDING.md](BUILDING.md).
- If you choose to run the prebuilt Portable package, please review the source/checksum and proceed **at your own discretion** (do not disable Windows security globally):
  - **On the SmartScreen dialog**: click **More info** → **Run anyway**.
  - **Before extracting**: right-click the downloaded `.zip` → **Properties** → check **Unblock** → **OK**, then extract.

---

## In-App Updates & Manual Update

### Automatic In-App Update (Recommended)
Open **Settings → About → Check for updates** to check GitHub Releases (automatic checks also run quietly about once every 24 hours). Clicking **Update** downloads the ZIP, verifies SHA-256, replaces application files while preserving `data/`, and restarts SSSM automatically (with rollback on failure).

### Manual Update Precautions
Avoid extracting a new ZIP directly over an existing SSSM folder (it can create nested folders or leave stale files inside `_internal/`).

1. **Recommended**: Extract the new ZIP into a brand-new folder, then copy only your existing `data/` folder beside the new `SSSM.exe`.
2. **In place**: Back up `data/`, remove every file and folder except `data/`, and place the newly extracted files there.

---

## Privacy & Network

- No ads, no tracking, no SSSM account, and no Steam API key required.
- Steam login credentials are never requested.
- Screenshots stay on your PC and are never uploaded to an SSSM server.
- **HTTPS requests made**:
  - Steam (`api.steampowered.com` / `store.steampowered.com` / `*.steamstatic.com`) for localized titles and official artwork.
  - GitHub (`api.github.com` / `github.com`) for update checks and downloads.
- Offline browsing of local screenshots works even when network services are unreachable.
- Diagnostic logs (`data/logs/sssm.log`) may contain local paths; review them before sharing.

---

## Building from Source

See [BUILDING.md](BUILDING.md) for reproducible build instructions.

---

## Contributing

Bug reports, ideas, and pull requests are welcome via [Issues / Pull Requests](https://github.com/luxsun-dev/SSSM/issues). Please read [CONTRIBUTING.md](CONTRIBUTING.md) before contributing.

---

## License

SSSM is licensed under the [MIT License](LICENSE) (`Copyright (c) 2026 luxsun-dev`).  
Third-party license notices are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
