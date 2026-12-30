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

[An toàn](#safety) · [Tải xuống](#download) · [Xem trước](#preview) · [Tính năng v1.0.6](#features) · [Hướng dẫn](#quick-start) · [Bảo mật & Quyền riêng tư](PRIVACY.md) · [Chữ ký số & Bản quyền](#code-signing)

<br />

<img src="assets/previews/pep-hud-demo.gif" alt="PEP HUD — Live Overlay, Orders Tracker & Manager Demo for Petit Planet" width="840" />

*Ảnh/GIF dựng trực tiếp từ bộ render Overlay & cửa sổ quản lý thật của PEP HUD với dữ liệu mẫu (không chứa UID thật).*

</div>

---

<a id="safety"></a>

## Cam kết An toàn Tuyệt đối & Quyền riêng tư cục bộ

PEP HUD chỉ quan sát màn hình hiển thị, **tuyệt đối không can thiệp game** và lưu trữ hoàn toàn cục bộ để bảo vệ tài khoản cùng quyền riêng tư của bạn:

- **KHÔNG** đọc hoặc ghi bộ nhớ game, **KHÔNG** chèn DLL, **KHÔNG** hook tiến trình game.
- **KHÔNG** bắt gói tin mạng (packet sniffing) và **KHÔNG** chỉnh sửa tệp hay tài nguyên của Petit Planet.
- **KHÔNG** gửi thao tác chuột/bàn phím giả lập và **KHÔNG** tự động hóa việc chơi game.
- **100% lưu trữ cục bộ — KHÔNG telemetry, KHÔNG thu thập dữ liệu ngầm:** Toàn bộ hồ sơ, lịch sử, đơn hàng, cài đặt và gói ngôn ngữ đã tải nằm gọn trong thư mục di động **`./data/`** ngay cạnh `PEP-HUD.exe` và **không bao giờ tự động gửi ra ngoài**. Kết nối mạng duy nhất là kiểm tra cập nhật chính thức, tải gói ngôn ngữ theo yêu cầu có kiểm tra SHA-256 từ GitHub Releases (hoặc khi chính bạn chủ động bấm gửi báo lỗi ẩn danh đã che mờ 2 lớp).
- Chỉ quan sát khung hình hiển thị qua **Windows Graphics Capture (WGC)** phân tầng (tương thích đầy đủ Windows 11 24H2+, Windows 11 < 24H2 và Windows 10 1903–22H2 kèm phương án dự phòng không can thiệp `PrintWindow`/`BitBlt`, hỗ trợ cả chế độ cửa sổ **`1024×768`**) và nhận diện chữ ngoại tuyến bằng mô hình PP-OCRv5 nén FP16-B trên CPU (`~0% GPU` khi nghỉ/chờ, siêu nhẹ khi chơi).
- Xem chính sách quyền riêng tư minh bạch tại [PRIVACY.md](PRIVACY.md), chính sách bảo mật & quy trình báo cáo lỗ hổng tại [SECURITY.md](SECURITY.md) và chính sách chữ ký số tại [CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md).

---

<a id="download"></a>

## Tải xuống (v1.0.6 — Bản Cài Đặt & Bản Portable)

Từ **v1.0.4**, PEP HUD hợp nhất toàn bộ ngôn ngữ thành một nền tảng duy nhất (tích hợp sẵn **Tiếng Việt** & **English**, tải thêm 13 ngôn ngữ ngay trong ứng dụng) và phát hành song song **2 định dạng** tại [GitHub Releases](https://github.com/LongLeo287/PEP-HUD/releases) — cả hai đều **không cần quyền Quản trị viên (UAC)**:

| Thành phần | Tệp phát hành v1.0.6 | Phù hợp với & Tính năng |
| --- | --- | --- |
| **Trình cài đặt chính thức (Khuyên dùng)** | `PEP-HUD-v1.0.6-win64-Setup.exe` | Bộ cài chuẩn **Inno Setup 6 (nén LZMA2 siêu gọn)** hỗ trợ Tiếng Việt & English, tự chọn ổ đĩa dữ liệu trống (hoặc tùy chọn thư mục bất kỳ), tạo lối tắt Desktop/Start Menu, tùy chọn tự mở Overlay cùng game và **hỗ trợ chép dữ liệu từ bản Portable cũ** an toàn |
| **Gói Portable hợp nhất (Không cần cài đặt)** | `PEP-HUD-v1.0.6-win64-portable.zip` | Giải nén là chạy ngay; tích hợp sẵn **Tiếng Việt (`vi`)** & **English (`en`)** ngoại tuyến (`ch_PP-OCRv5_det_mobile.onnx`, `latin_PP-OCRv5_rec_mobile.onnx`, font mở `Be Vietnam Pro`, danh mục 15 ngôn ngữ) |
| **13 Gói ngôn ngữ & Dữ liệu OTA** *(tự tải & cập nhật ngầm trong ứng dụng)* | `PEP-HUD-langpack-*-v1.0.6.zip` + `PEP-HUD-catalog-v1.0.6.zip` + `lang-packs-manifest.json` | Tải từng ngôn ngữ còn lại trực tiếp từ **Trình hướng dẫn lần đầu** hoặc **Cài đặt → Quản lý gói ngôn ngữ** vào **`./data/lang_packs/`** với xác thực **SHA-256** nghiêm ngặt; tự động cập nhật ngầm gói đã cài và cơ sở dữ liệu game (`./data/catalog/`) không cần cài lại ứng dụng |

### Kiểm tra toàn vẹn tệp bằng `SHA256SUMS.txt` (PowerShell)

```powershell
# Đối chiếu mã SHA-256 của tệp Setup.exe hoặc Portable ZIP với tệp SHA256SUMS.txt trên GitHub Releases
Get-FileHash .\PEP-HUD-v1.0.6-win64-Setup.exe -Algorithm SHA256
Get-FileHash .\PEP-HUD-v1.0.6-win64-portable.zip -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

> **Lưu trữ di động 100% (`./data/`) & Nâng cấp tự động từ v1.0.3:** Toàn bộ lịch sử phiên, hồ sơ UID, đơn hàng, cài đặt và gói ngôn ngữ (**`./data/lang_packs/`**) được lưu gọn trong **`./data/`** ngay cạnh `PEP-HUD.exe` (không ghi rác vào `%LOCALAPPDATA%`). Khi cập nhật từ **v1.0.3** (cả bản Latin lẫn CJK) lên **v1.0.4**, PEP HUD tự động di chuyển ngôn ngữ đang dùng sang `./data/lang_packs/` hoặc khôi phục nền tự động mà không mất dữ liệu. Bạn có thể đổi vị trí thư mục dữ liệu bất kỳ lúc nào trong **Cài đặt → Thư mục dữ liệu**.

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

## Tính năng nổi bật & Điểm mới trong v1.0.6

- 🔄 **Cập nhật ngầm OTA cho Gói ngôn ngữ & Cơ sở dữ liệu game — MỚI ở v1.0.6**:
  - Giữ gọn ứng dụng chính (chỉ tích hợp `vi` & `en`), đồng thời âm thầm kiểm tra ETag (`304 Not Modified`) và tự cập nhật ngầm các gói ngôn ngữ đã cài cùng cơ sở dữ liệu sinh vật/vật phẩm (`./data/catalog/catalog.sqlite3`) ngay khi có bản dịch hoặc sự kiện mới — không cần cài lại PEP HUD, kiểm tra SHA-256 + `PRAGMA quick_check` nghiêm ngặt và tự áp dụng nóng vào Overlay đang chạy.
- 🌐 **Bản địa hóa đầy đủ 15 ngôn ngữ, Tự nhận diện ngôn ngữ game & Sửa lỗi font tiếng Thái**:
  - Hoàn thiện **100% bản dịch 15 ngôn ngữ chính thức** theo đúng thuật ngữ gốc của Petit Planet trên toàn bộ Cửa sổ Quản lý, tab Đơn hàng, Cài đặt, Popups, Khay hệ thống và cả 3 Overlay (sửa 4.830 chuỗi thiếu dịch & làm mới `StringVar` tức thì không cần khởi động lại).
  - Bổ sung cơ chế fallback font PIL O(1) sang `Be Vietnam Pro` cho ký tự số/ASCII trên font `Noto Sans Thai`, loại bỏ hoàn toàn ô vuông thiếu glyph trên Overlay tiếng Thái (0 lỗi glyph trên cả 15/15 ngôn ngữ).
  - Sửa triệt để **tự động nhận diện ngôn ngữ game 1 lượt (`[E]`) & nạp nóng OCR** trên toàn bộ 7 bộ đọc OCR, hỗ trợ chuyển đổi 2 chiều giữa Latin và Thái/CJK/Hàn/Nga ngay khi đổi ngôn ngữ trong game.
- 🌐 **Gói Portable hợp nhất & Trình quản lý gói ngôn ngữ tải theo nhu cầu**:
  - **Một gói tải duy nhất (`PEP-HUD-v1.0.6-win64-portable.zip`)**: Tích hợp sẵn **Tiếng Việt** & **English** chạy ngoại tuyến 100%, giúp bản cài cơ bản gọn nhẹ cho đa số người chơi.
  - **13 gói ngôn ngữ tải theo nhu cầu có xác thực SHA-256 & Tự thử lại bền bỉ**: Tải theo luồng HTTPS trực tiếp vào **`./data/lang_packs/`** với **tự thử lại tối đa 3 lần** (`1s → 2s → 4s`), hỗ trợ **tiếp tục tải HTTP `Range` (206)**, hiển thị **tốc độ `MB/s` & thời gian còn lại (ETA)**, đối chiếu mã **SHA-256** nghiêm ngặt, hoàn tác sạch nếu hủy/lỗi mạng và chia sẻ đếm tham chiếu các gói OCR/font dùng chung (`CJK`, `KO`).
  - **Tự gợi ý tải gói theo ngôn ngữ game & Dropdown trực quan**: Khi 1-shot phát hiện game đang chạy một ngôn ngữ chưa cài gói, PEP HUD hiện **thanh gợi ý tải 1 chạm** gọn gàng trong cửa sổ Quản lý (hoặc 1 thông báo khay nhẹ nhàng không làm phiền), tải xong tự chuyển `Ngôn ngữ game` và áp dụng nóng OCR/font; Onboarding & Cài đặt hiển thị ngôn ngữ chưa tải dạng làm mờ kèm thanh tiến trình trực tiếp.
  - **Quản lý gói ngôn ngữ & Nâng cấp tự động từ v1.0.3**: Xem dung lượng `./data/lang_packs/`, cài/gỡ an toàn (bảo vệ `vi`/`en` và ngôn ngữ đang dùng), đồng thời tự di chuyển tài nguyên cũ từ v1.0.3 Latin & CJK sang `./data/lang_packs/`.
- ⌨️ **Phím tắt toàn cục tùy chỉnh (`Win32 RegisterHotKey`) — MỚI ở v1.0.4**:
  - Sử dụng thuần chuẩn Windows **`RegisterHotKey` / `UnregisterHotKey`** (tuyệt đối không hook bàn phím hay chèn thao tác game) với 3 thao tác mặc định: **`Ctrl+Shift+H`** (Ẩn/Hiện nhanh toàn bộ Overlay không dừng phiên), **`Ctrl+Shift+S`** (Bật/Tắt nhanh Chế độ Streamer), và **`Ctrl+Shift+R`** (Quét lại UID & Ngôn ngữ game 1 lượt).
  - Tùy chỉnh, hủy gán (`×`) hoặc **Khôi phục mặc định** ngay trong **Cài đặt → HUD & Overlay → Phím tắt**, tự chặn phím đơn (`WASD`/`E`...) để bảo vệ thao tác game và cảnh báo trùng lặp / xung đột phím với ứng dụng khác.
- 💾 **Sao lưu tự động `data/` & Sao lưu/Khôi phục 1-Click — MỚI ở v1.0.4**:
  - Tự động sao lưu an toàn bằng **`sqlite3.Connection.backup()`** trước khi cập nhật ứng dụng hoặc nâng cấp lược đồ dữ liệu (giữ **3 bản mới nhất** trong `./data/backups/`).
  - Nút **Sao lưu ngay** (`.zip` cục bộ gồm SQLite phiên, hồ sơ, đơn hàng và cài đặt — không gồm log/cache) và **Khôi phục sao lưu** (kiểm tra `PRAGMA integrity_check` & tự tạo bản sao lưu an toàn trước khi khôi phục) ngay trong **Cài đặt → Hệ thống & Dữ liệu**.
- 🎛️ **Cấu hình HUD nhanh 1-Click & Âm báo hoàn thành Đơn hàng — MỚI ở v1.0.4**:
  - **4 Preset HUD 1-Click** ngay đầu **Cài đặt → HUD & Overlay** (**`Đầy đủ`** · **`Tối giản`** · **`Cày đơn`** · **`Livestream`**) kèm nhãn **`Tùy chỉnh`** tự nhận diện khi bạn chỉnh tay từng mục; áp dụng nóng lập tức không cần khởi động lại.
  - **Âm báo nhẹ khi Đơn hàng đạt 100%** (tổng hợp thuần Python, không tệp âm thanh bản quyền) với 3 kiểu chuông êm tai (**Chuông mật ong**, **Hợp âm ấm**, **Nhịp nhẹ**), chỉnh âm lượng (`25%`–`100%`) và nút **Nghe thử** trong **Cài đặt → HUD & Overlay → Noti & Đơn hàng**.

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

| Mã | Ngôn ngữ | Cài đặt / Gói ngôn ngữ | Ghi chú danh mục, OCR & font |
| --- | --- | --- | --- |
| `vi` | Tiếng Việt | **Tích hợp sẵn** | Giao diện, danh mục, `latin` OCR & `Be Vietnam Pro` sẵn sàng ngoại tuyến |
| `en` | English | **Tích hợp sẵn** | Giao diện, danh mục, `latin` OCR & `Be Vietnam Pro` sẵn sàng ngoại tuyến |
| `es` | Español | Tải theo nhu cầu (`./data/lang_packs/`) | Gói giao diện nhẹ + dùng chung `latin` OCR & `Be Vietnam Pro` |
| `id` | Bahasa Indonesia | Tải theo nhu cầu (`./data/lang_packs/`) | Gói giao diện nhẹ + dùng chung `latin` OCR & `Be Vietnam Pro` |
| `fr` | Français | Tải theo nhu cầu (`./data/lang_packs/`) | Gói giao diện nhẹ + dùng chung `latin` OCR & `Be Vietnam Pro` |
| `de` | Deutsch | Tải theo nhu cầu (`./data/lang_packs/`) | Gói giao diện nhẹ + dùng chung `latin` OCR & `Be Vietnam Pro` |
| `pt` | Português | Tải theo nhu cầu (`./data/lang_packs/`) | Gói giao diện nhẹ + dùng chung `latin` OCR & `Be Vietnam Pro` |
| `tr` | Türkçe | Tải theo nhu cầu (`./data/lang_packs/`) | Gói giao diện nhẹ + dùng chung `latin` OCR & `Be Vietnam Pro` |
| `it` | Italiano | Tải theo nhu cầu (`./data/lang_packs/`) | Gói giao diện nhẹ + dùng chung `latin` OCR & `Be Vietnam Pro` |
| `zh-CN` | 简体中文 | Tải theo nhu cầu (`./data/lang_packs/`) | Tự tải gói giao diện + dùng chung `cjk-ocr` (`ch`) & `cjk-font` (`Noto Sans CJK`) |
| `zh-TW` | 繁體中文 | Tải theo nhu cầu (`./data/lang_packs/`) | Tự tải gói giao diện + dùng chung `cjk-ocr` (`ch`) & `cjk-font` (`Noto Sans CJK`) |
| `ja` | 日本語 | Tải theo nhu cầu (`./data/lang_packs/`) | Tự tải gói giao diện + dùng chung `cjk-ocr` (`ch`) & `cjk-font` (`Noto Sans CJK`) |
| `ko` | 한국어 | Tải theo nhu cầu (`./data/lang_packs/`) | Tự tải gói giao diện + `ko-ocr` (`korean`) & dùng chung `cjk-font` |
| `ru` | Русский | Tải theo nhu cầu (`./data/lang_packs/`) | Gói đầy đủ gồm giao diện, `eslav` OCR & `Noto Sans` |
| `th` | ภาษาไทย | Tải theo nhu cầu (`./data/lang_packs/`) | Gói đầy đủ gồm giao diện, `th` OCR & `Noto Sans Thai` |

</details>

---

<a id="quick-start"></a>

## Hướng dẫn nhanh

1. Tải **`PEP-HUD-v1.0.6-win64-Setup.exe`** *(khuyên dùng — bấm cài đặt không cần quyền Quản trị viên, có bước tùy chọn chép dữ liệu từ bản Portable cũ)* hoặc tải **`PEP-HUD-v1.0.6-win64-portable.zip`** rồi giải nén vào một thư mục có quyền ghi tại [GitHub Releases](https://github.com/LongLeo287/PEP-HUD/releases).
2. Mở **`PEP-HUD.exe`** — trình hướng dẫn lần đầu giúp bạn chọn ngôn ngữ (có sẵn Tiếng Việt & English, hoặc tải nhanh 1 trong 13 gói ngôn ngữ khác ngay trong danh sách) và tạo lối tắt Desktop (tùy chọn), sau đó mở Cửa sổ Quản lý & Khay hệ thống.
3. Nhấn **Bắt đầu Overlay** (hoặc bật tự động chạy cùng game trong **Cài đặt → HUD & Overlay**), rồi vào chơi **Petit Planet** như bình thường.

> Đóng Cửa sổ Quản lý sẽ thu gọn ứng dụng xuống Khay hệ thống mà **không** làm gián đoạn Overlay hay bộ đếm phiên đang chạy.

<details>
<summary>⌨️ Tham số dòng lệnh nâng cao (tùy chọn)</summary>

```powershell
.\PEP-HUD.exe --version       # Xem phiên bản & gói Portable hợp nhất (unified)
.\PEP-HUD.exe --self-check    # Kiểm tra danh mục ngoại tuyến, mô hình OCR, gói ngôn ngữ, font & ./data/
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

# 3. Đóng gói bản Portable hợp nhất + 13 gói ngôn ngữ + lang-packs-manifest.json & SHA256SUMS.txt
.\tools\build_portable.ps1

# 4. (Tùy chọn, cần Inno Setup 6) Đóng gói trình cài đặt Setup.exe LZMA2 & cập nhật SHA256SUMS.txt
.\tools\build_installer.ps1 -UpdateChecksums
```

---

<a id="license"></a>

## Bản quyền, Thành phần bên thứ ba & DMCA

- **Tác giả:** **LongLeo** ([https://github.com/LongLeo287/PEP-HUD](https://github.com/LongLeo287/PEP-HUD))
- **Trang chủ:** [https://pep-hud.vercel.app](https://pep-hud.vercel.app)
- **Giấy phép mã nguồn:** [GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`)](LICENSE)
- **Thông báo bên thứ ba:** Xem chi tiết giấy phép của các thư viện, mô hình OCR (`Apache-2.0`) và bộ font mở (`SIL OFL 1.1`) tại [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- **Tuyên bố miễn trừ & DMCA:** PEP HUD là dự án cộng đồng phi thương mại, độc lập và **không** liên kết, **không** được xác nhận hay tài trợ bởi HoYoverse / Cognosphere. *Petit Planet* cùng toàn bộ nhãn hiệu và tài nguyên gốc thuộc quyền sở hữu của chủ sở hữu tương ứng. Nếu bạn là chủ sở hữu bản quyền và muốn yêu cầu gỡ bỏ bất kỳ tài nguyên tham chiếu nào, vui lòng mở [GitHub Issue](https://github.com/LongLeo287/PEP-HUD/issues) để tác giả xử lý và gỡ bỏ kịp thời.
