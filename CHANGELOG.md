# Changelog

All notable changes to **PEP HUD** are documented in this file.
Versioning follows [Semantic Versioning 2.0.0](https://semver.org/).

## [1.0.0] - 2026-12-24

### Added
- **Pure-Native Management Window & Win32 System Tray** (`PEP-HUD.exe`): 3 focused tabs (`Profiles`, `History`, `Settings`), single-instance Win32 mutex guard, Cozy Dark & Light modes, live overlay controls, optional `HKCU` Windows startup toggle, and zero WebView2/Electron overhead.
- **Two Official Portable Windows x64 Editions**:
  - **Latin Edition** (`PEP-HUD-v1.0.0-win64-latin-portable.zip`) for 9 Latin languages (`vi, en, es, id, fr, de, pt, tr, it`).
  - **CJK / Non-Latin Edition** (`PEP-HUD-v1.0.0-win64-cjk-portable.zip`) for 6 Non-Latin languages (`zh-CN, zh-TW, ja, ko, ru, th`) with per-script Apache-2.0 PP-OCRv5 ONNX models (`ch`, `korean`, `eslav`, `th`).
- **100% Portable `./data/` Storage**: Keeps all SQLite histories, profiles, settings, and rotating logs directly inside `./data/` beside `PEP-HUD.exe`, with folder relocation via `pep-hud-bootstrap.json` and safe fallback to `Documents\PEP HUD\data`.
- **15-Language i18n with Automatic English (`en`) Fallback**: Bundled `catalog.sqlite3` with 1,979 Gameta-synced entities × 15 locales, 15 complete `locales/*.json` UI packs, edition-filtered Settings language selector, and zero-fabrication English fallback for the 21 non-Gameta gather items.
- **3-Row Adaptive Read-Only Status Bar & Activity Overlay**: `<1ms` HSV stamina fast-path, fauna (`Fish` / `Shellfish` / `Insects`) + `Purple`/`Gold` tier counters, 9 toggleable Gather categories, 1,774 verified 64×64 offline icons, multi-account UID isolation, and server reset awareness (`Asia`, `America`, `Europe`, `TW/HK/MO`).
- **SemVer 2.0.0 GitHub Releases Auto-Updater**: Read-only HTTPS release check against `LongLeo287/PEP-HUD`, edition-matched asset selection, fail-closed `SHA256SUMS.txt` verification, zip-slip guard, and strict preservation of `./data/`.
- **Brand Identity & Open-Source AGPL-3.0 Compliance**: Original PEP HUD cozy emblem (`pep-hud-logo.png`, multi-resolution `pep-hud.ico`), Windows PE metadata (`1.0.0.0` / `LongLeo`), SIL OFL 1.1 `Be Vietnam Pro` bundled font with read-only local game font auto-detection, verbatim GNU `AGPL-3.0` `LICENSE`, `THIRD_PARTY_NOTICES.md`, and GitHub Actions release workflow.

### Removed
- Removed legacy unused `desktop_launcher` and `web_panel` (HTTP/WebView2/`pywebview`) modules and entry points in favor of the pure-native Management Window and System Tray.
