# Security & Read-Only Transparency Policy — PEP HUD

[English](#english) · [Tiếng Việt](#tieng-viet)

---

<a id="english"></a>

## English

### 1. Official Download & Update Channels (Phishing / ClickFix Warning)

Download and update PEP HUD **ONLY** from these two official channels:

- **Official GitHub Releases:** `https://github.com/LongLeo287/PEP-HUD/releases`
- **Official Web Portal:** `https://pep-hud.vercel.app/`

> [!WARNING]
> **Anti-Phishing / ClickFix Warning:** PEP HUD maintainers will **NEVER** ask you in GitHub Issues, comments, Pull Requests, or Discord to run PowerShell commands (`iex`, `irm`, `Invoke-Expression`, `-EncodedCommand`), `mshta`, `certutil`, `curl | bash`, or download unsigned third-party scripts/tools to "fix" an issue or "install" an update. Treat any such comment or message as malware and never execute it.

---

### 2. Supported Versions

| Version | Security Support | Release Verification |
| --- | --- | --- |
| `1.0.x` | Supported (active fixes) | `SHA256SUMS.txt` + GitHub Build Provenance Attestation |
| `1.1.0+` *(planned)* | Planned | `SHA256SUMS.txt` + Build Provenance Attestation + SignPath Foundation Authenticode signing |

---

### 3. Strict 100% Read-Only Architecture Guarantees

PEP HUD is engineered from the ground up as a **strictly read-only**, pure-native Windows companion for *Petit Planet* (zero Electron, zero WebView2). All source code is publicly auditable under [`AGPL-3.0-or-later`](LICENSE):

- **Zero process memory access:** Never calls `ReadProcessMemory` or `WriteProcessMemory`, never scans game memory, and never attaches debuggers to the game process.
- **Zero injection or hooking:** Never injects DLLs, never patches executables, and never installs API/DirectX hooks inside *Petit Planet*.
- **Zero synthetic input or automation:** Never calls `SendInput`, `mouse_event`, `keybd_event`, or macro/automation APIs against the game window.
- **Zero game file modification:** Never reads, modifies, replaces, or redistributes *Petit Planet* game files or assets. All bundled UI fonts are open-source (`SIL OFL 1.1`) and bundled OCR models are `Apache-2.0`.
- **Zero network packet interception:** Never sniffs, proxies, or intercepts game network traffic.
- **Read-only visual observation only:** Observes only visible window pixels via standard **Windows Graphics Capture (WGC)** — the same read-only Windows API used by OBS Studio (with automatic read-only `PrintWindow`/`BitBlt` fallback) — and runs offline FP16-B PP-OCRv5 ONNX recognition locally on your CPU.

---

### 4. Local-First Privacy Guarantees

- **100% local data storage (`./data/`):** All player profiles, session history, orders, logs, and settings remain stored locally in `./data/` beside `PEP-HUD.exe` (never writing to `%LOCALAPPDATA%` and never uploading background telemetry or analytics).
- **Transparent, strictly opt-in outbound network activity:**
  1. **Optional update checks:** Read-only HTTPS requests to official GitHub Releases (`https://github.com/LongLeo287/PEP-HUD`) with mandatory `SHA256SUMS.txt` digest verification before applying updates.
  2. **1-Click Anonymous Bug & Crash Reporter (explicit user action only):** When a user chooses to submit an in-app report via `https://pep-hud.vercel.app/api/report` (or via optional GitHub OAuth Device Flow using a Windows DPAPI-encrypted current-user token with zero embedded secrets), the app displays a full redacted preview first and applies **dual-layer client + server redaction**:
     - Automatically strips 9-digit player UIDs, player names, star codes, local Windows/POSIX/UNC user paths (e.g. `C:\Users\<USER>\`), and authentication tokens.
     - **Never** attaches raw game frames, screenshots, or SQLite user databases.
     - Always provides an offline redacted `.zip` export fallback.
- **Public automated privacy gate:** Every CI run and portable release build publicly enforces `tools/privacy_audit.py` (`PRIVACY_LEAKS=0`) across both source files and final portable `.zip` archives.

---

### 5. Reproducible Builds & Release Verification

Official portable releases are built publicly on GitHub Actions `windows-latest` runners via [`.github/workflows/release.yml`](.github/workflows/release.yml) and include:

1. **SHA-256 Checksums (`SHA256SUMS.txt`):**
   ```powershell
   Get-FileHash .\PEP-HUD-v1.0.3-win64-latin-portable.zip -Algorithm SHA256
   Get-Content .\SHA256SUMS.txt
   ```
2. **GitHub Artifact Build Provenance Attestation:** Cryptographically proves that a downloaded ZIP or `SHA256SUMS.txt` was built verbatim from this public repository on GitHub Actions:
   ```powershell
   gh attestation verify .\PEP-HUD-v1.0.3-win64-latin-portable.zip --repo LongLeo287/PEP-HUD
   ```
3. **Code Signing Policy:** See [CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md) for our SignPath.io / SignPath Foundation open-source code signing policy and verification instructions (`v1.1.0+`).

---

### 6. Responsible Vulnerability Reporting

If you discover a security vulnerability, privacy redaction bypass, tampered release artifact, or credential exposure:

- **Preferred (GitHub Private Vulnerability Reporting):** Submit a confidential report via **`Security -> Advisories -> Report a vulnerability`** ([GitHub Security Advisories](https://github.com/LongLeo287/PEP-HUD/security/advisories/new)).
- **Do not** open a public GitHub Issue for exploitable vulnerabilities, token leaks, or unpatched bypasses.
- **What to include:** Affected version and edition (`latin` / `cjk`), clear reproduction steps, impact summary, and any suggested fix.
- **Response commitment:** Maintainer (`LongLeo287`) aims to acknowledge private security reports within **48–72 hours**, coordinate a fix promptly, quarantine any affected release assets if needed, and publish a transparent advisory once resolved.

---

<a id="tieng-viet"></a>

## Tiếng Việt

### 1. Kênh Tải & Cập nhật Chính thức (Cảnh báo Giả mạo / ClickFix)

Chỉ tải và cập nhật PEP HUD từ **DUY NHẤT** hai kênh chính thức sau:

- **GitHub Releases chính thức:** `https://github.com/LongLeo287/PEP-HUD/releases`
- **Trang thông tin chính thức:** `https://pep-hud.vercel.app/`

> [!WARNING]
> **Cảnh báo Mã độc Giả mạo / ClickFix:** Người duy trì PEP HUD **KHÔNG BAO GIỜ** yêu cầu người dùng trong GitHub Issues, bình luận, Pull Requests hay Discord chạy lệnh PowerShell (`iex`, `irm`, `Invoke-Expression`, `-EncodedCommand`), `mshta`, `certutil`, `curl | bash` hoặc tải script/công cụ không ký số từ bên thứ ba để "sửa lỗi" hay "cập nhật". Hãy coi mọi bình luận như vậy là mã độc và tuyệt đối không chạy.

---

### 2. Các phiên bản được hỗ trợ

| Phiên bản | Hỗ trợ bảo mật | Xác minh bản phát hành |
| --- | --- | --- |
| `1.0.x` | Đang hỗ trợ (cập nhật vá lỗi chủ động) | `SHA256SUMS.txt` + GitHub Build Provenance Attestation |
| `1.1.0+` *(dự kiến)* | Dự kiến | `SHA256SUMS.txt` + Build Provenance Attestation + Chữ ký số SignPath Foundation |

---

### 3. Cam kết Kiến trúc 100% Chỉ-Đọc (Read-Only)

PEP HUD được thiết kế từ đầu như một ứng dụng Windows thuần (không Electron, không WebView2) hoạt động **100% chỉ-đọc** cho *Petit Planet*. Toàn bộ mã nguồn đều công khai và có thể kiểm tra theo giấy phép [`AGPL-3.0-or-later`](LICENSE):

- **Không truy cập bộ nhớ tiến trình game:** Không gọi `ReadProcessMemory` hay `WriteProcessMemory`, không quét RAM game, không gắn debugger vào tiến trình game.
- **Không tiêm DLL hay hook API:** Không inject DLL, không chỉnh sửa file thực thi và không gắn hook DirectX/API vào *Petit Planet*.
- **Không gửi thao tác giả lập / macro:** Không gọi `SendInput`, `mouse_event`, `keybd_event` và không tự động hóa thao tác chơi game.
- **Không chỉnh sửa tài nguyên game:** Không đọc, sửa, thay thế hay phân phối lại bất kỳ tệp tin hoặc font nào của *Petit Planet*. Toàn bộ font giao diện đi kèm là mã nguồn mở (`SIL OFL 1.1`) và mô hình OCR là `Apache-2.0`.
- **Không chặn hay đọc gói tin mạng:** Không bắt gói tin, không cài proxy, không can thiệp lưu lượng mạng của game.
- **Chỉ quan sát hình ảnh hiển thị:** Chỉ đọc khung hình hiển thị qua chuẩn **Windows Graphics Capture (WGC)** — cùng API chỉ-đọc mà OBS Studio sử dụng (tự động dự phòng bằng `PrintWindow`/`BitBlt` chỉ-đọc) — và nhận diện chữ ngoại tuyến bằng mô hình ONNX PP-OCRv5 FP16-B ngay trên CPU máy người dùng.

---

### 4. Cam kết Quyền riêng tư & Lưu trữ Cục bộ

- **100% dữ liệu lưu tại chỗ (`./data/`):** Toàn bộ hồ sơ UID, lịch sử phiên, đơn hàng, nhật ký lỗi và cài đặt đều nằm cục bộ trong thư mục `./data/` ngay cạnh `PEP-HUD.exe` (không ghi rác vào `%LOCALAPPDATA%`, không có telemetry hay quảng cáo chạy nền).
- **Minh bạch toàn bộ kết nối mạng (chỉ 2 mục đích rõ ràng):**
  1. **Kiểm tra cập nhật tùy chọn:** Yêu cầu HTTPS chỉ-đọc tới GitHub Releases chính thức (`https://github.com/LongLeo287/PEP-HUD`), bắt buộc đối chiếu mã băm `SHA256SUMS.txt` trước khi cập nhật.
  2. **Báo lỗi ẩn danh 1-Click (chỉ chạy khi người dùng chủ động gửi):** Khi người dùng gửi báo lỗi trong ứng dụng qua `https://pep-hud.vercel.app/api/report` (hoặc tùy chọn GitHub OAuth Device Flow dùng token mã hóa DPAPI cục bộ, tuyệt đối không nhúng PAT/secret), ứng dụng luôn hiển thị trước nội dung đã ẩn danh và áp dụng **lọc che dữ liệu 2 lớp (client + server)**:
     - Tự động ẩn UID 9 chữ số, tên nhân vật, mã sao, đường dẫn thư mục người dùng cục bộ (`C:\Users\<USER>\`, đường dẫn POSIX/UNC) và token xác thực.
     - **Tuyệt đối không** đính kèm khung hình game, ảnh chụp màn hình hay tệp cơ sở dữ liệu SQLite.
     - Luôn hỗ trợ xuất gói `.zip` đã ẩn danh để gửi thủ công khi ngoại tuyến.
- **Cổng kiểm tra quyền riêng tư tự động công khai:** Mọi lần chạy CI và đóng gói bản phát hành trên GitHub Actions đều bắt buộc vượt qua `tools/privacy_audit.py` (`PRIVACY_LEAKS=0`) trên cả mã nguồn và tệp `.zip` đầu ra.

---

### 5. Bản dựng Tái lập & Cách Xác minh Bản phát hành

Mọi bản Portable chính thức được đóng gói công khai trên máy chủ GitHub Actions `windows-latest` thông qua [`.github/workflows/release.yml`](.github/workflows/release.yml) kèm đầy đủ cơ chế xác minh:

1. **Đối chiếu mã băm SHA-256 (`SHA256SUMS.txt`):**
   ```powershell
   Get-FileHash .\PEP-HUD-v1.0.3-win64-latin-portable.zip -Algorithm SHA256
   Get-Content .\SHA256SUMS.txt
   ```
2. **Xác minh chứng thực nguồn dựng GitHub (Build Provenance Attestation):** Chứng minh mật mã học rằng tệp `.zip` và `SHA256SUMS.txt` được dựng nguyên bản từ kho mã nguồn công khai này trên GitHub Actions:
   ```powershell
   gh attestation verify .\PEP-HUD-v1.0.3-win64-latin-portable.zip --repo LongLeo287/PEP-HUD
   ```
3. **Chính sách Ký số Mã nguồn mở:** Xem chi tiết tại [CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md) về lộ trình ký số Authenticode qua SignPath.io / SignPath Foundation (từ `v1.1.0+`).

---

### 6. Báo cáo Lỗ hổng Bảo mật có Trách nhiệm

Nếu bạn phát hiện lỗ hổng bảo mật, lỗi rò rỉ dữ liệu ẩn danh, tệp phát hành bị chỉnh sửa trái phép hoặc lộ thông tin xác thực:

- **Kênh ưu tiên (Báo cáo riêng tư — Private Vulnerability Reporting):** Gửi báo cáo bảo mật trực tiếp qua **`Security -> Advisories -> Report a vulnerability`** ([GitHub Security Advisories](https://github.com/LongLeo287/PEP-HUD/security/advisories/new)).
- **Vui lòng không** đăng công khai lỗ hổng có thể bị khai thác, mã token hay dữ liệu cá nhân trong mục GitHub Issues công khai.
- **Thông tin nên đính kèm:** Phiên bản và bản dựng bị ảnh hưởng (`latin` / `cjk`), các bước tái hiện rõ ràng, mức độ ảnh hưởng và đề xuất khắc phục (nếu có).
- **Cam kết phản hồi:** Người duy trì (`LongLeo287`) cam kết xác nhận báo cáo bảo mật riêng tư trong vòng **48–72 giờ**, ưu tiên vá lỗi sớm, cách ly tệp phát hành bị ảnh hưởng nếu cần và công bố thông tin minh bạch sau khi khắc phục xong.
