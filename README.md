<p align="center">
  <img src="assets/branding/pep-hud-logo.png" alt="PEP HUD Logo" width="136" />
</p>

<h1 align="center">PEP HUD v1.0.0</h1>

<p align="center">
  <strong>Read-Only Native Overlay, Session Tracker &amp; 15-Language Catalog for Petit Planet</strong><br />
  <em>Overlay thuần Native chỉ đọc, theo dõi phiên chơi &amp; danh mục 15 ngôn ngữ cho Petit Planet</em>
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/License-AGPL--3.0--or--later-F5C451?style=flat-square&labelColor=362B22" /></a>
  <img alt="Version 1.0.0" src="https://img.shields.io/badge/Version-1.0.0-6CC4AE?style=flat-square&labelColor=362B22" />
  <img alt="Platform Windows x64" src="https://img.shields.io/badge/Windows-x64%20Portable-FAF4E6?style=flat-square&labelColor=362B22" />
  <img alt="100% Read-Only" src="https://img.shields.io/badge/Safety-100%25%20Read--Only-6CC4AE?style=flat-square&labelColor=362B22" />
</p>

---

## 100% Read-Only Safety Guarantee / Cam kết An toàn Chỉ Đọc

**English:** PEP HUD is strictly **100% read-only**. It observes your own screen via Windows Graphics Capture (WGC) and local CPU ONNX OCR only. It **NEVER** injects DLLs, **NEVER** reads or writes game process memory, **NEVER** modifies game files, **NEVER** sends synthetic mouse/keyboard input, and **NEVER** automates gameplay.

**Tiếng Việt:** PEP HUD cam kết **100% chỉ đọc (read-only)**. Công cụ chỉ quan sát khung hình hiển thị qua Windows Graphics Capture (WGC) và nhận diện OCR ngoại tuyến trên CPU. **KHÔNG** chèn DLL, **KHÔNG** đọc/ghi bộ nhớ tiến trình game, **KHÔNG** sửa tệp game, **KHÔNG** giả lập chuột/phím và **KHÔNG** tự động hóa thao tác chơi game.

---

## Two Portable Editions / Hai Bản Portable Chính Thức

Download the portable `.zip` matching your Petit Planet in-game language from [GitHub Releases](https://github.com/LongLeo287/PEP-HUD/releases) and verify its SHA-256 digest against `SHA256SUMS.txt`.

| Edition / Phiên bản | Archive / Tệp tải | Included Languages / Ngôn ngữ hỗ trợ | Bundled PP-OCRv5 ONNX Models (Apache-2.0) |
| --- | --- | --- | --- |
| **Bản Thường / Standard** | `PEP-HUD-v1.0.0-win64-latin-portable.zip` | **9 languages:** Tiếng Việt · English · Español · Français · Deutsch · Português · Indonesia · Türkçe · Italiano (`vi`, `en`, `es`, `id`, `fr`, `de`, `pt`, `tr`, `it`) | `ch_PP-OCRv5_det_mobile.onnx` + `latin_PP-OCRv5_rec_mobile.onnx` |
| **Bản Mở Rộng / Extended** | `PEP-HUD-v1.0.0-win64-cjk-portable.zip` | **6 languages:** 简体中文 · 繁體中文 · 日本語 · 한국어 · ภาษาไทย · Русский (`zh-CN`, `zh-TW`, `ja`, `ko`, `ru`, `th`) | `ch_PP-OCRv5_det_mobile.onnx` + `ch`, `korean`, `eslav`, `th` PP-OCRv5 rec mobile |

---

## Portable Storage (`./data/`) / Lưu trữ Di động (`./data/`)

PEP HUD is **100% portable** and never pollutes `%LOCALAPPDATA%` by default:
- All writable user data (`overlay-history.sqlite3`, `profiles.sqlite3`, `overlay-settings.json`, `status-bar-settings.json`, `logs/`) is stored directly inside **`./data/`** right beside `PEP-HUD.exe`.
- You can relocate `./data/` anytime from **Settings → Data Folder** (saved cleanly in `pep-hud-bootstrap.json`).
- Updating PEP HUD preserves `./data/` and `pep-hud-bootstrap.json` completely untouched.
- If launched from a read-only folder (e.g., `Program Files`), PEP HUD falls back safely to `Documents\PEP HUD\data`.

---

## Features / Tính năng nổi bật

- **Pure-Native Lightweight Architecture / Thuần Native siêu nhẹ**: Zero Electron, zero WebView2, 0% GPU overhead — native Win32/Tk Management Window + System Tray (`Shell_NotifyIconW`) + click-through alpha-blended Status Bar & Activity Overlay.
- **3-Row Adaptive Status Bar**:
  - **Row 1**: Clock, playtime, stamina (current & spent today via `<1ms` HSV fast-path), coins earned, system telemetry.
  - **Row 2**: Fauna catches (`Fish`, `Shellfish`, `Insects`) with `Purple` & `Gold` tier highlights.
  - **Row 3**: 9 toggleable Gather categories (`Wood`, `Sap`, `Ore`, `Fruit`, `Flower`, `Shell`, `Coral`, `Mushroom`, `Weed`).
- **Activity Overlay Card**: Displays verified local-player catches and gather bursts with habitat, season, time/weather, tier badge, and crisp offline 64×64 icons (1,774 icons bundled). Unknown or guest-owned banners fail closed and never pollute your counters.
- **Multi-Account UID Tracking & Server Reset**: Auto-detects bottom-right UID read-only, isolates history per UID, and tracks daily reset accurately across `Asia`, `America`, `Europe`, and `TW / HK / MO` servers (`06:00` local server reset).
- **Management Window & System Tray**: 3 clean tabs (**Profiles**, **History**, **Settings**), single-instance Win32 mutex guard, Cozy Dark & Light themes, optional Windows startup (`HKCU\...\Run`, zero admin), and SemVer 2.0.0 GitHub Releases auto-updater with mandatory SHA-256 verification.
- **100% Bundled Open-Source Typography**: Bundles **Be Vietnam Pro** (SIL OFL 1.1) for Latin languages (`vi`, `en`, `es`, `id`, `fr`, `de`, `pt`, `tr`, `it`) and **Noto Sans** / **Noto Sans Thai** / **Noto Sans CJK** (SIL OFL 1.1) directly in the CJK/Non-Latin edition (`zh-CN`, `zh-TW`, `ja`, `ko`, `ru`, `th`). **Zero** lookups from the game folder or `C:\Windows\Fonts`.

---

## Quick Start / Bắt đầu nhanh

1. Download `PEP-HUD-v1.0.0-win64-latin-portable.zip` (or `-cjk-portable.zip`) from [Releases](https://github.com/LongLeo287/PEP-HUD/releases).
2. Extract to any writable folder (e.g. `D:\Games\PEP-HUD\`).
3. Double-click **`PEP-HUD.exe`** — the Management Window and System Tray icon open immediately.
4. Click **Start Overlay / Bắt đầu Overlay** and launch Petit Planet.

Useful CLI flags:
```powershell
.\PEP-HUD.exe --version       # Print version & edition
.\PEP-HUD.exe --self-check    # Verify catalog, OCR models, font, branding & portable ./data/
.\PEP-HUD.exe --minimized     # Start minimized to System Tray
```

---

## 15-Language i18n Coverage / Hỗ trợ 15 Ngôn ngữ

Every entity in the bundled read-only catalog (`catalog.sqlite3`, 1,979 Gameta-synced entities × 15 locales) uses verified official/Gameta terminology — **zero machine-translated or fabricated game names**. Whenever any of the 21 non-Gameta gather items lacks a localized string in a non-VI/non-EN language, PEP HUD **automatically falls back to verified English (`en`)**.

| Code | Language | Edition | HUD Entity Coverage | Fallback Policy |
| --- | --- | --- | --- | --- |
| `vi` | Tiếng Việt | Latin | 618 / 618 (100%) | Verified complete |
| `en` | English | Latin | 618 / 618 (100%) | Verified complete |
| `es` | Español | Latin | 597 / 618 (96.6%) | Auto `en` fallback for 21 non-Gameta items |
| `id` | Bahasa Indonesia | Latin | 597 / 618 (96.6%) | Auto `en` fallback for 21 non-Gameta items |
| `fr` | Français | Latin | 597 / 618 (96.6%) | Auto `en` fallback for 21 non-Gameta items |
| `de` | Deutsch | Latin | 597 / 618 (96.6%) | Auto `en` fallback for 21 non-Gameta items |
| `pt` | Português | Latin | 597 / 618 (96.6%) | Auto `en` fallback for 21 non-Gameta items |
| `tr` | Türkçe | Latin | 597 / 618 (96.6%) | Auto `en` fallback for 21 non-Gameta items |
| `it` | Italiano | Latin | 597 / 618 (96.6%) | Auto `en` fallback for 21 non-Gameta items |
| `zh-CN` | 简体中文 | CJK | 597 / 618 (96.6%) | Auto `en` fallback for 21 non-Gameta items |
| `zh-TW` | 繁體中文 | CJK | 597 / 618 (96.6%) | Auto `en` fallback for 21 non-Gameta items |
| `ja` | 日本語 | CJK | 597 / 618 (96.6%) | Auto `en` fallback for 21 non-Gameta items |
| `ko` | 한국어 | CJK | 597 / 618 (96.6%) | Auto `en` fallback for 21 non-Gameta items |
| `ru` | Русский | CJK | 597 / 618 (96.6%) | Auto `en` fallback for 21 non-Gameta items |
| `th` | ภาษาไทย | CJK | 597 / 618 (96.6%) | Auto `en` fallback for 21 non-Gameta items |

---

## Build from Source / Tự build từ mã nguồn

Requires **Windows 10/11 (x64)** and **Python 3.11+**:

```powershell
# 1. Provision local venv, dependencies & verified PP-OCRv5 ONNX models
.\setup_ocr.ps1

# 2. Run full test suite & release verification gate
.\verify_release.ps1

# 3. Build Portable ZIP editions + SHA256SUMS.txt
.\tools\build_portable.ps1 -Edition latin
.\tools\build_portable.ps1 -Edition cjk
```

---

<a id="support"></a>

## Support / Ủng hộ dự án

**Tiếng Việt:** PEP HUD hoàn toàn **100% miễn phí & mã nguồn mở (`AGPL-3.0`)** — không quảng cáo, không bán tính năng. Nếu công cụ hữu ích với bạn, mọi đóng góp hoàn toàn **tự nguyện** đều giúp tác giả duy trì và phát triển thêm tính năng mới:

**English:** PEP HUD is **100% free and open-source (`AGPL-3.0`)** with zero ads and zero paywalled features. If you enjoy using it, completely **voluntary** support is always appreciated:

<p align="center">
  <table>
    <tr>
      <td align="center"><strong>MB Bank (VietQR)</strong><br /><img src="assets/branding/donate-mb-bank-qr.png" alt="MB Bank Support QR" width="220" /></td>
      <td align="center"><strong>MoMo (VietQR)</strong><br /><img src="assets/branding/donate-momo-qr.png" alt="MoMo Support QR" width="220" /></td>
    </tr>
  </table>
</p>

---

## License & Author / Giấy phép & Tác giả

- **Author / Tác giả:** **LongLeo** ([https://github.com/LongLeo287/PEP-HUD](https://github.com/LongLeo287/PEP-HUD))
- **License / Giấy phép:** [GNU Affero General Public License v3.0 (`AGPL-3.0-or-later`)](LICENSE)
- **Third-Party Notices:** See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- **Disclaimer:** PEP HUD is an independent, non-commercial fan-made companion project and is not affiliated with, endorsed by, or sponsored by HoYoverse / Cognosphere. Petit Planet and all associated game assets remain the property of their respective owners.
