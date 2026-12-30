<div align="center">

<img src="assets/branding/pep-hud-logo.png" alt="PEP HUD — Official Logo A1" width="136" />

# PEP HUD

Ultra-lightweight, 100% read-only native HUD overlay, **Orders** tracker & session companion for **Petit Planet** (Windows)

<p>
  <a href="https://pep-hud.vercel.app/"><img src="https://img.shields.io/badge/pep--hud.vercel.app-E6B84C?style=for-the-badge&logo=vercel&logoColor=2E2620" alt="PEP HUD Official Website" /></a>
  <a href="https://github.com/LongLeo287/PEP-HUD/releases/latest"><img src="https://img.shields.io/badge/Download%20Latest-2EA043?style=for-the-badge&logo=github&logoColor=white" alt="Download Latest on GitHub Releases" /></a>
  <a href="https://pep-hud.vercel.app/docs"><img src="https://img.shields.io/badge/Docs-5C4D40?style=for-the-badge&logo=readthedocs&logoColor=FAF4DC" alt="PEP HUD Documentation" /></a>
  <a href="README.md"><img src="https://img.shields.io/badge/Ti%E1%BA%BFng%20Vi%E1%BB%87t-2E2620?style=for-the-badge&logo=googletranslate&logoColor=E6B84C" alt="Chuyển sang Tiếng Việt" /></a>
</p>

<p>
  <a href="https://github.com/LongLeo287/PEP-HUD/releases/latest"><img src="https://img.shields.io/github/v/release/LongLeo287/PEP-HUD?include_prereleases&style=flat-square&label=Release&labelColor=2E2620&color=2EA043" alt="Latest Release" /></a>
  <a href="https://github.com/LongLeo287/PEP-HUD/releases"><img src="https://img.shields.io/github/downloads/LongLeo287/PEP-HUD/total?style=flat-square&label=Downloads&labelColor=2E2620&color=3B8C6E" alt="Total Downloads" /></a>
  <a href="https://github.com/LongLeo287/PEP-HUD/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/LongLeo287/PEP-HUD/ci.yml?branch=main&style=flat-square&label=CI&labelColor=2E2620" alt="CI Status" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL--3.0-8C6D46?style=flat-square&labelColor=2E2620" alt="License AGPL-3.0" /></a>
  <a href="#download"><img src="https://img.shields.io/badge/Platform-Windows%2010%2F11-4E7A94?style=flat-square&labelColor=2E2620" alt="Platform Windows 10/11" /></a>
  <a href="#languages"><img src="https://img.shields.io/badge/Languages-15-D4A13E?style=flat-square&labelColor=2E2620" alt="15 Official Languages" /></a>
</p>

Pure-native Windows companion (zero Electron, zero WebView2) — `~0% GPU` when idle/sleeping and ultra-light during gameplay. Strictly observes visible frames via **Windows Graphics Capture (WGC)** and offline CPU OCR to track fish, shore creatures, bugs, 10 gathering groups, stamina, coins, standalone **Orders**, and per-UID session history across **15 official game languages**.

[Safety](#safety) · [Download](#download) · [Preview](#preview) · [v1.0.6 Features](#features) · [Quick Start](#quick-start) · [Privacy](PRIVACY.md) · [Security & License](#code-signing)

<br />

<img src="assets/previews/pep-hud-demo-en.gif" alt="PEP HUD — Live Overlay, Orders Tracker & Manager Demo for Petit Planet" width="840" />

*Rendered directly from PEP HUD's real Overlay engine & native Manager window using sample data (zero real UIDs).*

</div>

---

<a id="safety"></a>

## 100% Read-Only Safety & Local Privacy Guarantee

PEP HUD is engineered strictly as a **100% read-only**, local-first companion to keep your account and data safe:

- **NEVER** reads or writes game memory, **NEVER** injects DLLs, and **NEVER** hooks game processes.
- **NEVER** performs packet sniffing and **NEVER** modifies Petit Planet files or assets.
- **NEVER** sends synthetic mouse/keyboard input and **NEVER** automates gameplay.
- **100% Local-Only Storage — ZERO telemetry, ZERO background data collection:** All profiles, session history, orders, settings, and downloaded language packs stay strictly local inside **`./data/`** right beside `PEP-HUD.exe` and are never uploaded automatically. The only outbound HTTPS calls are read-only GitHub Releases update checks, user-requested SHA-256-verified language pack downloads, and user-initiated dual-redacted anonymous bug reports.
- Strictly observes visible pixels via tiered **Windows Graphics Capture (WGC)** (covering Windows 11 24H2+, Windows 11 < 24H2, and Windows 10 1903–22H2 with automatic read-only `PrintWindow`/`BitBlt` fallback plus **`1024×768`** Windowed mode support) and runs offline FP16-B PP-OCRv5 models locally on CPU (`~0% GPU` when idle/sleeping, ultra-light during gameplay).
- Review our transparent privacy commitments in [PRIVACY.md](PRIVACY.md), security & vulnerability reporting in [SECURITY.md](SECURITY.md), and signing governance in [CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md).

---

<a id="download"></a>

## Download — Official Installer & Unified Portable Package (v1.0.6)

Starting in **v1.0.4**, PEP HUD unifies all languages into one lean base (built-in **Vietnamese** & **English** plus 13 on-demand language packs in-app) and ships in **two zero-UAC formats** on [GitHub Releases](https://github.com/LongLeo287/PEP-HUD/releases):

| Component | v1.0.6 Release Artifact | Best For & Included Features |
| --- | --- | --- |
| **Official Windows Installer (Recommended)** | `PEP-HUD-v1.0.6-win64-Setup.exe` | Per-user **Inno Setup 6 (`lzma2/ultra64`)** installer (zero UAC, English & Vietnamese), smart non-OS drive default with full directory choice, Desktop/Start Menu shortcuts, optional auto-start with Windows/game, safe upgrade, and **optional Portable data migration** |
| **Unified Portable Package (Zero-Install)** | `PEP-HUD-v1.0.6-win64-portable.zip` | Extract and run anywhere; built-in offline **Vietnamese (`vi`)** & **English (`en`)** (`ch_PP-OCRv5_det_mobile.onnx`, `latin_PP-OCRv5_rec_mobile.onnx`, `Be Vietnam Pro` SIL OFL 1.1 fonts, 15-language offline catalog) |
| **13 On-Demand Language Packs & OTA Data** *(downloaded & updated silently in-app)* | `PEP-HUD-langpack-*-v1.0.6.zip` + `PEP-HUD-catalog-v1.0.6.zip` + `lang-packs-manifest.json` | Installed directly from **First-Run Onboarding** or **Settings → Language Pack Manager** into **`./data/lang_packs/`** with strict **SHA-256** verification; silently auto-updates installed packs & game catalog database (`./data/catalog/`) in the background without reinstalling |

### Verify Archive Integrity with `SHA256SUMS.txt` (PowerShell)

```powershell
# Compare the SHA-256 hash of Setup.exe or Portable ZIP against SHA256SUMS.txt on GitHub Releases
Get-FileHash .\PEP-HUD-v1.0.6-win64-Setup.exe -Algorithm SHA256
Get-FileHash .\PEP-HUD-v1.0.6-win64-portable.zip -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

> **100% Portable Storage (`./data/`) & Automatic v1.0.3 Migration:** All session history, UID profiles, orders, settings, and downloaded language packs (**`./data/lang_packs/`**) live cleanly inside **`./data/`** beside `PEP-HUD.exe` (never polluting `%LOCALAPPDATA%`). Upgrading from **v1.0.3** (both Latin & CJK editions) automatically migrates active language assets into `./data/lang_packs/` or queues a non-blocking background restore while preserving `./data/`. You can relocate your data folder anytime from **Settings → Data Folder**.

---

<a id="preview"></a>

## Visual Preview

*Preview images below are produced directly by PEP HUD's real native renderers from synthetic demo data using bundled open-source fonts — zero real player UIDs or personal data.*

<details open>
<summary>🌙 Full Overlay — Cozy Dark Theme</summary>

![PEP HUD — Full Overlay Cozy Dark](assets/previews/combined-dark.png)

</details>

<details>
<summary>☀️ Full Overlay — Cozy Light Theme</summary>

![PEP HUD — Full Overlay Cozy Light](assets/previews/combined-light.png)

</details>

<details open>
<summary>📦 New in v1.0.3: Orders Overlay (Minimal Default & Alt+Hover Controls)</summary>

![PEP HUD — Orders Overlay v1.0.3](assets/previews/orders-dark.png)

</details>

<details>
<summary>📊 3-Row Adaptive Status Bar</summary>

![PEP HUD — 3-Row Status Bar](assets/previews/status-dark.png)

</details>

<details>
<summary>✨ Gold-Tier Activity Overlay Card</summary>

![PEP HUD — Gold-Tier Activity Card](assets/previews/activity-dark.png)

</details>

---

<a id="features"></a>

## Key Highlights & What's New in v1.0.6

- 🔄 **Silent Background OTA Auto-Update for Language Packs & Game Catalog — NEW in v1.0.6**:
  - Keeps the core binary lean (`vi` & `en` built in) while silently checking ETag (`304 Not Modified`) and updating ONLY installed language packs plus the game catalog database (`./data/catalog/catalog.sqlite3`) in the background when new event items or terminology ship — verified with SHA-256 + SQLite `PRAGMA quick_check` and hot-reloaded live into the running Overlay without reinstalling.
- 🌐 **100% Complete 15-Language Localization, Auto-Detect Hot-Reload & Zero-Tofu Thai Overlay**:
  - Completed **100% translations across all 15 official Petit Planet languages** using verified official game terminology across the entire ManagerWindow, Orders tab, Settings, Popups, System Tray, and all 3 Overlays (4,830 untranslated entries fixed + live `StringVar` refresh without restart).
  - Added O(1)-cached composite PIL font fallback to `Be Vietnam Pro` for ASCII/digits when rendering `Noto Sans Thai`, eliminating `.notdef` tofu boxes on Thai overlays (zero missing glyphs across all 15/15 languages).
  - Fixed **1-shot `[E]` in-game language auto-detection & live OCR hot-reload** across all 7 OCR holders, supporting bidirectional switching between Latin and Thai/CJK/Korean/Cyrillic packs immediately without restarting PEP HUD.
- 🌐 **Unified Single Portable Package & Resilient On-Demand Language Packs**:
  - **One Portable Download (`PEP-HUD-v1.0.6-win64-portable.zip`)**: Ships with **Vietnamese (`vi`)** and **English (`en`)** built in for 100% offline use while keeping the base download lean.
  - **13 On-Demand Language Packs with 3× Auto-Retry, HTTP Range Resume & SHA-256**: Streamed over HTTPS into **`./data/lang_packs/`** with **3× exponential-backoff retry** (`1s → 2s → 4s`), **HTTP `Range` (206) resume** with clean `200 OK` fallback, live **MB/s speed & ETA**, strict **SHA-256** verification, zip-slip protection, clean rollback on cancel/failure, and reference-counted shared OCR/font packs (`cjk-ocr`, `cjk-font`, `ko-ocr`).
  - **Auto-Prompt on Detected Game Language & Dimmed Dropdowns**: When 1-shot detection spots an uninstalled game language, PEP HUD displays a clean dismissible 1-click download banner (or a single rate-limited tray notice when minimized) that streams, verifies, switches `game_language`, and hot-reloads OCR/fonts automatically; Onboarding & Settings dropdowns show uninstalled packs dimmed with inline download progress.
  - **Settings Language Pack Manager & Automatic v1.0.3 Migration**: Inspect `./data/lang_packs/` disk usage, install or safely delete packs (protecting `vi`/`en` and active languages), and automatically migrate v1.0.3 Latin/CJK setups.
- ⌨️ **Configurable Global Hotkeys (`Win32 RegisterHotKey`) — NEW in v1.0.4**:
  - Built strictly on standard Windows **`RegisterHotKey` / `UnregisterHotKey`** (zero keyboard hooks or input injection) with 3 customizable shortcuts: **`Ctrl+Shift+H`** (Quick Hide/Show All Overlays without stopping tracking), **`Ctrl+Shift+S`** (Quick Toggle Streamer Mode), and **`Ctrl+Shift+R`** (1-shot Rescan UID & Game Language).
  - Rebind via interactive Recorder Pill, unbind (`×`), or **Reset Defaults** in **Settings → HUD & Overlay → Hotkeys**, blocking bare game keys (`WASD`/`E`) and reporting duplicate or OS shortcut conflicts inline.
- 💾 **Auto-Backup `data/` & 1-Click Backup/Restore — NEW in v1.0.4**:
  - Lock-safe atomic SQLite snapshots via **`sqlite3.Connection.backup()`** run automatically before updates and database schema migrations, keeping the **3 newest auto-backups** in `./data/backups/`.
  - **Backup Now** (local `.zip` of SQLite DBs + settings/orders JSON, excluding logs/cache) and **Restore Backup** (validates ZIP + `PRAGMA integrity_check`, creates a safety auto-backup first, then restores and refreshes live UI) in **Settings → Data & System**.
- 🎛️ **1-Click HUD Presets & Order Complete Chime — NEW in v1.0.4**:
  - **4 HUD Presets** at the top of **Settings → HUD & Overlay** (**`Full`** · **`Minimal`** · **`Orders Grind`** · **`Livestream`**) with an automatic **`Custom`** indicator whenever settings diverge, hot-applying live across Settings and Overlay with zero restart.
  - **Order Complete Chime**: Pure-Python synthesized cozy notification (zero external audio dependencies) played once when an active order hits 100%, with 3 gentle tones (**Soft Bell**, **Cozy Chime**, **Gentle Pop**), volume scaling (`25%`–`100%`), and a **Test Sound** preview button under **Settings → HUD & Overlay → Noti & Orders**.

- 📊 **3-Row Adaptive Status Bar**:
  - **Row 1**: Live clock, pure session playtime, current stamina & stamina spent today (`<1ms` fast-path), and coins earned.
  - **Row 2**: **Fish → Shore Creatures → Bugs** counters with separate **Purple** & **Gold** rarity highlights.
  - **Row 3**: **10 toggleable gather groups** (**Wood**, **Sap**, **Ore**, **Fruit**, **Flower**, **Shell**, **Coral**, **Mushroom**, **Weed**, **Crop**) with balanced **2-line wrap** (`>5` groups), **Precision Farming (tools 1/2/3)** Row-1-only lock with smooth eating-food exit hysteresis, **Master Auto-Hide** override, and a single **Motion Effects** toggle.
  - **Alt+Click Speed / Goal Dock**: Opt-in side stopwatches (`s/catch`) for Fish / Shore Creatures / Bugs and a multi-select Session Goal bar — UIPI-safe `Alt+Click` without stealing game focus, with instant submenu auto-collapse on Alt release.
- 🎴 **Activity Overlay**:
  - Reads the game's **2-slot left banner stack** and displays verified catches & gathers as **white / purple / gold tapering ribbons** with habitat, exclusive regions, season, time/weather, and crisp real game color icons.
  - Supports **1–3 recent banner burst summary (`×N`)**, **fail-closed visitor filtering** (ignores guest banners), **30s auto-hide**, plus **high-confidence icon-only backup** and **bounded backlog re-OCR** so rapid harvest bursts never stall or double-count.
- 📦 **Standalone Orders (`Đơn hàng`) — NEW in v1.0.3**:
  - **Decluttered 3-tab ManagerWindow `Orders` view (`Active | Queue | History`)**: Clean **`+ Add Order` (`+ Thêm đơn`)** creation modal, **`Recipient` (`Người nhận`)** tracking, 1-click **`✓ Complete` (`✓ Hoàn thành`)**, clear Active Hero card, multi-paused order switching, independent targets for **Fish / Shore Creatures / Bugs**, strict **no-carryover** between customers, **mid-order edits preserving progress**, and **multi-day pause/resume** across the `06:00` server daily reset.
  - **Standalone minimal Orders Overlay (Full & Compact) — 100% manual-next**: Anchored on the right side (below the top-right game menu & above Activity Overlay) with **5-stage milestone progress bars** and **zero automatic jumping to the next order** so you stay in full control; UIPI-safe **`Alt+Hover`** reveals compact status/timer & controls with a **3-second inline confirm** for Reset/Cancel, **`Alt+Drag`** repositioning, and **auto-hide in NPC dialogs, cutscenes, and menus**.
- 🖥️ **Zero-Flicker ManagerWindow, Proactive Update Alerts & Pinned 3-Tab `Appearance & HUD` Settings**:
  - Pure-native HoYoPlay-grade shell with **zero-flicker in-place updates**, sticky pinned 3-tab **`Appearance & HUD`** settings (`General | Status Bar | Noti & Orders`), themed **`CozyConfirmDialog`** (Dark & Light), draggable vertical splitter in **Session History**, native Windows tray minimize notification, redesigned **`Updates`** & **`About`** hero banners with crisp **GitHub / Releases / Bug** action icons, diacritic-folded Settings search, and privacy-safe JSON Settings Backup/Restore.
  - **Proactive New-Version Alerts**: Displays a cozy **Update Available popup** when a newer GitHub release is detected, lights up a crisp **red indicator dot on the System Tray icon and Settings/Updates sidebar**, and sends a deduplicated native **Windows tray balloon** without interrupting active gameplay.
  - **First-Run Onboarding Wizard**: Pick your language with **country-flag selector cards**, toggle **`Auto-start when game opens` (`Tự động bật khi mở game`)**, and optionally create a non-admin Desktop shortcut on first launch.
  - **Safe Local Cleanup**: Defaults to *Do not delete*; targets only allowlisted cache/temp/log/expired-history artifacts (`7 / 15 / 30`-day retention) inside `./data/` and always requires explicit confirmation.
  - **One-Click Safe Updates**: Chunked streaming download with live progress UI, mandatory `SHA256SUMS.txt` verification, and guaranteed `./data/` preservation.
- 🛡️ **Unified Streamer Mode (`WDA_NONE` Default), Win10/11 Compatibility & `1024×768` Windowed Support**:
  - Defaults to **OFF** (`WDA_NONE`) so OBS Display Capture, screen recording, and Windows Snipping Tool (`Win+Shift+S`) capture PEP HUD normally; turning it **ON** enables **`WDA_EXCLUDEFROMCAPTURE`** across Overlay & Manager windows, overlays an opaque **`UID: ••••••••`** mask, and masks recipient UIDs/names across both Orders and Orders Overlay.
  - Full **Windows 10 & Windows 11 < 24H2** support via the tiered WGC + `PrintWindow`/`BitBlt` fallback ladder, plus verified **`1024×768`** Windowed mode scaling & UID detection.
  - Automatic read-only multi-UID tracking with a **3-mechanism session lifecycle** (`06:00` server-time daily rollover, crash/network-drop preserve & same-day resume, and manual save on clean exit or Stop Overlay).
- 🧱 **Crash-Safe Event Ledger, Health Snapshot & 1-Click Anonymous Bug Reporter**:
  - Canonical SQLite **Event Ledger** + durable **FIFO outbox replay** and atomic **`.bak` store recovery** ensure hard kills or crashes never lose or duplicate records, paired with WGC self-recovery on Windows 10 & 11.
  - **1-Click Anonymous Bug & Crash Reporter + Zero-PII Health Snapshot (No GitHub Account Required)**: Unified in-app dialog with dual-layer privacy redaction preview, automatic **Health Snapshot** header, and **silent-fault diagnostic codes** (`[CAPTURE_NO_FRAMES_10S]`, `[UID_STUCK_15S]`, `[CAPTURE_FALLBACK_GDI]`) — strips UIDs, player names, star codes, local paths, and tokens; never attaches game frames, screenshots, or SQLite DBs — with a guaranteed **offline redacted `.zip` export** fallback.
- 🌍 **15-Language Offline Catalog, 1-Shot `[E] Backpack` Detection & Open-Source Fonts**:
  - Resolves **15-language localization gaps (Issue #3)** and adds **1-shot `[E] Ba Lô / Backpack` in-game language auto-detection** with instant hot-reload across all overlay surfaces without restarting Overlay.
  - Bundles **3,175 synced active items & creatures** (`42,285` localized rows across **15 official game languages**), **2,474 real `64×64` game color icons**, and ships **Be Vietnam Pro** & **Noto Sans / Noto Sans CJK** (`SIL OFL 1.1`) locally — never reads fonts from your game installation.

<a id="languages"></a>

<details>
<summary>🌐 View all 15 supported game languages</summary>

| Code | Language | Delivery | Catalog, OCR & Font Notes |
| --- | --- | --- | --- |
| `vi` | Tiếng Việt | **Built-in** | Offline UI, catalog, `latin` OCR & `Be Vietnam Pro` |
| `en` | English | **Built-in** | Offline UI, catalog, `latin` OCR & `Be Vietnam Pro` |
| `es` | Español | On-demand (`./data/lang_packs/`) | Lightweight locale pack + built-in `latin` OCR & `Be Vietnam Pro` |
| `id` | Bahasa Indonesia | On-demand (`./data/lang_packs/`) | Lightweight locale pack + built-in `latin` OCR & `Be Vietnam Pro` |
| `fr` | Français | On-demand (`./data/lang_packs/`) | Lightweight locale pack + built-in `latin` OCR & `Be Vietnam Pro` |
| `de` | Deutsch | On-demand (`./data/lang_packs/`) | Lightweight locale pack + built-in `latin` OCR & `Be Vietnam Pro` |
| `pt` | Português | On-demand (`./data/lang_packs/`) | Lightweight locale pack + built-in `latin` OCR & `Be Vietnam Pro` |
| `tr` | Türkçe | On-demand (`./data/lang_packs/`) | Lightweight locale pack + built-in `latin` OCR & `Be Vietnam Pro` |
| `it` | Italiano | On-demand (`./data/lang_packs/`) | Lightweight locale pack + built-in `latin` OCR & `Be Vietnam Pro` |
| `zh-CN` | 简体中文 | On-demand (`./data/lang_packs/`) | Locale pack + shared `cjk-ocr` (`ch`) & `cjk-font` (`Noto Sans CJK`) |
| `zh-TW` | 繁體中文 | On-demand (`./data/lang_packs/`) | Locale pack + shared `cjk-ocr` (`ch`) & `cjk-font` (`Noto Sans CJK`) |
| `ja` | 日本語 | On-demand (`./data/lang_packs/`) | Locale pack + shared `cjk-ocr` (`ch`) & `cjk-font` (`Noto Sans CJK`) |
| `ko` | 한국어 | On-demand (`./data/lang_packs/`) | Locale pack + `ko-ocr` (`korean`) & shared `cjk-font` |
| `ru` | Русский | On-demand (`./data/lang_packs/`) | Complete bundle: locale, `eslav` OCR & `Noto Sans` |
| `th` | ภาษาไทย | On-demand (`./data/lang_packs/`) | Complete bundle: locale, `th` OCR & `Noto Sans Thai` |

</details>

---

<a id="quick-start"></a>

## Quick Start

1. Download **`PEP-HUD-v1.0.6-win64-Setup.exe`** *(recommended — zero-UAC installer with optional Portable data migration)* or **`PEP-HUD-v1.0.6-win64-portable.zip`** (extract to any writable folder) from [GitHub Releases](https://github.com/LongLeo287/PEP-HUD/releases).
2. Launch **`PEP-HUD.exe`** — the First-Run Onboarding wizard lets you choose Vietnamese/English immediately or download any of the 13 additional language packs inline, plus an optional non-admin Desktop shortcut, then opens the Management Window and System Tray.
3. Click **Start Overlay** (or enable auto-start with game under **Settings → HUD & Overlay**) and play **Petit Planet** normally.

> Closing the Management Window minimizes PEP HUD to the System Tray without interrupting your active Overlay or session counters.

<details>
<summary>⌨️ Optional CLI Flags</summary>

```powershell
.\PEP-HUD.exe --version       # Print version & unified portable edition
.\PEP-HUD.exe --self-check    # Verify offline catalog, OCR models, language packs, fonts & ./data/
.\PEP-HUD.exe --minimized     # Start minimized to System Tray
```

</details>

---

<a id="code-signing"></a>

## Code Signing, Build Provenance & Security Policy

Free code signing provided by SignPath.io, certificate by SignPath Foundation.

- **Public Reproducible Builds (GitHub Actions CI/Release + Build Provenance Attestation):** Official portable builds are compiled publicly on GitHub Actions directly from this repository with **GitHub Build Provenance Attestation** and verifiable **`SHA256SUMS.txt`** checksums.
- **Rollout Transparency:** Automated Authenticode code signing via **SignPath.io** is enabled for official releases starting from **`v1.1.0`** onwards. Releases in the **`v1.0.x`** series ship with **`SHA256SUMS.txt`** and GitHub Build Provenance Attestation.
- **Signing & Security Policies:** See [CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md) for signing scope, maintainer approval controls, and verification commands, and [SECURITY.md](SECURITY.md) for our local-only privacy guarantees and vulnerability reporting process.

---

<a id="support"></a>

## Support

PEP HUD is **100% free and open-source (`AGPL-3.0`)** — no ads, no paywalled features. If it makes your Petit Planet sessions more enjoyable, consider leaving a [⭐ Star on GitHub](https://github.com/LongLeo287/PEP-HUD) or offering completely **voluntary** support via the QR codes below:

<div align="center">
  <table>
    <tr>
      <td align="center"><strong>MB Bank (VietQR)</strong><br /><img src="assets/branding/donate-mb-bank-qr.png" alt="MB Bank Support QR" width="210" /></td>
      <td align="center"><strong>MoMo (VietQR)</strong><br /><img src="assets/branding/donate-momo-qr.png" alt="MoMo Support QR" width="210" /></td>
    </tr>
  </table>
</div>

---

## Acknowledgements

- **[Gameta](https://gameta.gg/petit-planet/)**: Primary 15-language community reference and gameplay icons for the offline catalog.
- **[MaaPetit](https://github.com/architect9331/MaaPetit)**: Inspiration for clean player-focused Petit Planet community tooling.
- **[MaaFramework](https://github.com/MaaXYZ/MaaFramework)**: Inspiration from the open-source companion ecosystem.
- **[PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)**: Apache-2.0 PP-OCRv5 text recognition models (ONNX packages via [RapidOCR](https://github.com/RapidAI/RapidOCR)).

---

## Contributors

Thanks to everyone who contributes code, bug reports, and feedback to improve PEP HUD!

<a href="https://github.com/LongLeo287/PEP-HUD/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=LongLeo287/PEP-HUD" alt="Contributors" />
</a>

---

## Star History

<a href="https://www.star-history.com/#LongLeo287/PEP-HUD&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=LongLeo287/PEP-HUD&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=LongLeo287/PEP-HUD&type=Date" />
    <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=LongLeo287/PEP-HUD&type=Date" />
  </picture>
</a>

---

## Build from Source (Developers)

Requires **Windows 10/11 (x64)** and **Python 3.11+**:

```powershell
# 1. Provision local venv, dependencies & SHA-256 verified PP-OCRv5 ONNX models
.\setup_ocr.ps1 -IncludeCjk

# 2. Run privacy gate, offline catalog checks & release verification
.\verify_release.ps1

# 3. Build the unified Portable ZIP + 13 on-demand Language Packs + lang-packs-manifest.json & SHA256SUMS.txt
.\tools\build_portable.ps1

# 4. (Optional, requires Inno Setup 6) Build the LZMA2 Setup.exe installer & refresh SHA256SUMS.txt
.\tools\build_installer.ps1 -UpdateChecksums
```

---

<a id="license"></a>

## License, Third-Party Notices & DMCA

- **Author:** **LongLeo** ([https://github.com/LongLeo287/PEP-HUD](https://github.com/LongLeo287/PEP-HUD))
- **Website:** [https://pep-hud.vercel.app](https://pep-hud.vercel.app)
- **License:** [GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`)](LICENSE)
- **Third-Party Notices:** See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for full notices covering bundled libraries, OCR models (`Apache-2.0`), and SIL OFL 1.1 fonts.
- **Disclaimer & DMCA:** PEP HUD is an independent, non-commercial fan-made companion project and is **not** affiliated with, endorsed by, or sponsored by HoYoverse / Cognosphere. *Petit Planet* and all associated trademarks and original assets remain the property of their respective owners. Rights holders requesting removal of any referenced community asset may open a [GitHub Issue](https://github.com/LongLeo287/PEP-HUD/issues) for prompt review and takedown.
