# Contributing

Issues, feedback, and Pull Requests are welcome. When reporting a bug, include the SSSM version, Windows version, UI language, approximate game/screenshot counts, and steps to reproduce. Review logs for personal paths and account names before sharing. Never post credentials or private screenshots.

Send reports and contributions to [the official GitHub repository](https://github.com/luxsun-dev/SSSM). SSSM is open-source software licensed under the [MIT License](LICENSE).

## Development & Testing

- See [BUILDING.md](BUILDING.md) to set up the isolated build environment under `.build/`.
- Run Python tests: `.build\python312\python.exe -m unittest discover -s tests -v`
- Run UI tests (requires Node.js): `node tests\progress_ui.cjs`, `node tests\beta_finish_ui.cjs`, and `node tests\rc7_browser.cjs`
- Keep portable data strictly under `data/` beside the executable, and avoid introducing external runtime dependencies or developer-specific paths.

---

バグ報告・フィードバック・Pull Requestを歓迎します。不具合報告の際は、SSSMのバージョン、Windows環境、UI言語、ゲーム数・画像数の概数、再現手順を添えてください。ログ内の個人パスやアカウント名を確認し、認証情報や非公開画像は投稿しないでください。

SSSMは [MIT License](LICENSE) のオープンソースソフトウェアです。ビルド方法およびテスト実行手順は [BUILDING.md](BUILDING.md) を参照してください。
