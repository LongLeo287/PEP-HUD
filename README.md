<div align="center">

<img src="assets/branding/pep-hud-logo.png" alt="PEP HUD — Official Logo A1" width="136" />

# PEP HUD

Overlay hiển thị chỉ số, theo dõi **Đơn hàng** & nhật ký phiên chơi siêu nhẹ, an toàn 100% (không can thiệp game) cho **Petit Planet** (Windows)

<p>
  <a href="https://pep-hud.vercel.app/"><img src="https://img.shields.io/badge/pep--hud.vercel.app-E6B84C?style=for-the-badge&logo=vercel&logoColor=2E2620" alt="Trang chủ chính thức PEP HUD" /></a>
  <a href="https://github.com/LongLeo287/PEP-HUD/releases/latest"><img src="https://img.shields.io/badge/T%E1%BA%A3i%20b%E1%BA%A3n%20m%E1%BB%9Bi%20nh%E1%BA%A5t-2EA043?style=for-the-badge&logo=github&logoColor=white" alt="Tải bản mới nhất trên GitHub Releases" /></a>
  <a href="https://pep-hud.vercel.app/docs"><img src="https://img.shields.io/badge/T%C3%A0i%20li%E1%BB%87u-5C4D40?style=for-the-badge&logo=readthedocs&logoColor=FAF4DC" alt="Tài liệu hướng dẫn PEP HUD" /></a>
  <a href="README.en.md"><img src="https://img.shields.io/badge/English-2E2620?style=for-the-badge&logo=googletranslate&logoColor=E6B84C" alt="Switch to English README" /></a>
</p>

<p>
  <a href="https://github.com/LongLeo287/PEP-HUD/releases/latest"><img src="https://img.shields.io/github/v/release/LongLeo287/PEP-HUD?include_prereleases&style=flat-square&label=Release&labelColor=2E2620&color=2EA043" alt="Latest Release" /></a>
  <a href="https://github.com/LongLeo287/PEP-HUD/releases"><img src="https://img.shields.io/github/downloads/LongLeo287/PEP-HUD/total?style=flat-square&label=Downloads&labelColor=2E2620&color=3B8C6E" alt="Total Downloads" /></a>
  <a href="https://github.com/LongLeo287/PEP-HUD/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/LongLeo287/PEP-HUD/ci.yml?branch=main&style=flat-square&label=CI&labelColor=2E2620" alt="CI Status" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL--3.0-8C6D46?style=flat-square&labelColor=2E2620" alt="License AGPL-3.0" /></a>
  <a href="#download"><img src="https://img.shields.io/badge/Platform-Windows%2010%2F11-4E7A94?style=flat-square&labelColor=2E2620" alt="Platform Windows 10/11" /></a>
  <a href="#languages"><img src="https://img.shields.io/badge/Languages-15-D4A13E?style=flat-square&labelColor=2E2620" alt="15 Official Languages" /></a>
</p>

Thuần Native Windows (không Electron, không WebView2) — `~0% GPU` khi nghỉ/chờ và siêu nhẹ khi đang chơi. Chỉ quan sát khung hình hiển thị bằng **Windows Graphics Capture (WGC)** và OCR ngoại tuyến trên CPU để theo dõi câu cá, bắt sinh vật biển, bắt côn trùng, 10 nhóm thu thập, thể lực, xu, **Đơn hàng (`Orders`)** và lịch sử phiên chơi trên **15 ngôn ngữ chính thức**.

[An toàn](#safety) · [Tải xuống](#download) · [Xem trước](#preview) · [Tính năng](#features) · [Hướng dẫn](#quick-start) · [Bảo mật & Bản quyền](#code-signing)

<br />

<img src="assets/previews/pep-hud-demo.gif" alt="PEP HUD — Live Overlay, Orders Tracker & Manager Demo for Petit Planet" width="840" />

*Minh họa trực quan Overlay 3 hàng, theo dõi Đơn hàng 5 mốc, Thẻ hoạt động & cửa sổ quản lý thuần Native (100% dữ liệu mô phỏng, không chứa UID thật).*

</div>

---

<a id="safety"></a>

## Cam kết An toàn Tuyệt đối & Quyền riêng tư cục bộ

PEP HUD chỉ quan sát màn hình hiển thị, **tuyệt đối không can thiệp game** và lưu trữ hoàn toàn cục bộ để bảo vệ tài khoản cùng quyền riêng tư của bạn:

- **KHÔNG** đọc hoặc ghi bộ nhớ game, **KHÔNG** chèn DLL, **KHÔNG** hook tiến trình game.
- **KHÔNG** bắt gói tin mạng (packet sniffing) và **KHÔNG** chỉnh sửa tệp hay tài nguyên của Petit Planet.
- **KHÔNG** gửi thao tác chuột/bàn phím giả lập và **KHÔNG** tự động hóa việc chơi game.
- **100% lưu trữ cục bộ — KHÔNG telemetry, KHÔNG thu thập dữ liệu ngầm:** Toàn bộ hồ sơ, lịch sử, đơn hàng và cài đặt nằm gọn trong thư mục di động **`./data/`** ngay cạnh `PEP-HUD.exe` và **không bao giờ tự động gửi ra ngoài**. Kết nối mạng duy nhất là kiểm tra cập nhật chính thức từ GitHub Releases (hoặc khi chính bạn chủ động bấm gửi báo lỗi ẩn danh đã che mờ 2 lớp).
- Chỉ quan sát khung hình hiển thị qua **Windows Graphics Capture (WGC)** phân tầng (tương thích đầy đủ Windows 11 24H2+, Windows 11 < 24H2 và Windows 10 1903–22H2 kèm phương án dự phòng không can thiệp `PrintWindow`/`BitBlt`, hỗ trợ cả chế độ cửa sổ **`1024×768`**) và nhận diện chữ ngoại tuyến bằng mô hình PP-OCRv5 nén FP16-B trên CPU (`~0% GPU` khi nghỉ/chờ, siêu nhẹ khi chơi).
- Xem chính sách bảo mật & quy trình báo cáo lỗ hổng tại [SECURITY.md](SECURITY.md) và chính sách chữ ký số tại [CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md).

---

<a id="download"></a>

## Tải xuống & Chọn phiên bản Portable (v1.0.3)

Tải gói **Portable `.zip`** phù hợp với ngôn ngữ trong game Petit Planet tại [GitHub Releases](https://github.com/LongLeo287/PEP-HUD/releases) hoặc xem hướng dẫn trực quan tại [pep-hud.vercel.app](https://pep-hud.vercel.app). Giải nén là chạy ngay, không cần cài đặt hay quyền Quản trị viên.

| Phiên bản | Tệp phát hành v1.0.3 | Ngôn ngữ game hỗ trợ | Mô hình OCR tích hợp (PP-OCRv5 · FP16-B · Apache-2.0) |
| --- | --- | --- | --- |
| **Bản Thường (Standard — Latin)** *(Khuyên dùng cho Tiếng Việt & Tiếng Anh)* | `PEP-HUD-v1.0.3-win64-latin-portable.zip` | **9 ngôn ngữ Latin:** Tiếng Việt · English · Español · Français · Deutsch · Português · Bahasa Indonesia · Türkçe · Italiano | `ch_PP-OCRv5_det_mobile.onnx` + `latin_PP-OCRv5_rec_mobile.onnx` |
| **Bản Mở Rộng (Extended — CJK/TH/RU)** | `PEP-HUD-v1.0.3-win64-cjk-portable.zip` | **6 ngôn ngữ:** 简体中文 · 繁體中文 · 日本語 · 한국어 · ภาษาไทย · Русский | `ch_PP-OCRv5_det_mobile.onnx` + bộ nhận diện `ch`, `korean`, `eslav`, `th` |

### Kiểm tra toàn vẹn tệp bằng `SHA256SUMS.txt` (PowerShell)

```powershell
# Đối chiếu mã SHA-256 của tệp ZIP đã tải với tệp SHA256SUMS.txt trên GitHub Releases
Get-FileHash .\PEP-HUD-v1.0.3-win64-latin-portable.zip -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

> **Lưu trữ di động 100% (`./data/`):** Toàn bộ lịch sử phiên, hồ sơ UID, đơn hàng và cài đặt được lưu gọn trong **`./data/`** ngay cạnh `PEP-HUD.exe` (không ghi rác vào `%LOCALAPPDATA%`). Khi cập nhật 1-Click lên bản mới, thư mục `./data/` luôn được giữ nguyên. Bạn có thể đổi vị trí thư mục dữ liệu bất kỳ lúc nào trong **Cài đặt → Thư mục dữ liệu**.

---

<a id="preview"></a>

## Xem trước giao diện

*Ảnh minh họa bên dưới được kết xuất trực tiếp từ bộ dựng hình thật của PEP HUD bằng dữ liệu mô phỏng và bộ font mở đóng gói sẵn — tuyệt đối không chứa UID thật hay thông tin cá nhân.*

<details open>
<summary>🌙 Giao diện tổng quan — Chế độ Tối (Cozy Dark)</summary>

![PEP HUD — Giao diện tổng quan chế độ Tối](assets/previews/combined-dark.png)

</details>

<details>
<summary>☀️ Giao diện tổng quan — Chế độ Sáng (Cozy Light)</summary>

![PEP HUD — Giao diện tổng quan chế độ Sáng](assets/previews/combined-light.png)

</details>

<details open>
<summary>📦 Mới ở v1.0.3: Orders Overlay (Tối giản mặc định & Điều khiển khi Alt+Hover)</summary>

![PEP HUD — Orders Overlay v1.0.3](assets/previews/orders-dark.png)

</details>

<details>
<summary>📊 Thanh trạng thái 3 hàng (Status Bar)</summary>

![PEP HUD — Thanh trạng thái 3 hàng](assets/previews/status-dark.png)

</details>

<details>
<summary>✨ Thẻ hoạt động phẩm chất Vàng (Activity Overlay)</summary>

![PEP HUD — Thẻ hoạt động phẩm chất Vàng](assets/previews/activity-dark.png)

</details>

---

<a id="features"></a>

## Tính năng nổi bật & Điểm mới trong v1.0.3

- 📊 **Thanh trạng thái 3 hàng linh hoạt (Status Bar)**:
  - **Hàng 1**: Đồng hồ thời gian thực, thời gian chơi thuần của phiên, thể lực hiện tại & tổng thể lực đã dùng trong ngày (`<1ms`), tổng xu kiếm được.
  - **Hàng 2**: Bộ đếm **Cá → Sinh vật biển → Côn trùng** kèm tách riêng biểu tượng phẩm chất **Tím** & **Vàng**.
  - **Hàng 3**: **10 nhóm thu thập** bật/tắt tùy ý (**Gỗ**, **Nhựa cây**, **Quặng**, **Trái cây**, **Hoa**, **Vỏ sò**, **San hô**, **Nấm**, **Cỏ dại**, **Cây trồng**), tự xuống dòng cân bằng 2 hàng khi có `>5` nhóm, hỗ trợ **Trồng Trọt Chính Xác (công cụ 1/2/3)** chỉ giữ Hàng 1 mượt mà, **Tự ẩn tổng (Master Auto-Hide)** và nút bật/tắt **Hiệu ứng chuyển động**.
  - **Dock Tốc độ / Mục tiêu (`Alt+Click`)**: Tùy chọn bấm giờ tốc độ farm (`giây/con`) cho Cá / Sinh vật biển / Côn trùng và thanh Mục tiêu phiên — thao tác `Alt+Click` an toàn với UIPI (tự thu gọn ngay khi thả `Alt`), không cướp focus game.
- 🎴 **Thẻ hoạt động (Activity Overlay)**:
  - Đọc cụm **2-slot banner bên trái** của game và hiển thị dải ribbon thuôn nhọn theo phẩm chất (**Trắng / Tím / Vàng**) kèm môi trường sống, khu vực độc quyền, mùa, thời gian/thời tiết và icon màu sắc nét từ game.
  - Tự gộp **tóm tắt chuỗi nhặt nhanh 1–3 banner (`×N`)**, **lọc fail-closed banner khách ghé thăm**, **tự ẩn sau 30 giây**, kèm **sao lưu nhận diện bằng icon độ tin cậy cao** và **tái OCR có giới hạn cho hàng đợi tồn đọng** để không bỏ sót hay đếm trùng khi nhặt liên tục.
- 📦 **Quản lý Đơn hàng (`Đơn hàng`) — MỚI ở v1.0.3**:
  - **Tab `Đơn hàng` 3 mục gọn gàng trên ManagerWindow (`Đang làm | Hàng đợi | Lịch sử`)**: Hộp thoại **`+ Thêm đơn`** tách biệt dễ thao tác, quản lý **`Người nhận`**, nút **`✓ Hoàn thành`** 1-click, thẻ **Đơn đang làm (Active Hero)** rõ ràng, chuyển đổi nhiều đơn tạm dừng, mục tiêu độc lập cho **Cá / Sinh vật biển / Côn trùng**, **tuyệt đối không cộng dồn tràn sang khách kế tiếp (no-carryover)**, sửa mục tiêu giữa chừng vẫn giữ nguyên tiến độ đã farm, và hỗ trợ **tạm dừng / tiếp tục qua nhiều ngày** vượt mốc reset server `06:00`.
  - **Orders Overlay độc lập tối giản (Đầy đủ & Thu gọn) — 100% chuyển đơn thủ công**: Neo gọn bên phải (dưới menu góc trên-phải và phía trên Activity Overlay) với thanh tiến độ **5 mốc màu**, **không tự ý nhảy sang đơn kế tiếp** để bạn chủ động hoàn tất, giữ **`Alt+Hover`** mở điều khiển nhanh (có xác nhận nội tuyến **3 giây** cho Đặt lại / Hủy), hỗ trợ **`Alt+Drag`** di chuyển vị trí và **tự ẩn khi vào hội thoại NPC, cutscene hoặc menu**.
- 🖥️ **ManagerWindow mượt không nhấp nháy, Cảnh báo phiên bản mới & Cài đặt 3 tab ghim cố định**:
  - Cập nhật giao diện **tại chỗ không nhấp nháy (zero-flicker)**, thanh 3 tab ghim cố định (**Chung | Thanh trạng thái | Noti & Đơn hàng**), hộp thoại xác nhận đồng bộ Dark/Light (**`CozyConfirmDialog`**), thanh kéo chia tỷ lệ trong **Lịch sử phiên**, thông báo thu nhỏ vào khay hệ thống chuẩn Windows, banner **`Cập nhật`** & **`Giới thiệu`** thiết kế lại với biểu tượng **GitHub / Releases / Báo lỗi**, tìm kiếm cài đặt không dấu toàn văn và sao lưu/khôi phục JSON cài đặt sạch thông tin cá nhân.
  - **Cảnh báo phiên bản mới chủ động & tinh tế**: Tự động hiện **popup phiên bản mới** thân thiện khi có bản phát hành trên GitHub, bật **chấm đỏ trên biểu tượng Khay hệ thống & thanh bên/Cài đặt**, kèm **thông báo Windows (balloon)** đúng 1 lần không làm phiền khi đang chơi game.
  - **Trình hướng dẫn lần đầu (First-Run Onboarding)**: Chọn ngôn ngữ có **quốc kỳ trực quan**, bật tùy chọn **`Tự động bật khi mở game`** và tạo lối tắt Desktop (không cần quyền Quản trị viên).
  - **Dọn dẹp cục bộ an toàn (Safe Local Cleanup)**: Mặc định *Không tự xóa*, chỉ dọn theo danh sách trắng (cache/temp/log/lịch sử hết hạn 7/15/30 ngày) trong `./data/` và luôn yêu cầu xác nhận rõ ràng.
  - **Cập nhật 1-Click an toàn**: Tải theo luồng có thanh tiến trình trực tiếp, bắt buộc đối chiếu `SHA256SUMS.txt` trước khi áp dụng và luôn giữ nguyên `./data/`.
- 🛡️ **Chế độ Streamer thống nhất (`WDA_NONE` mặc định), Tương thích Win10/11 & Cửa sổ `1024×768`**:
  - Mặc định **TẮT** (`WDA_NONE`) để OBS Display Capture, quay màn hình và chụp ảnh Windows (`Win+Shift+S`) hiển thị PEP HUD bình thường; khi **BẬT** kích hoạt **`WDA_EXCLUDEFROMCAPTURE`** ẩn cửa sổ PEP HUD, che UID bằng lớp phủ **`UID: ••••••••`**, đồng thời ẩn tên/UID `Người nhận` trong cả tab Đơn hàng và Orders Overlay.
  - Hỗ trợ trọn vẹn **Windows 10 / Windows 11 < 24H2** nhờ cơ chế WGC phân tầng + dự phòng `PrintWindow`/`BitBlt`, đồng thời hỗ trợ chuẩn khung cửa sổ **`1024×768`** (Windowed).
  - Tự nhận diện nhiều UID an toàn không can thiệp game với **vòng đời phiên 3 cơ chế** (tự tách mốc reset `06:00` theo máy chủ, tự bảo toàn & nối tiếp khi sập game/mất mạng, lưu ngay khi thoát game hoặc bấm Dừng Overlay).
- 🧱 **Sổ cái sự kiện chống sập, Tự chẩn đoán lỗi thầm lặng & Báo lỗi 1-Click ẩn danh**:
  - Kiến trúc **SQLite Event Ledger** chuẩn hóa kèm hàng đợi **FIFO Outbox replay** và phục hồi nguyên tử **`.bak`** cho kho lưu trữ, giúp không mất hay trùng sự kiện ngay cả khi tắt nóng đột ngột; kết hợp tự phục hồi WGC cho Windows 10 & Windows 11.
  - **Báo lỗi 1-Click ẩn danh + Ảnh chụp sức khỏe hệ thống (Health Snapshot)**: Gửi trực tiếp ngay trong ứng dụng không cần tài khoản GitHub, tự đính kèm **Health Snapshot** không PII và các **mã lỗi thầm lặng** (`[CAPTURE_NO_FRAMES_10S]`, `[UID_STUCK_15S]`, `[CAPTURE_FALLBACK_GDI]`) giúp khoanh vùng lỗi cực nhanh (tự che mờ 2 lớp UID, tên người chơi, mã sao, đường dẫn máy và token; không bao giờ đính kèm ảnh chụp màn hình hay tệp SQLite), kèm dự phòng **xuất gói `.zip` đã ẩn danh ngoại tuyến**.
- 🌍 **Danh mục ngoại tuyến 15 ngôn ngữ, Tự nhận diện `[E] Ba Lô / Backpack` 1 lần & Font mở**:
  - Khắc phục triệt để lỗi hiển thị **15 ngôn ngữ (Issue #3)** kết hợp **tự nhận diện ngôn ngữ game 1 lần duy nhất (1-shot)** từ gợi ý **`[E] Ba Lô / Backpack`** rồi tự đồng bộ giao diện tức thì không cần khởi động lại Overlay.
  - Đồng bộ **3.175 vật phẩm & sinh vật hoạt động** (`42.285` bản dịch trên **15 ngôn ngữ chính thức**), **2.474 icon màu 64×64 thật từ game**, và đóng gói sẵn bộ font mở **Be Vietnam Pro** & **Noto Sans / Noto Sans CJK** (`SIL OFL 1.1`), tuyệt đối không lấy font từ thư mục game.

<a id="languages"></a>

<details>
<summary>🌐 Xem danh sách đầy đủ 15 ngôn ngữ hỗ trợ</summary>

| Mã | Ngôn ngữ | Phiên bản Portable | Ghi chú danh mục & giao diện |
| --- | --- | --- | --- |
| `vi` | Tiếng Việt | Bản Thường (Latin) | Giao diện & danh mục đầy đủ 100% |
| `en` | English | Bản Thường (Latin) | Giao diện & danh mục đầy đủ 100% |
| `es` | Español | Bản Thường (Latin) | Đầy đủ UI + danh mục đồng bộ (dự phòng `en` chuẩn cho 21 mục thu thập bổ sung) |
| `id` | Bahasa Indonesia | Bản Thường (Latin) | Đầy đủ UI + danh mục đồng bộ (dự phòng `en` chuẩn cho 21 mục thu thập bổ sung) |
| `fr` | Français | Bản Thường (Latin) | Đầy đủ UI + danh mục đồng bộ (dự phòng `en` chuẩn cho 21 mục thu thập bổ sung) |
| `de` | Deutsch | Bản Thường (Latin) | Đầy đủ UI + danh mục đồng bộ (dự phòng `en` chuẩn cho 21 mục thu thập bổ sung) |
| `pt` | Português | Bản Thường (Latin) | Đầy đủ UI + danh mục đồng bộ (dự phòng `en` chuẩn cho 21 mục thu thập bổ sung) |
| `tr` | Türkçe | Bản Thường (Latin) | Đầy đủ UI + danh mục đồng bộ (dự phòng `en` chuẩn cho 21 mục thu thập bổ sung) |
| `it` | Italiano | Bản Thường (Latin) | Đầy đủ UI + danh mục đồng bộ (dự phòng `en` chuẩn cho 21 mục thu thập bổ sung) |
| `zh-CN` | 简体中文 | Bản Mở Rộng (CJK/TH/RU) | Đầy đủ UI + danh mục đồng bộ + bộ nhận diện `ch` |
| `zh-TW` | 繁體中文 | Bản Mở Rộng (CJK/TH/RU) | Đầy đủ UI + danh mục đồng bộ + bộ nhận diện `ch` |
| `ja` | 日本語 | Bản Mở Rộng (CJK/TH/RU) | Đầy đủ UI + danh mục đồng bộ + bộ nhận diện `ch` |
| `ko` | 한국어 | Bản Mở Rộng (CJK/TH/RU) | Đầy đủ UI + danh mục đồng bộ + bộ nhận diện `korean` |
| `ru` | Русский | Bản Mở Rộng (CJK/TH/RU) | Đầy đủ UI + danh mục đồng bộ + bộ nhận diện `eslav` |
| `th` | ภาษาไทย | Bản Mở Rộng (CJK/TH/RU) | Đầy đủ UI + danh mục đồng bộ + bộ nhận diện `th` |

</details>

---

<a id="quick-start"></a>

## Hướng dẫn nhanh

1. Tải `PEP-HUD-v1.0.3-win64-latin-portable.zip` *(hoặc bản `-cjk-portable.zip`)* tại [GitHub Releases](https://github.com/LongLeo287/PEP-HUD/releases).
2. Giải nén vào một thư mục có quyền ghi (ví dụ: `D:\Games\PEP-HUD\`).
3. Mở **`PEP-HUD.exe`** — trình hướng dẫn lần đầu giúp bạn chọn ngôn ngữ và tạo lối tắt Desktop (tùy chọn), sau đó mở Cửa sổ Quản lý & Khay hệ thống.
4. Nhấn **Bắt đầu Overlay** (hoặc bật tự động chạy cùng game trong **Cài đặt → HUD & Overlay**), rồi vào chơi **Petit Planet** như bình thường.

> Đóng Cửa sổ Quản lý sẽ thu gọn ứng dụng xuống Khay hệ thống mà **không** làm gián đoạn Overlay hay bộ đếm phiên đang chạy.

<details>
<summary>⌨️ Tham số dòng lệnh nâng cao (tùy chọn)</summary>

```powershell
.\PEP-HUD.exe --version       # Xem phiên bản & gói ngôn ngữ (latin / cjk)
.\PEP-HUD.exe --self-check    # Kiểm tra danh mục ngoại tuyến, mô hình OCR, font & ./data/
.\PEP-HUD.exe --minimized     # Khởi động thu gọn xuống Khay hệ thống
```

</details>

---

<a id="code-signing"></a>

## Chữ ký số, Build Provenance & Chính sách Bảo mật

Free code signing provided by SignPath.io, certificate by SignPath Foundation.

- **Quy trình biên dịch công khai (GitHub Actions CI/Release + Build Provenance Attestation):** Mọi bản phát hành Portable đều được biên dịch công khai, tái lập được trên GitHub Actions trực tiếp từ mã nguồn mở này kèm **GitHub Build Provenance Attestation** và tệp **`SHA256SUMS.txt`** để người dùng đối chiếu nguồn gốc & toàn vẹn.
- **Lộ trình ký số minh bạch:** Chữ ký số Authenticode tự động qua **SignPath.io** được kích hoạt cho các bản phát hành chính thức từ **`v1.1.0`** trở đi. Các bản **`v1.0.x`** phát hành kèm **`SHA256SUMS.txt`** và chữ ký chứng thực nguồn build trên GitHub Actions.
- **Chính sách & Bảo mật:** Xem đầy đủ phạm vi ký số và quy trình phê duyệt tại [CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md), cùng cam kết quyền riêng tư cục bộ và báo cáo bảo mật tại [SECURITY.md](SECURITY.md).

---

<a id="support"></a>

## Ủng hộ dự án

PEP HUD hoàn toàn **100% miễn phí & mã nguồn mở (`AGPL-3.0`)** — không quảng cáo, không khóa tính năng. Nếu công cụ giúp hành trình khám phá Petit Planet của bạn nhẹ nhàng hơn, bạn có thể tặng dự án một [⭐ Star trên GitHub](https://github.com/LongLeo287/PEP-HUD) hoặc ủng hộ hoàn toàn **tự nguyện** qua mã QR bên dưới:

<div align="center">
  <table>
    <tr>
      <td align="center"><strong>MB Bank (VietQR)</strong><br /><img src="assets/branding/donate-mb-bank-qr.png" alt="MB Bank Support QR" width="210" /></td>
      <td align="center"><strong>MoMo (VietQR)</strong><br /><img src="assets/branding/donate-momo-qr.png" alt="MoMo Support QR" width="210" /></td>
    </tr>
  </table>
</div>

---

## Cảm ơn (Acknowledgements)

- **[Gameta](https://gameta.gg/petit-planet/)**: Nguồn dữ liệu cộng đồng 15 ngôn ngữ và bộ icon cho danh mục ngoại tuyến.
- **[MaaPetit](https://github.com/architect9331/MaaPetit)**: Nguồn cảm hứng lớn về trải nghiệm người dùng và công cụ cộng đồng cho Petit Planet.
- **[MaaFramework](https://github.com/MaaXYZ/MaaFramework)**: Cảm hứng từ hệ sinh thái mã nguồn mở cộng đồng.
- **[PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)**: Bộ mô hình nhận diện văn bản PP-OCRv5 mã nguồn mở (`Apache-2.0`, phân phối ONNX qua [RapidOCR](https://github.com/RapidAI/RapidOCR)).

---

## Người đóng góp (Contributors)

Cảm ơn tất cả các bạn đã đóng góp mã nguồn, báo lỗi và góp ý hoàn thiện PEP HUD!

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

## Tự build từ mã nguồn (Dành cho nhà phát triển)

Yêu cầu **Windows 10/11 (x64)** và **Python 3.11+**:

```powershell
# 1. Tạo môi trường ảo cục bộ, cài thư viện & tải mô hình PP-OCRv5 đã xác thực SHA-256
.\setup_ocr.ps1 -IncludeCjk

# 2. Chạy cổng kiểm tra quyền riêng tư, danh mục ngoại tuyến & kiểm thử phát hành
.\verify_release.ps1

# 3. Đóng gói 2 bản Portable ZIP (Thường & Mở Rộng) kèm SHA256SUMS.txt
.\tools\build_portable.ps1 -Edition latin
.\tools\build_portable.ps1 -Edition cjk
.\tools\build_portable.ps1 -WriteChecksumsOnly
```

---

<a id="license"></a>

## Bản quyền, Thành phần bên thứ ba & DMCA

- **Tác giả:** **LongLeo** ([https://github.com/LongLeo287/PEP-HUD](https://github.com/LongLeo287/PEP-HUD))
- **Trang chủ:** [https://pep-hud.vercel.app](https://pep-hud.vercel.app)
- **Giấy phép mã nguồn:** [GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`)](LICENSE)
- **Thông báo bên thứ ba:** Xem chi tiết giấy phép của các thư viện, mô hình OCR (`Apache-2.0`) và bộ font mở (`SIL OFL 1.1`) tại [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- **Tuyên bố miễn trừ & DMCA:** PEP HUD là dự án cộng đồng phi thương mại, độc lập và **không** liên kết, **không** được xác nhận hay tài trợ bởi HoYoverse / Cognosphere. *Petit Planet* cùng toàn bộ nhãn hiệu và tài nguyên gốc thuộc quyền sở hữu của chủ sở hữu tương ứng. Nếu bạn là chủ sở hữu bản quyền và muốn yêu cầu gỡ bỏ bất kỳ tài nguyên tham chiếu nào, vui lòng mở [GitHub Issue](https://github.com/LongLeo287/PEP-HUD/issues) để tác giả xử lý và gỡ bỏ kịp thời.
