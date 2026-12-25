# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scheme B (FP16-B) ONNX weight compressor for PEP HUD PP-OCRv5 models.

Stores eligible large FP32 compute weights (``Conv``, ``ConvTranspose``,
``MatMul``, ``Gemm`` initializers with ``>= 64`` elements and finite values
within ``[-65504, 65504]``) as IEEE-754 ``FLOAT16`` while prepending a shared
``Cast(to=FLOAT)`` node per compressed tensor so:

- Model files on disk shrink by ~48-49% (for both Latin and CJK editions).
- All I/O tensors, biases, ``BatchNormalization``, ``LayerNormalization``,
  ``Resize``, ``Clip``, ``Softmax``, and CTC heads remain untouched ``FLOAT32``.
- ONNX Runtime ``CPUExecutionProvider`` constant-folds each ``Cast`` once at
  session load and executes 100% native FP32 CPU kernels at full speed (0% GPU,
  zero software-FP16 inference slowdown).
- Pure-Python protobuf wire transform preserves every untouched ONNX field
  (including RapidOCR's embedded ``character`` dictionary in ``metadata_props``)
  without requiring the external ``onnx`` Python package.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import struct
from typing import Any

import numpy as np


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL_DIR = ROOT / "models" / "ocr"

_TENSOR_FLOAT = 1
_TENSOR_FLOAT16 = 10
_ATTR_INT = 2
_FP16_MAX = 65504.0
_MIN_ELEMENTS = 64
_ELIGIBLE_CONSUMER_OPS = frozenset({"Conv", "ConvTranspose", "MatMul", "Gemm"})


def _encode_varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _decode_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7


def _encode_field(field_number: int, wire_type: int, value: Any) -> bytes:
    tag = _encode_varint((field_number << 3) | wire_type)
    if wire_type == 0:
        return tag + _encode_varint(int(value))
    if wire_type == 1:
        return tag + bytes(value)
    if wire_type == 2:
        raw = value.encode("utf-8") if isinstance(value, str) else bytes(value)
        return tag + _encode_varint(len(raw)) + raw
    if wire_type == 5:
        return tag + bytes(value)
    raise ValueError(f"Unsupported protobuf wire type: {wire_type}")


def _iter_fields(buf: bytes):
    pos = 0
    length = len(buf)
    while pos < length:
        tag, pos = _decode_varint(buf, pos)
        field_number = tag >> 3
        wire_type = tag & 7
        if wire_type == 0:
            val, pos = _decode_varint(buf, pos)
        elif wire_type == 1:
            val = buf[pos : pos + 8]
            pos += 8
        elif wire_type == 2:
            size, pos = _decode_varint(buf, pos)
            val = buf[pos : pos + size]
            pos += size
        elif wire_type == 5:
            val = buf[pos : pos + 4]
            pos += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type: {wire_type}")
        yield field_number, wire_type, val


def _parse_node_info(node_buf: bytes) -> tuple[str, list[str], list[str]]:
    op_type = ""
    inputs: list[str] = []
    outputs: list[str] = []
    for fn, _wt, val in _iter_fields(node_buf):
        if fn == 1:
            inputs.append(val.decode("utf-8"))
        elif fn == 2:
            outputs.append(val.decode("utf-8"))
        elif fn == 4:
            op_type = val.decode("utf-8")
    return op_type, inputs, outputs


def _build_cast_node(src_name: str, dst_name: str, node_name: str, to_dtype: int = _TENSOR_FLOAT) -> bytes:
    """Encode an ONNX NodeProto: Cast(input=[src_name], output=[dst_name], to=FLOAT)."""
    attr_to = (
        _encode_field(1, 2, "to")
        + _encode_field(3, 0, to_dtype)
        + _encode_field(20, 0, _ATTR_INT)
    )
    return (
        _encode_field(1, 2, src_name)
        + _encode_field(2, 2, dst_name)
        + _encode_field(3, 2, node_name)
        + _encode_field(4, 2, "Cast")
        + _encode_field(5, 2, attr_to)
    )


def _convert_tensor_to_fp16(tensor_buf: bytes, *, min_elements: int = _MIN_ELEMENTS) -> tuple[bytes, str, str, int] | None:
    """Convert a FLOAT TensorProto to FLOAT16 if eligible; return None if unchanged."""
    fields = list(_iter_fields(tensor_buf))
    name = ""
    data_type = 0
    dims: list[int] = []
    raw_data: bytes | None = None
    float_values: list[float] = []

    for fn, wt, val in fields:
        if fn == 1:
            if wt == 2:
                p = 0
                while p < len(val):
                    d, p = _decode_varint(val, p)
                    dims.append(d)
            else:
                dims.append(int(val))
        elif fn == 2:
            data_type = int(val)
        elif fn == 4:
            if wt == 2:
                cnt = len(val) // 4
                float_values.extend(struct.unpack(f"<{cnt}f", val))
            elif wt == 5:
                float_values.append(struct.unpack("<f", val)[0])
        elif fn == 8:
            name = val.decode("utf-8")
        elif fn == 9:
            raw_data = val

    if data_type != _TENSOR_FLOAT or not name or name.endswith("__fp16"):
        return None

    if raw_data is not None:
        arr = np.frombuffer(raw_data, dtype="<f4")
    elif float_values:
        arr = np.asarray(float_values, dtype="<f4")
    else:
        return None

    if arr.size < min_elements:
        return None
    if not np.isfinite(arr).all():
        return None
    if float(np.max(np.abs(arr))) > _FP16_MAX:
        return None

    arr16 = arr.astype("<f2")
    raw16 = arr16.tobytes()
    fp16_name = f"{name}__fp16"

    out = bytearray()
    wrote_dtype = False
    wrote_name = False
    wrote_raw = False
    for fn, wt, val in fields:
        if fn == 2:
            out.extend(_encode_field(2, 0, _TENSOR_FLOAT16))
            wrote_dtype = True
        elif fn == 4:
            # Drop FP32 float_data; packed FP16 is stored in raw_data.
            continue
        elif fn == 8:
            out.extend(_encode_field(8, 2, fp16_name))
            wrote_name = True
        elif fn == 9:
            out.extend(_encode_field(9, 2, raw16))
            wrote_raw = True
        else:
            out.extend(_encode_field(fn, wt, val))
    if not wrote_dtype:
        out.extend(_encode_field(2, 0, _TENSOR_FLOAT16))
    if not wrote_name:
        out.extend(_encode_field(8, 2, fp16_name))
    if not wrote_raw:
        out.extend(_encode_field(9, 2, raw16))

    saved_bytes = int(arr.nbytes - len(raw16))
    return bytes(out), name, fp16_name, saved_bytes


def convert_model_bytes_fp16b(
    model_bytes: bytes,
    *,
    min_elements: int = _MIN_ELEMENTS,
    eligible_ops: frozenset[str] = _ELIGIBLE_CONSUMER_OPS,
) -> tuple[bytes, dict[str, Any]]:
    """Apply Scheme B FP16-B weight compression to raw ONNX ModelProto bytes."""
    top_fields = list(_iter_fields(model_bytes))

    # Inspect opset_import (field 8) and ensure default domain opset >= 13
    rebuilt_top: list[tuple[int, int, Any]] = []
    has_default_opset = False
    graph_bytes: bytes | None = None
    graph_idx = -1

    for fn, wt, val in top_fields:
        if fn == 7 and wt == 2:
            graph_idx = len(rebuilt_top)
            graph_bytes = val
            rebuilt_top.append((fn, wt, val))
        elif fn == 8 and wt == 2:
            op_fields = list(_iter_fields(val))
            domain = ""
            version = 0
            for ofn, _owt, oval in op_fields:
                if ofn == 1:
                    domain = oval.decode("utf-8")
                elif ofn == 2:
                    version = int(oval)
            if domain == "":
                has_default_opset = True
                if version < 13:
                    patched = bytearray()
                    for ofn, owt, oval in op_fields:
                        if ofn == 2:
                            patched.extend(_encode_field(2, 0, 13))
                        else:
                            patched.extend(_encode_field(ofn, owt, oval))
                    val = bytes(patched)
            rebuilt_top.append((fn, wt, val))
        else:
            rebuilt_top.append((fn, wt, val))

    if graph_bytes is None:
        raise ValueError("ONNX model is missing GraphProto (field 7)")
    if not has_default_opset:
        rebuilt_top.append((8, 2, _encode_field(1, 2, "") + _encode_field(2, 0, 13)))

    graph_fields = list(_iter_fields(graph_bytes))
    consumers: dict[str, set[str]] = {}
    existing_node_names: set[str] = set()
    for fn, wt, val in graph_fields:
        if fn == 1 and wt == 2:
            op_type, inputs, _outputs = _parse_node_info(val)
            for inp in inputs:
                consumers.setdefault(inp, set()).add(op_type)
            for nfn, _nwt, nval in _iter_fields(val):
                if nfn == 3:
                    existing_node_names.add(nval.decode("utf-8"))

    # Transform eligible initializers and collect prepended Cast(to=FLOAT) nodes
    cast_nodes: list[bytes] = []
    converted_count = 0
    skipped_count = 0
    saved_bytes = 0
    new_graph_fields: list[tuple[int, int, Any]] = []
    first_node_pos: int | None = None

    for fn, wt, val in graph_fields:
        if fn == 1 and wt == 2 and first_node_pos is None:
            first_node_pos = len(new_graph_fields)
        if fn == 5 and wt == 2:
            # Peek initializer name to check consumer op eligibility
            init_name = ""
            for tfn, _twt, tval in _iter_fields(val):
                if tfn == 8:
                    init_name = tval.decode("utf-8")
                    break
            ops = consumers.get(init_name, set())
            if ops and ops.issubset(eligible_ops):
                converted = _convert_tensor_to_fp16(val, min_elements=min_elements)
                if converted is not None:
                    new_tensor, orig_name, fp16_name, saved = converted
                    node_name = f"fp16b_cast_{converted_count}"
                    while node_name in existing_node_names:
                        node_name += "_x"
                    existing_node_names.add(node_name)
                    cast_nodes.append(_build_cast_node(fp16_name, orig_name, node_name, _TENSOR_FLOAT))
                    new_graph_fields.append((5, 2, new_tensor))
                    converted_count += 1
                    saved_bytes += saved
                    continue
            skipped_count += 1
        new_graph_fields.append((fn, wt, val))

    insert_at = first_node_pos if first_node_pos is not None else 0
    for idx, cnode in enumerate(cast_nodes):
        new_graph_fields.insert(insert_at + idx, (1, 2, cnode))

    new_graph_bytes = b"".join(_encode_field(fn, wt, val) for fn, wt, val in new_graph_fields)
    rebuilt_top[graph_idx] = (7, 2, new_graph_bytes)
    out_bytes = b"".join(_encode_field(fn, wt, val) for fn, wt, val in rebuilt_top)

    stats = {
        "original_bytes": len(model_bytes),
        "compressed_bytes": len(out_bytes),
        "reduction_pct": round((1.0 - len(out_bytes) / max(1, len(model_bytes))) * 100.0, 2),
        "converted_tensors": converted_count,
        "kept_fp32_tensors": skipped_count,
        "saved_weight_bytes": saved_bytes,
    }
    return out_bytes, stats


def inspect_onnx_fp16b_status(model_path: Path) -> dict[str, Any]:
    """Return dtype breakdown and Cast node count for an ONNX model on disk."""
    raw = model_path.read_bytes()
    graph_buf = b""
    meta_keys: list[str] = []
    for fn, wt, val in _iter_fields(raw):
        if fn == 7 and wt == 2:
            graph_buf = val
        elif fn == 14 and wt == 2:
            for mfn, _mwt, mval in _iter_fields(val):
                if mfn == 1:
                    meta_keys.append(mval.decode("utf-8"))
    fp16_inits = 0
    fp32_inits = 0
    fp16_bytes = 0
    fp32_bytes = 0
    fp16b_casts = 0
    for fn, wt, val in _iter_fields(graph_buf):
        if fn == 1 and wt == 2:
            op, ins, _outs = _parse_node_info(val)
            if op == "Cast" and ins and ins[0].endswith("__fp16"):
                fp16b_casts += 1
        elif fn == 5 and wt == 2:
            dt = 0
            rlen = 0
            flen = 0
            for tfn, twt, tval in _iter_fields(val):
                if tfn == 2:
                    dt = int(tval)
                elif tfn == 4:
                    flen += (len(tval) // 4) if twt == 2 else 1
                elif tfn == 9:
                    rlen = len(tval)
            nbytes = rlen if rlen else flen * 4
            if dt == _TENSOR_FLOAT16:
                fp16_inits += 1
                fp16_bytes += nbytes
            elif dt == _TENSOR_FLOAT:
                fp32_inits += 1
                fp32_bytes += nbytes
    return {
        "file": model_path.name,
        "size_bytes": len(raw),
        "fp16_initializers": fp16_inits,
        "fp32_initializers": fp32_inits,
        "fp16_weight_bytes": fp16_bytes,
        "fp32_weight_bytes": fp32_bytes,
        "fp16b_cast_nodes": fp16b_casts,
        "metadata_keys": meta_keys,
    }


def verify_numeric_equivalence(orig_path: Path, fp16b_path: Path) -> dict[str, float]:
    """Run both models in ONNX Runtime CPUExecutionProvider and compare outputs."""
    import onnxruntime as ort

    so = ort.SessionOptions()
    so.log_severity_level = 3
    sess_orig = ort.InferenceSession(str(orig_path), sess_options=so, providers=["CPUExecutionProvider"])
    sess_new = ort.InferenceSession(str(fp16b_path), sess_options=so, providers=["CPUExecutionProvider"])

    rng = np.random.default_rng(20261225)
    feeds: dict[str, np.ndarray] = {}
    for inp in sess_orig.get_inputs():
        shape = []
        for idx, dim in enumerate(inp.shape):
            if isinstance(dim, int) and dim > 0:
                shape.append(dim)
            elif idx == 0:
                shape.append(1)
            elif idx == 2:
                shape.append(48 if "rec" in orig_path.name else 320)
            else:
                shape.append(320)
        feeds[inp.name] = rng.uniform(-1.0, 1.0, size=tuple(shape)).astype(np.float32)

    out_orig = sess_orig.run(None, feeds)[0].astype(np.float32)
    out_new = sess_new.run(None, feeds)[0].astype(np.float32)
    diff = np.abs(out_orig - out_new)
    norm_orig = float(np.linalg.norm(out_orig))
    norm_new = float(np.linalg.norm(out_new))
    if norm_orig < 1e-3 and norm_new < 1e-3 and float(diff.max()) < 1e-3:
        cosine = 1.0
    else:
        cosine = float(np.sum(out_orig * out_new) / (norm_orig * norm_new + 1e-12))
    return {
        "max_abs_diff": round(float(diff.max()), 6),
        "mean_abs_diff": round(float(diff.mean()), 6),
        "cosine_similarity": round(cosine, 7),
    }


def optimize_directory(
    model_dir: Path,
    *,
    output_dir: Path | None = None,
    update_manifest: bool = False,
) -> dict[str, Any]:
    """Compress all PP-OCRv5 ONNX models in ``model_dir`` using Scheme B FP16-B."""
    manifest_path = model_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    target_dir = output_dir or model_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    # Collect unique model filenames from manifest
    model_names: list[str] = []
    seen: set[str] = set()
    for art in list(manifest.get("artifacts", {}).values()) + list(manifest.get("recognizers", {}).values()):
        fname = art["filename"]
        if fname not in seen:
            seen.add(fname)
            model_names.append(fname)

    results: dict[str, Any] = {}
    new_hashes: dict[str, tuple[str, int, str, int]] = {}

    for fname in model_names:
        src_path = model_dir / fname
        orig_bytes = src_path.read_bytes()
        orig_sha = hashlib.sha256(orig_bytes).hexdigest()
        fp16b_bytes, stats = convert_model_bytes_fp16b(orig_bytes)
        new_sha = hashlib.sha256(fp16b_bytes).hexdigest()

        dst_path = target_dir / fname
        tmp_path = dst_path.with_suffix(".onnx.tmp")
        tmp_path.write_bytes(fp16b_bytes)
        try:
            num_check = verify_numeric_equivalence(src_path, tmp_path)
            if num_check["cosine_similarity"] < 0.9999:
                raise RuntimeError(f"Numeric divergence on {fname}: {num_check}")
            tmp_path.replace(dst_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink()

        status = inspect_onnx_fp16b_status(dst_path)
        results[fname] = {**stats, **num_check, "fp16b_cast_nodes": status["fp16b_cast_nodes"]}
        new_hashes[fname] = (new_sha, len(fp16b_bytes), orig_sha, len(orig_bytes))

    if update_manifest and output_dir is None:
        manifest["compression"] = "FP16-B (FP16 weights, FP32 compute/IO)"
        for section in ("artifacts", "recognizers"):
            mapping = manifest.get(section)
            if not isinstance(mapping, dict):
                continue
            for art in mapping.values():
                fname = art["filename"]
                if fname not in new_hashes:
                    continue
                new_sha, new_size, orig_sha, orig_size = new_hashes[fname]
                art.setdefault("upstream_sha256", art.get("sha256", orig_sha))
                art.setdefault("upstream_size_bytes", orig_size)
                art["sha256"] = new_sha
                art["size_bytes"] = new_size
                art["compression"] = "FP16-B"
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply Scheme B FP16-B compression to PP-OCRv5 ONNX models.")
    parser.add_argument("--model-dir", type=Path, default=DEFAULT_MODEL_DIR)
    parser.add_argument("--output-dir", type=Path, default=None, help="Write compressed copies here without modifying source.")
    parser.add_argument("--apply", action="store_true", help="Compress models in-place and update models/ocr/manifest.json.")
    parser.add_argument("--inspect", action="store_true", help="Inspect current FP16-B status of models without modifying.")
    args = parser.parse_args(argv)

    if args.inspect:
        report = [inspect_onnx_fp16b_status(p) for p in sorted(args.model_dir.glob("*.onnx"))]
        print(json.dumps(report, indent=2))
        return 0

    if args.output_dir is not None:
        report = optimize_directory(args.model_dir, output_dir=args.output_dir, update_manifest=False)
    elif args.apply:
        report = optimize_directory(args.model_dir, output_dir=None, update_manifest=True)
    else:
        parser.error("Pass either --inspect, --output-dir <dir>, or --apply.")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
