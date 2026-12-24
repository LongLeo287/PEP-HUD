# Changelog

All notable changes to **PEP HUD** are documented in this file.
Versioning follows [Semantic Versioning 2.0.0](https://semver.org/).

## [1.0.2] - 2026-12-24

### Fixed
- **Auto-Updater Streaming, Progress UI & PowerShell 5.1 Launch Fix**: Fixed the Windows PowerShell 5.1 `DETACHED_PROCESS` launch bug that prevented in-place updates from executing; replaced full-buffer downloads with 64 KB chunked disk streaming, incremental SHA-256 verification, background ZIP extraction, a native `CozyProgressBar` with live `%`, `MB/MB`, `MB/s`, ETA, phase labels, Cancel button, a Stage-then-Prompt install confirmation dialog, and detailed `data/logs/updater.log` diagnostics.
- **Anti-Zombie Process & Single-Instance Hardening**: Enforced global session-wide Win32 Named Mutex locks for both Manager and Overlay (blocking duplicates across folders), attached Manager-spawned Overlay child processes to a Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) to eliminate orphaned background processes, and hardened `apply-pep-hud-update.ps1` to wait cleanly, force-stop any stuck process locking `app_root`, and guarantee a single clean relaunch while preserving `./data/`.
- **Uniform Activity Overlay Text Baselines**: Replaced glyph ink-bbox vertical stepping with fixed font-metric baseline positioning (`compute_activity_text_baselines`) across 1-, 2-, and 3-line cards so species names with descenders (`g/y/p`) or stacked Vietnamese diacritics share identical baselines and line spacing at every `game_scale`.
- **Crisp Status Bar Numeral Kerning**: Replaced wide per-digit monospace boxes on counter/metric numerals with natural proportional kerning inside `_stable_text_width`-locked chips (eliminating `1 8`, `3 49`, `4 21` gaps) while centering proportional digit pairs inside fixed clock slots for `HH:MM:SS` zero-jitter ticking.
- **Windows IANA DST Timezone Support (`tzdata`)**: Declared and bundled `tzdata` in `pyproject.toml`, `setup_ocr.ps1`, and PyInstaller Portable builds so America/Europe server daily reset conversions follow IANA daylight-saving rules accurately year-round.

### Added
- **Settings → Error Log Viewer (`Nhật ký lỗi`)**: Added a dedicated privacy-safe Error Log panel inside Settings (localized across all 15 languages) aggregating Manager (`manager-error.log` rotating + unhandled exception hooks), Overlay (`fishing-overlay.log`), and Auto-Updater (`updater.log`) warnings/errors with automatic redaction of 9-digit UIDs (`UID:[REDACTED]`) and Windows profile usernames (`C:\Users\<USER>\`), plus Refresh, Copy, Open Log Folder, and Clear actions.

## [1.0.1] - 2026-12-24

### Fixed
- **Unified Viewport/Scene HUD Scaling (`game_scale`)**: Replaced OS-DPI-only overlay scaling with viewport/scene-relative scaling (`compute_game_scale(w, h) = clamp(min(w/1728, h/1080), 0.60, 3.00)`) across both Status Bar and Activity Overlay so HUD proportions stay crisp and balanced across `1280×720` windowed, `1600×900`, `1920×1080`, `2560×1440` (2K), `2560×1600` (16:10), `3440×1440` (21:9), `3840×2160` (4K at `2.0×`), and letterboxed/pillarboxed viewports, with live runtime resize tracking.
- **Petit Planet Unity `Expand(1920×1080)` ROI Anchoring**: Anchored all gameplay gate, reward-ribbon, stamina, UID, and 3-tier dock ROIs to their actual viewport edges/corners/centers using Petit Planet's verified Unity `CanvasScaler` `Expand(1920×1080)` scale (exact `0.50×` at `1280×720` relative to `2560×1600`), unlocked the reward-ribbon and fast stamina pipeline on 16:9 / 2K / 4K / ultrawide viewports, and aligned 720p HSV stamina and UID watermark thresholds.
- **Top-Left Third-Party FPS Overlay Resilience**: Preserved fail-closed gameplay admission and single-line local reward-ribbon ownership when an external top-left FPS overlay covers the `Esc` keycap while all three bottom-left shortcuts (`Q`/`C`/`Enter`) and the bottom-right UID watermark remain visible.
- **16:10 Status Bar Row 3 Icon Preservation**: Prevented horizontal tightening from stripping Row 3 category icons or collapsing vertical breathing room on `2560×1600`.

### Added
- **Code Signing Preparation (`v1.1.0` Readiness)**: Added `CODE_SIGNING_POLICY.md`, `docs/SIGNPATH_SETUP.md`, `packaging/signpath-artifact-config.xml`, and opt-in SignPath.io gated release CI hooks (`SIGNPATH_ENABLED=true`).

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
