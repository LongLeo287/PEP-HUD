<div align="center">

<img src="assets/branding/pep-hud-logo.png" alt="PEP HUD" width="140" />

# PEP HUD

**Tiếng Việt** · [English](README.en.md)

Overlay hiển thị chỉ số & nhật ký phiên chơi siêu nhẹ, 100% chỉ đọc cho **Petit Planet** (Windows)

[![Release](https://img.shields.io/github/v/release/LongLeo287/PEP-HUD?include_prereleases&label=Release&color=2f7d57)](https://github.com/LongLeo287/PEP-HUD/releases)
[![Stars](https://img.shields.io/github/stars/LongLeo287/PEP-HUD?color=d6a24a)](https://github.com/LongLeo287/PEP-HUD/stargazers)
[![Downloads](https://img.shields.io/github/downloads/LongLeo287/PEP-HUD/total?color=4a9f76)](https://github.com/LongLeo287/PEP-HUD/releases)
[![Build](https://img.shields.io/github/actions/workflow/status/LongLeo287/PEP-HUD/release.yml?branch=main&label=Build)](https://github.com/LongLeo287/PEP-HUD/actions/workflows/release.yml)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-237483)](https://github.com/LongLeo287/PEP-HUD/releases)
[![License](https://img.shields.io/badge/License-AGPL--3.0--or--later-54665e)](LICENSE)

Thuần Native Windows (không Electron, không WebView2), chỉ quan sát khung hình hiển thị bằng Windows Graphics Capture (WGC) và OCR ngoại tuyến trên CPU — tự động thống kê câu cá, bắt côn trùng, nhặt sinh vật biển, thu thập tài nguyên, thể lực và lịch sử phiên chơi cho 15 ngôn ngữ.

[Trang chủ](https://pep-hud.vercel.app) · [Tải bản mới nhất](https://github.com/LongLeo287/PEP-HUD/releases) · [Xem trước](#preview) · [Tính năng](#features) · [Hướng dẫn nhanh](#quick-start) · [Chữ ký số](#code-signing) · [Nhật ký cập nhật](CHANGELOG.md) · [Ủng hộ](#support) · [Bản quyền & DMCA](#license)

</div>

---

## Cam kết An toàn 100% Chỉ đọc

PEP HUD được thiết kế tuyệt đối **100% chỉ đọc (read-only)** để bảo vệ tài khoản của bạn:

- **KHÔNG** chèn DLL, **KHÔNG** hook tiến trình, **KHÔNG** đọc hoặc ghi bộ nhớ game.
- **KHÔNG** chỉnh sửa tệp cài đặt hay tài nguyên của Petit Planet.
- **KHÔNG** gửi thao tác chuột/bàn phím giả lập và **KHÔNG** tự động hóa việc chơi game.
- Chỉ đọc khung hình hiển thị bằng **Windows Graphics Capture (WGC)** và nhận diện chữ ngoại tuyến hoàn toàn trên CPU.

---

## Tải xuống & Chọn phiên bản

Tải bản **Portable `.zip`** phù hợp với ngôn ngữ game Petit Planet của bạn tại [GitHub Releases](https://github.com/LongLeo287/PEP-HUD/releases) (có thể đối chiếu mã SHA-256 trong tệp `SHA256SUMS.txt`). Giải nén là chạy ngay, không cần cài đặt.

| Phiên bản | Tệp tải về | Ngôn ngữ game hỗ trợ | Mô hình OCR tích hợp (PP-OCRv5 · Apache-2.0) |
| --- | --- | --- | --- |
| **Bản Thường** *(Khuyên dùng cho Tiếng Việt & Tiếng Anh)* | `PEP-HUD-v1.0.3-win64-latin-portable.zip` | **9 ngôn ngữ Latin:** Tiếng Việt · English · Español · Français · Deutsch · Português · Bahasa Indonesia · Türkçe · Italiano | `ch_PP-OCRv5_det_mobile.onnx` + `latin_PP-OCRv5_rec_mobile.onnx` |
| **Bản Mở Rộng** *(CJK & Không phải Latin)* | `PEP-HUD-v1.0.3-win64-cjk-portable.zip` | **6 ngôn ngữ:** 简体中文 · 繁體中文 · 日本語 · 한국어 · ภาษาไทย · Русский | `ch_PP-OCRv5_det_mobile.onnx` + bộ nhận diện `ch`, `korean`, `eslav`, `th` |

> **Lưu trữ di động 100% (`./data/`):** Toàn bộ lịch sử chơi, hồ sơ UID và cài đặt được lưu gọn trong thư mục **`./data/`** ngay cạnh `PEP-HUD.exe` (không làm rác `%LOCALAPPDATA%`). Khi cập nhật bản mới, thư mục `./data/` luôn được giữ nguyên. Bạn cũng có thể đổi thư mục dữ liệu bất kỳ lúc nào trong **Cài đặt → Thư mục dữ liệu**.

---

<a id="code-signing"></a>

## Chữ ký số (Code Signing)

Free code signing provided by SignPath.io, certificate by SignPath Foundation.

- **Lộ trình áp dụng minh bạch:** Chữ ký số Authenticode tự động qua **SignPath.io** (xây dựng trực tiếp trên GitHub Actions từ mã nguồn mở của dự án) được kích hoạt cho các bản phát hành chính thức từ **`v1.1.0`** trở đi. Các bản **`v1.0.x`** được phát hành kèm tệp **`SHA256SUMS.txt`** để người dùng tự đối chiếu toàn vẹn tệp tải về.
- **Chính sách ký số:** Xem đầy đủ phạm vi ký, vai trò phê duyệt và quy trình bảo mật tại [CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md).

---

<a id="preview"></a>

## Xem trước giao diện

*Ảnh minh họa bên dưới được kết xuất từ dữ liệu mô phỏng với bộ font mở tích hợp sẵn (không chứa UID thật của người chơi).*

<details open>
<summary>🌙 Giao diện tổng quan — Chế độ Tối (Cozy Dark)</summary>

![PEP HUD — Giao diện tổng quan chế độ Tối](assets/previews/combined-dark.png)

</details>

<details>
<summary>☀️ Giao diện tổng quan — Chế độ Sáng (Cozy Light)</summary>

![PEP HUD — Giao diện tổng quan chế độ Sáng](assets/previews/combined-light.png)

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

## Tính năng nổi bật

- 🪶 **Thuần Native siêu nhẹ**: Không Electron, không WebView2, 0% tải GPU — giao diện phủ xuyên chuột mượt mà, tiêu tốn rất ít RAM/CPU khi chơi game.
- 📊 **Thanh trạng thái 3 hàng linh hoạt (Status Bar)**:
  - **Hàng 1**: Đồng hồ hiện tại, thời gian chơi, thể lực hiện tại & tổng thể lực đã dùng trong ngày (xử lý `<1ms`), tổng xu kiếm được.
  - **Hàng 2**: Đếm sinh vật đã bắt (**Cá**, **Sinh vật biển**, **Côn trùng**) kèm tách riêng số lượng phẩm chất **Tím** & **Vàng**.
  - **Hàng 3**: **10 nhóm thu thập** bật/tắt tùy ý (**Gỗ**, **Nhựa cây**, **Quặng**, **Trái cây**, **Hoa**, **Vỏ sò**, **San hô**, **Nấm**, **Cỏ dại**, **Cây trồng**).
- 🎴 **Thẻ hoạt động (Activity Overlay)**: Tự động hiển thị thông tin chi tiết ngay khi bạn câu cá hoặc thu thập (môi trường sống, khu vực độc quyền, mùa, thời gian/thời tiết, khung phẩm chất Trắng/Tím/Vàng cùng **2.474 icon 64×64 ngoại tuyến**). Banner của người chơi khác ghé thăm tự động bị bỏ qua (fail-closed) để không làm sai lệch bộ đếm của bạn.
- ⏱️ **Đo tốc độ farm & Mục tiêu phiên**: Tùy chọn 3 nút bấm giờ gọn bên hông Status Bar (**Cá**, **Sinh vật biển**, **Côn trùng** — hỗ trợ `Alt+Click` không cướp focus game) lưu chi tiết tốc độ mỗi con (`giây/con`) vào Lịch sử phiên, kèm thanh **Mục tiêu phiên** tùy chọn và **Chế độ Streamer** (ẩn HUD khỏi OBS/quay màn hình & che UID).
- 🖥️ **Cửa sổ Quản lý 3 thẻ & Khay hệ thống (System Tray)**: 3 tab trực quan (**Hồ sơ**, **Lịch sử**, **Cài đặt**), tự ngăn mở trùng ứng dụng, hỗ trợ giao diện Sáng/Tối, tự tách phiên theo mốc reset **`06:00`**, và tương thích đầy đủ **Windows 10 & Windows 11** (bậc thang WGC + fallback chỉ đọc `PrintWindow`/`BitBlt`).
- 🪪 **Tự nhận diện nhiều UID & Giờ Reset Server `06:00`**: Đọc UID góc phải dưới (chỉ đọc) để tự tách nhật ký theo từng tài khoản, đồng thời tính chính xác mốc reset ngày mới **`06:00`** theo từng máy chủ (`Asia`, `America`, `Europe`, `TW / HK / MO`).
- 🔄 **Cập nhật tự động 1-Click**: Tự kiểm tra phiên bản mới từ GitHub Releases (SemVer 2.0.0), chọn đúng bản Thường/Mở Rộng, xác thực mã SHA-256 bắt buộc trước khi cập nhật và giữ nguyên dữ liệu `./data/`.
- 🌍 **Hỗ trợ 15 ngôn ngữ & Bộ font mở đóng gói sẵn**: Danh mục ngoại tuyến gồm **3.779 mục (42.285 bản dịch trên 15 ngôn ngữ)** kết hợp mô hình OCR PP-OCRv5 nén FP16-B siêu nhẹ. Đóng gói sẵn font mở **Be Vietnam Pro** & **Noto Sans / Noto Sans CJK** (SIL OFL 1.1), không lấy font từ thư mục game.

<details>
<summary>🌐 Xem danh sách đầy đủ 15 ngôn ngữ hỗ trợ</summary>

| Mã | Ngôn ngữ | Phiên bản | Độ phủ HUD | Chính sách dự phòng |
| --- | --- | --- | --- | --- |
| `vi` | Tiếng Việt | Bản Thường | 618 / 618 (100%) | Đầy đủ |
| `en` | English | Bản Thường | 618 / 618 (100%) | Đầy đủ |
| `es` | Español | Bản Thường | 597 / 618 (96.6%) | Tự dùng `en` cho 21 mục thu thập bổ sung |
| `id` | Bahasa Indonesia | Bản Thường | 597 / 618 (96.6%) | Tự dùng `en` cho 21 mục thu thập bổ sung |
| `fr` | Français | Bản Thường | 597 / 618 (96.6%) | Tự dùng `en` cho 21 mục thu thập bổ sung |
| `de` | Deutsch | Bản Thường | 597 / 618 (96.6%) | Tự dùng `en` cho 21 mục thu thập bổ sung |
| `pt` | Português | Bản Thường | 597 / 618 (96.6%) | Tự dùng `en` cho 21 mục thu thập bổ sung |
| `tr` | Türkçe | Bản Thường | 597 / 618 (96.6%) | Tự dùng `en` cho 21 mục thu thập bổ sung |
| `it` | Italiano | Bản Thường | 597 / 618 (96.6%) | Tự dùng `en` cho 21 mục thu thập bổ sung |
| `zh-CN` | 简体中文 | Bản Mở Rộng | 597 / 618 (96.6%) | Tự dùng `en` cho 21 mục thu thập bổ sung |
| `zh-TW` | 繁體中文 | Bản Mở Rộng | 597 / 618 (96.6%) | Tự dùng `en` cho 21 mục thu thập bổ sung |
| `ja` | 日本語 | Bản Mở Rộng | 597 / 618 (96.6%) | Tự dùng `en` cho 21 mục thu thập bổ sung |
| `ko` | 한국어 | Bản Mở Rộng | 597 / 618 (96.6%) | Tự dùng `en` cho 21 mục thu thập bổ sung |
| `ru` | Русский | Bản Mở Rộng | 597 / 618 (96.6%) | Tự dùng `en` cho 21 mục thu thập bổ sung |
| `th` | ภาษาไทย | Bản Mở Rộng | 597 / 618 (96.6%) | Tự dùng `en` cho 21 mục thu thập bổ sung |

</details>

---

<a id="quick-start"></a>

## Hướng dẫn nhanh

1. Tải `PEP-HUD-v1.0.3-win64-latin-portable.zip` *(hoặc bản `-cjk-portable.zip`)* tại [Releases](https://github.com/LongLeo287/PEP-HUD/releases).
2. Giải nén vào một thư mục bình thường có quyền ghi (ví dụ: `D:\Games\PEP-HUD\`).
3. Mở **`PEP-HUD.exe`** — Cửa sổ Quản lý và biểu tượng dưới Khay hệ thống sẽ xuất hiện ngay lập tức.
4. Nhấn **Bắt đầu Overlay**, chọn ngôn ngữ & máy chủ nếu cần, rồi vào chơi **Petit Planet** như bình thường.

> Khi đóng cửa sổ Quản lý, Overlay vẫn tiếp tục hoạt động bình thường dưới Khay hệ thống để không làm gián đoạn phiên chơi của bạn.

<details>
<summary>⌨️ Tham số dòng lệnh nâng cao (tùy chọn)</summary>

```powershell
.\PEP-HUD.exe --version       # Xem phiên bản & gói ngôn ngữ
.\PEP-HUD.exe --self-check    # Kiểm tra danh mục, mô hình OCR, font & thư mục ./data/
.\PEP-HUD.exe --minimized     # Khởi động thu gọn xuống Khay hệ thống
```

</details>

---

<a id="support"></a>

## Ủng hộ dự án

PEP HUD hoàn toàn **100% miễn phí & mã nguồn mở (`AGPL-3.0`)** — không quảng cáo, không khóa tính năng. Nếu công cụ giúp hành trình khám phá Petit Planet của bạn thú vị hơn, bạn có thể tặng dự án một [⭐ Star](https://github.com/LongLeo287/PEP-HUD) hoặc ủng hộ hoàn toàn **tự nguyện** qua mã QR bên dưới:

<div align="center">
  <table>
    <tr>
      <td align="center"><strong>MB Bank (VietQR)</strong><br /><img src="assets/branding/donate-mb-bank-qr.png" alt="MB Bank Support QR" width="220" /></td>
      <td align="center"><strong>MoMo (VietQR)</strong><br /><img src="assets/branding/donate-momo-qr.png" alt="MoMo Support QR" width="220" /></td>
    </tr>
  </table>
</div>

---

## Cảm ơn (Acknowledgements)

- **[Gameta](https://gameta.gg/petit-planet/)**: Nguồn dữ liệu cộng đồng 15 ngôn ngữ và bộ icon cho danh mục ngoại tuyến.
- **[MaaPetit](https://github.com/architect9331/MaaPetit)**: Nguồn cảm hứng lớn về trải nghiệm người dùng và công cụ cộng đồng cho Petit Planet.
- **[MaaFramework](https://github.com/MaaXYZ/MaaFramework)**: Cảm hứng từ hệ sinh thái mã nguồn mở cộng đồng.
- **[PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)**: Bộ mô hình nhận diện văn bản PP-OCRv5 mã nguồn mở (Apache-2.0, phân phối ONNX qua [RapidOCR](https://github.com/RapidAI/RapidOCR)).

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

# 2. Chạy cổng kiểm tra quyền riêng tư, danh mục ngoại tuyến & đóng gói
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
- **Giấy phép mã nguồn:** [GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`)](LICENSE)
- **Thông báo bên thứ ba:** Xem chi tiết giấy phép của các thư viện, mô hình OCR và bộ font mở tại [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- **Tuyên bố miễn trừ & DMCA:** PEP HUD là dự án cộng đồng phi thương mại, độc lập và **không** liên kết, **không** được xác nhận hay tài trợ bởi HoYoverse / Cognosphere. *Petit Planet* cùng toàn bộ nhãn hiệu và tài nguyên gốc thuộc quyền sở hữu của chủ sở hữu tương ứng. Nếu bạn là chủ sở hữu bản quyền và muốn yêu cầu gỡ bỏ bất kỳ tài nguyên tham chiếu nào, vui lòng mở [GitHub Issue](https://github.com/LongLeo287/PEP-HUD/issues) để tác giả xử lý và gỡ bỏ kịp thời.
