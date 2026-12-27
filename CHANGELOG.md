# Changelog

All notable changes to **PEP HUD** are documented in this file.
Versioning follows [Semantic Versioning 2.0.0](https://semver.org/).

## [1.0.3] - 2026-12-27

### Added
- **Standalone Orders (`Đơn hàng`) — Manager Tab & Dedicated Orders Overlay**:
  - Added a 1-glance 3-tab **Orders** manager (`Đang làm | Hàng đợi | Lịch sử`) inside `ManagerWindow` featuring 2-click inline Quick-Create, an Active Hero card, multi-paused order switching, independent targets for **Fish**, **Shore Creatures**, and **Bugs**, strict no-carryover between customers, mid-order target edits preserving existing progress, multi-day pause/resume across the `06:00` server daily reset, and automatic Streamer Mode masking of customer UIDs and names.
  - Added a dedicated minimal **Orders Overlay** anchored on the right side (inset cleanly below the top-right game menu and above the Activity Overlay) with Full & Compact modes, 5-stage milestone progress bars, zero button clutter at rest, UIPI-safe `Alt+Hover` / `Alt+Click` / `Alt+Drag` controls (via `GetCursorInfo` + `GetClipCursor` for elevated games) featuring a 3-second inline confirmation for destructive actions (Reset / Cancel), Master Auto-Hide wake on new progress or Alt-Tab return, and automatic hiding during NPC dialogs, cutscenes, and menus.
- **First-Run Onboarding Wizard & Safe Local Cleanup**:
  - Added a native per-data-directory **First-Run Onboarding** wizard (language selection + optional non-admin Desktop shortcut, polished Logo A1 Win32 chrome & 4× AA widgets) that defers cleanly when launched minimized and runs once per portable `./data/` directory.
  - Added **Safe Local Cleanup** controls inside Settings (`Do not delete` by default, optional `7 / 15 / 30`-day retention strictly allowlisted to cache, temp, logs, and expired history sessions inside `./data/`, always confirmation-gated and symlink/junction-safe).
- **1-Click Anonymous Bug & Crash Reporter (Zero GitHub Account Required)**:
  - Added a unified 1-click privacy-first **Bug & Crash Reporter** across Settings, Error Logs, and Footer with transparent dual-layer redaction preview (automatically strips UIDs, profile names, star codes, local paths, tokens, and raw frames; never attaches screenshots or SQLite databases), duplicate-submission protection, zero forced browser tab opens on submit, automatic stale crash-marker expiry & atomic clearing on dismiss, and a guaranteed **offline redacted ZIP export** fallback.
- **Alt+Click Speed/Goal HUD Dock, Precision Farming & Status Bar Motion**:
  - Added a circular side **Speed / Goal HUD dock** (`Fish` / `Shellfish` / `Insects` stopwatches logging `s/catch` pace into Session History + multi-select **Session Goal** bar) gated by UIPI-safe `Alt+Click` (`WS_EX_NOACTIVATE` / `MA_NOACTIVATE` so it never steals game focus), with instant submenu auto-collapse on Alt release and a first-use Alt guidance hint.
  - Added **Precision Farming (`Trồng Trọt Chính Xác` tools 1/2/3)** locked Row-1-only Status Bar mode with smooth eating-food exit hysteresis, **Row 3 balanced 2-line wrap** (`>5` gather groups), **Master Auto-Hide** non-destructive override, and single **`Hiệu ứng chuyển động`** ON/OFF motion toggle.
- **Unified Streamer Mode (`WDA_NONE` Default) & Capture Privacy**:
  - Merged capture-exclusion and Streamer Mode into one **`Chế độ Streamer`** toggle: defaults to **OFF** (`WDA_NONE (0)` across all PEP HUD windows + Windows Snipping Tool / `Win+Shift+S` capture preservation), and when **ON** enforces `WDA_EXCLUDEFROMCAPTURE` across Overlay and Manager windows, an opaque `UID: ••••••••` mask, and masked customer identifiers in Orders.
- **Full Windows 10 & Windows 11 Capture Compatibility (Issue #2)**:
  - Implemented a 4-tier Windows Graphics Capture (WGC) capability ladder across Windows 11 24H2+, 21H2–23H2, and Windows 10 1903–22H2 plus automatic read-only `PrintWindow(PW_RENDERFULLCONTENT)` / `BitBlt` fallback and Win10-safe DPI, display-affinity, DWM, and client-crop guards.
- **Consolidated 3-Tab `Giao diện & HUD` Settings, Redesigned `Cập nhật` Hero & Native Polish**:
  - Consolidated overlay appearance, Status Bar, and Notifications/Orders controls into a sticky pinned 3-tab **`Giao diện & HUD`** panel (`Chung | Thanh trạng thái | Noti & Đơn hàng`), redesigned the **`Cập nhật`** hero banner (hiding `Cập nhật ngay` when already up-to-date, forward-compatible with future unified `v1.0.4` builds), replaced native white Windows messageboxes with themed **`CozyConfirmDialog`**, added a draggable vertical splitter in **Session History**, native Windows tray minimize balloon (`Shell_NotifyIconW`), compact refresh icon buttons, non-clipping themed **`CozyDropdown`** (Click-1 open / Click-2 close), diacritic-folded Settings search, privacy-safe JSON Backup/Restore, and zero-PII Health Diagnostics.
- **Official Logo A1 Branding, Expanded 15-Language Offline Catalog & FP16-B OCR Models**:
  - Upgraded branding to **Logo A1** (`pep-hud-logo.png`, 7-size `pep-hud.ico`, Win32 `AppUserModelID` + `WM_SETICON` taskbar icon, and slim bottom-right Logo A1 watermark left of UID).
  - Synced the offline catalog to **3,175 active items & creatures** (`3,779` total records, `42,285` localized rows across 15 official languages, `309` crafting recipes, `164` cooking recipes) and **2,474 verified `64×64` game color icons**, paired with decoupled App/Game language auto-detect hot-reload and FP16-B compressed PP-OCRv5 ONNX models (~49.6% smaller).

### Changed
- **Zero-Flicker ManagerWindow, Frameless Chrome & Polished Dialogs**: Overhauled `ManagerWindow` to a HoYoPlay-grade native shell with in-place structural diffing to eliminate tab reload flicker, simplified concise Settings copy, unified app-wide mouse-wheel scrolling, added reusable close confirmation, and fixed Donate popup flash, centering, QR image references, and sibling dialog chrome.
- **Strict Portable `./data/` & Edition Isolation**: Removed all legacy `%LOCALAPPDATA%` migration code so runtime state stays strictly inside `./data/`, and isolated portable edition language pickers cleanly between Standard (Latin) and Extended (CJK/TH/RU) builds.

### Fixed
- **Crash-Safe Canonical Event Ledger, Durable Outbox Replay & Atomic Stores**: Promoted SQLite `accepted_events` to the canonical source of truth with a durable FIFO Activity Overlay render outbox (verified with isolated real `TerminateProcess` hard-kill crash-replay tests), atomic `.bak` persistence across Orders, Profiles, and Settings stores, and a bounded uncertain-event queue.
- **OCR Throughput, Backlog Decimation & Fail-Closed Icon-Only Backup**: Eliminated backlog OCR spirals via change-preserving frame decimation, fast-rec single-pass, pre-OCR slide gating, high-confidence fail-closed icon-only banner backup, bounded backlog re-OCR promotion, 1–3 banner burst summary (`×N`), queue blink/bounce/ping-pong deduplication, diacritic resilience, wood icon veto, quantity `×N` sync, and Snow Island gate stability.
- **Sticky WGC Self-Recovery & Orders Ledger Sync**: Fixed sticky WGC fallback dropouts so capture recovers cleanly, added ribbon drop diagnostics, and tightened prefix-refined Orders synchronization with idempotent ledger ingestion.
- **3-Mechanism Session Lifecycle, Profiles & `06:00` Server Reset Split**: Implemented full 3-mechanism lifecycle (automatic `06:00` server-reset split, crash/network-drop preserve & same-day resume, and manual save on clean game exit or Stop Overlay restarting fresh at `0s`), realtime History updates, durable profile display-name persistence & UID override, auto-start with game, and startup orphan session reconciliation.
- **Full 15-Language i18n, Insect Catch Pipeline & Live Language Hot-Reload (Issue #3)**: Fixed English / 15-locale translation gaps across Status Bar, Session History item names, and `ActivityEvent.from_catch` insect category recognition (`category="insect"`, zero `shore_other` leaks), plus instant live App-language hot-reload across all 4 overlay surfaces without restarting Overlay.
- **Win32 Thread Safety & Onboarding Startup Stability**: Eliminated Tk GIL re-entrancy crashes in Win32 `WinEventHook` Alt-Tab and `WndProc` callbacks, fixed the Windows Tk first-run onboarding deadlock on withdrawn parent windows and minimized-startup deferral, and added a 45-second playtime heartbeat plus tray RAM trim.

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
