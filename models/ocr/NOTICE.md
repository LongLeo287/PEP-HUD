# PP-OCRv5 Mobile Model Attribution

The text detector and all five mobile recognizers are official PaddleOCR
PP-OCRv5 model weights from Baidu and the PaddleOCR rights holders, converted
to ONNX and distributed by RapidAI (RapidOCR v3.10.0) under the Apache-2.0
license. PEP HUD uses all artifacts unmodified and verifies every file by
SHA-256 against `manifest.json`.

- **Shared Detector:** `ch_PP-OCRv5_det_mobile.onnx`
- **Latin Edition Recognizer (9 languages):** `latin_PP-OCRv5_rec_mobile.onnx`
- **CJK / Non-Latin Edition Recognizers (6 languages):**
  - `ch_PP-OCRv5_rec_mobile.onnx` (`zh-CN`, `zh-TW`, `ja`, `en`)
  - `korean_PP-OCRv5_rec_mobile.onnx` (`ko`)
  - `eslav_PP-OCRv5_rec_mobile.onnx` (`ru`)
  - `th_PP-OCRv5_rec_mobile.onnx` (`th`)

[Apache-2.0 license](LICENSE.txt) ·
[RapidOCR model license statement](https://rapidai.github.io/RapidOCRDocs/main/en/model_licenses/) ·
[PaddleOCR supported languages](https://github.com/PaddlePaddle/PaddleOCR/blob/main/docs/version3.x/algorithm/PP-OCRv5/PP-OCRv5_multi_languages.en.md)
