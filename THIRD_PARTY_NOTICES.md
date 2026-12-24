# Third-Party Notices

**PEP HUD** — Copyright (c) 2026 LongLeo (<https://github.com/LongLeo287/PEP-HUD>)
Licensed under the GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`).

## Non-Commercial Fan Project Disclaimer

PEP HUD is an independent, non-commercial, 100% read-only fan-made companion
project for **Petit Planet**. It is not affiliated with, endorsed by, sponsored
by, or officially connected to HoYoverse / Cognosphere. All Petit Planet
trademarks, game names, terminology, and original artwork belong to their
respective copyright holders.

---

## Bundled Open-Source Software & Models

### PaddleOCR PP-OCRv5 Mobile Models (Apache-2.0)
- **Upstream:** PaddlePaddle / PaddleOCR (`https://github.com/PaddlePaddle/PaddleOCR`)
- **ONNX Conversion & Distribution:** RapidAI / RapidOCR v3.10.0 (`https://github.com/RapidAI/RapidOCR`)
- **License:** Apache License 2.0 (full text in `models/ocr/LICENSE.txt`)
- **Artifacts verified by SHA-256 in `models/ocr/manifest.json`:**
  - `ch_PP-OCRv5_det_mobile.onnx` — Shared mobile text detector
  - `latin_PP-OCRv5_rec_mobile.onnx` — Latin edition recognizer (`vi, en, es, id, fr, de, pt, tr, it`)
  - `ch_PP-OCRv5_rec_mobile.onnx` — CJK edition recognizer (`zh-CN, zh-TW, ja, en`)
  - `korean_PP-OCRv5_rec_mobile.onnx` — CJK edition Korean recognizer (`ko`)
  - `eslav_PP-OCRv5_rec_mobile.onnx` — CJK edition East Slavic / Russian recognizer (`ru`)
  - `th_PP-OCRv5_rec_mobile.onnx` — CJK edition Thai recognizer (`th`)

### RapidOCR (Apache-2.0)
- **Project:** RapidAI / RapidOCR (`https://github.com/RapidAI/RapidOCR`)
- **License:** Apache License 2.0

### ONNX Runtime (MIT)
- **Project:** Microsoft ONNX Runtime (`https://github.com/microsoft/onnxruntime`)
- **License:** MIT License

### Pillow (MIT-CMU / HPND)
- **Project:** Python Imaging Library Fork (`https://github.com/python-pillow/Pillow`)
- **License:** MIT-CMU License

### OpenCV (`opencv-python-headless`, Apache-2.0) & NumPy (BSD-3-Clause)
- Used exclusively for local CPU image preprocessing and template matching.

### windows-capture (MIT) & PyWinRT (MIT)
- Used strictly for read-only Windows Graphics Capture (WGC) frame observation.

### Bundled Open-Source Fonts (SIL Open Font License 1.1)
All UI typography is **100% bundled** inside `assets/fonts/` and verified by SHA-256 in `assets/manifest.json`. PEP HUD **never** reads fonts from the user's game folder or `C:\Windows\Fonts`. Copyrighted game UI fonts (such as `vi-vn.ttf`) are **never** loaded, committed, or redistributed.

- **Be Vietnam Pro (Latin Edition & Shared Fallback):**
  - **Files:** `assets/fonts/BeVietnamPro-Regular.ttf`, `assets/fonts/BeVietnamPro-Medium.ttf`
  - **License:** SIL Open Font License 1.1 (`assets/fonts/OFL.txt`)
  - **Source:** Google Fonts (`https://github.com/google/fonts/tree/main/ofl/bevietnampro`)
- **Noto Sans (CJK / Non-Latin Edition — Russian / Cyrillic):**
  - **File:** `assets/fonts/NotoSans-Regular.ttf`
  - **License:** SIL Open Font License 1.1 (`assets/fonts/OFL-Noto.txt`)
  - **Source:** Google Noto Fonts (`https://github.com/notofonts/noto-fonts`)
- **Noto Sans Thai (CJK / Non-Latin Edition — Thai):**
  - **File:** `assets/fonts/NotoSansThai-Regular.ttf`
  - **License:** SIL Open Font License 1.1 (`assets/fonts/OFL-Noto.txt`)
  - **Source:** Google Noto Fonts (`https://github.com/notofonts/noto-fonts`)
- **Noto Sans CJK Super OTC (CJK / Non-Latin Edition — `zh-CN`, `zh-TW`, `ja`, `ko`):**
  - **File:** `assets/fonts/NotoSansCJK-Regular.ttc`
  - **License:** SIL Open Font License 1.1 (`assets/fonts/OFL-Noto-CJK.txt`)
  - **Source:** Google / Adobe Noto CJK (`https://github.com/notofonts/noto-cjk`)

---

## Community Reference Catalog & Gameplay Icons

The bundled read-only SQLite catalog (`fishing_intelligence/catalog_data/catalog.sqlite3`)
and 1,774 compact 64×64 PNG icons (`assets/icons/`) record exact per-source URLs,
retrieval timestamps, and SHA-256 digests in `catalog_data/source-manifest.json`
and `assets/manifest.json`:

- **Gameta Petit Planet** (`https://gameta.gg/petit-planet/`): Primary 15-language
  community reference for entity names (`1,979` entities × 15 locales), HUD labels,
  and community icons.
- **Mumu Petit Planet** (`https://mumu-petitplanet.com/vi/about/`): BWIKI-derived
  Vietnamese factual cross-references (CC BY-SA 4.0 text with original game rights
  retained).
- **Petit Planet Recipes** (`https://petitplanetrecipes.wiki/vi/about/`) &
  **GamesDB** (`https://gamesdb.gg/petit-planet/vi/`): Factual item ID and icon
  cross-references.
- **HoYoverse Official News** (`https://planet.hoyoverse.com/`): Official event
  reference (`Mầm Luca`) and Fan Creations policy reference.

All surfaces degrade gracefully with zero runtime network requests if any icon
asset is removed or absent.
