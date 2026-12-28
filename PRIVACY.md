# Privacy Policy — PEP HUD

**Effective Version:** v1.0.4+  
**License:** GNU AGPL-3.0-or-later  
**Repository:** https://github.com/LongLeo287/PEP-HUD  
**Website:** https://pep-hud.vercel.app/

---

## 1. Zero Telemetry, Zero Analytics, Zero Tracking

PEP HUD is a **100% local-first, read-only** desktop companion for Petit Planet on Windows.

- **No telemetry or analytics**: PEP HUD never collects usage metrics, crash analytics without consent, hardware fingerprints, advertising IDs, or background diagnostics.
- **No account required**: PEP HUD runs completely offline with no login, no cloud sync, and no background account polling.
- **No game interference**: PEP HUD **never** reads or writes game memory, **never** injects DLLs, **never** hooks DirectX/Vulkan/keyboard input, **never** modifies game files, and **never** sends synthetic mouse or keyboard input.

## 2. 100% Local Data Storage (`./data/`)

All user data stays strictly on your own computer inside the portable **`./data/`** directory right beside `PEP-HUD.exe` (or the custom data directory you select in Settings):

- `overlay-history.sqlite3` / `pep_hud.sqlite3` — session counters, catch/gather history, and local event ledger
- `orders.json` — local Orders queue and completion history
- `overlay-settings.json`, `status-bar-settings.json`, `settings.json` — UI, hotkey, preset, and language preferences
- `profiles.sqlite3` — local UID profile display labels
- `lang_packs/` — optional on-demand OCR/font/locale language packs downloaded at your request
- `backups/` — local ZIP snapshots created by Auto-Backup or 1-Click Backup
- `logs/` — local rotating error & crash logs (automatically pruned after 14 days / 20 MiB)

In addition, PEP HUD writes two non-sensitive per-user Windows Registry path pointers under `HKCU\Software\PEP HUD` (`LastDataDir`, `LastAppDir`) solely so future installer upgrades can offer to migrate your Portable `data/` folder, and an optional `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\PEPHUD` entry only if you explicitly enable *Launch with Windows*. Neither key is ever transmitted over the network.

## 3. Exact Outbound Network Endpoints

PEP HUD makes **zero** network connections except for the following explicit, HTTPS-only purposes:

| Purpose | Exact Endpoint(s) | Trigger | Data Sent |
| --- | --- | --- | --- |
| **Update Check** | `https://api.github.com/repos/LongLeo287/PEP-HUD/releases/latest` | Startup check (if enabled in Settings) or manual *Check for Updates* | Standard HTTPS `GET` with `User-Agent: PEP-HUD/<version>` and `If-None-Match` ETag header only |
| **Update & Language Pack Downloads** | `https://github.com/LongLeo287/PEP-HUD/releases/download/...` and `https://objects.githubusercontent.com/...` | Explicit user click (*Update Now* or *Download Language Pack*) | Standard HTTPS `GET` only; every archive is verified against pinned **SHA-256** checksums before extraction |
| **Optional 1-Click Anonymous Bug Report** | `https://pep-hud.vercel.app/api/report` | **Strictly user-initiated** (explicit consent checkbox after previewing the redacted payload) | Redacted bug summary, non-PII diagnostic summary (`OS build`, `DPI`, `HDR flag`, `aspect ratio`, `version`), redacted log excerpt, and an invisible SHA-256 anti-spam Proof-of-Work token (`pow`). **Never** sends screenshots, raw game frames, SQLite databases, UIDs, player names, star codes, local file paths, or tokens. |

## 4. Dual-Layer Redaction for Optional Bug Reports

Before any bug report is displayed in preview or submitted, PEP HUD applies two independent redaction layers:

1. **Client-side redaction** inside `PEP-HUD.exe`: strips 7–12 digit UIDs, local profile names, star codes, Windows user profile paths (`C:\Users\...\`), absolute drive paths, GitHub/Bearer tokens, and raw frame payloads.
2. **Transparent preview & consent**: you review the exact redacted text before clicking Submit, or you may export an offline redacted `.zip` bundle instead.

## 5. Tóm tắt Tiếng Việt (Vietnamese Summary)

- **Không telemetry, không theo dõi ngầm**: PEP HUD không thu thập dữ liệu sử dụng, không cần đăng nhập và hoàn toàn không can thiệp game (không đọc bộ nhớ, không chèn DLL, không hook bàn phím/chuột).
- **100% lưu trữ cục bộ trong `./data/`**: Lịch sử phiên, đơn hàng, hồ sơ UID, cài đặt, bản sao lưu và gói ngôn ngữ đều nằm gọn trên máy của bạn và không bao giờ tự gửi ra ngoài.
- **Kết nối mạng minh bạch tuyệt đối**: Chỉ gọi HTTPS tới GitHub Releases (`api.github.com`, `github.com/LongLeo287/PEP-HUD/releases`, `objects.githubusercontent.com`) khi kiểm tra/tải bản cập nhật hoặc gói ngôn ngữ có xác thực **SHA-256**, và chỉ gửi báo lỗi ẩn danh tới `pep-hud.vercel.app/api/report` khi chính bạn chủ động xem trước bản đã che mờ 2 lớp và bấm xác nhận gửi.

## 6. Contact & Deletion

Because PEP HUD stores your data exclusively on your device, deleting `./data/` (or choosing *Yes* to remove `data/` during uninstall) permanently erases all local PEP HUD records. For privacy or security questions, please open an issue at https://github.com/LongLeo287/PEP-HUD/issues or see [SECURITY.md](SECURITY.md).
