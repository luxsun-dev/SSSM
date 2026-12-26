# Releasing SSSM

This repository contains the open-source codebase and documentation for SSSM (MIT License). Follow these steps when preparing and publishing a release.

1. Update `sssm/__init__.py` (`__version__`).
2. Run the test suites:
   - Python: `.\.build\python312\python.exe -m unittest discover -s tests -v`
   - Node UI: `node tests\progress_ui.cjs`
3. Build the portable package with `.\build.ps1` (or `.\.build\python312\python.exe -X utf8 scripts\build_release.py`) to generate `release/SSSM_Portable_v<VERSION>.zip`, its `.sha256`, and `release/build-<VERSION>.json`.
4. Audit the generated ZIP before publishing:
   - `.\.build\python312\python.exe -X utf8 scripts\audit_release.py release\SSSM_Portable_v<VERSION>.zip`
   - Extract the ZIP into a clean folder outside the repository and verify clean startup and existing `data/` compatibility.
5. Verify the computed SHA-256 matches `.zip.sha256`.
6. Tag the release commit (e.g., `v1.0.1`) and publish the GitHub Release with `SSSM_Portable_v<VERSION>.zip` and `SSSM_Portable_v<VERSION>.zip.sha256`.

Updater target is centralized in `sssm/release_config.py`. Publish the exact asset names expected by the updater (`SSSM_Portable_v<VERSION>.zip` and `SSSM_Portable_v<VERSION>.zip.sha256`), and include `LICENSE` (MIT License) and `THIRD_PARTY_NOTICES.md` inside the ZIP.
