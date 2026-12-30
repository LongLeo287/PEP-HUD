# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Exhaustive pre-push privacy & copyright scanner for PEP HUD source and releases.

Verifies:
1. ZERO personal machine paths (e.g. ``D:\\LongLeo``, ``C:\\Users\\R9000P``,
   ``LONGLEO`` machine user profiles) in any publishable file.
2. ZERO real numeric player UIDs outside documented synthetic test fixtures.
3. ZERO copyrighted game-extracted ``vi-vn.ttf`` files inside publishable
   archives or manifests.
4. ZERO personal SQLite runtime databases, logs, or screenshots inside
   publishable ZIP archives.

Public author branding (``LongLeo``, ``LongLeo287``) is explicitly allowed.
"""

from __future__ import annotations

import argparse
import ast
import io
import os
from pathlib import Path
import re
import sys
import tokenize
import zipfile


ROOT = Path(__file__).resolve().parent.parent

IGNORED_DIRS: frozenset[str] = frozenset({
    ".git",
    ".ocr-venv",
    ".build-check",
    ".catalog-evidence",
    ".pytest_cache",
    ".agents",
    ".claude",
    ".gemini",
    ".orca",
    ".cursor",
    ".codex",
    "__pycache__",
    "build",
    "dist",
    "data",
    "receipts",
    "tests",
    "tmp",
    "petit_planet_tools.egg-info",
})

IGNORED_ROOT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^(AGENTS|CLAUDE|GEMINI|COPILOT)\.md$", re.I),
    re.compile(r"^(ITEM|LIVE-E2E|DATABASE-INVENTORY|DEBUG-AUDIT|LIGHT-MODE|MAAPETIT|POST-RELEASE|RAM|RELEASE-RECEIPT|UX-REDESIGN)-.*\.md$", re.I),
    re.compile(r"^petit_planet\.sqlite3", re.I),
    re.compile(r"^petit_planet_.*settings\.json$", re.I),
    re.compile(r"^pep-hud-bootstrap\.json$", re.I),
    re.compile(r".*\.bak$", re.I),
    re.compile(r".*\.log(\.\d+)?$", re.I),
)

TEXT_SUFFIXES: frozenset[str] = frozenset({
    ".py", ".ps1", ".md", ".txt", ".json", ".toml", ".yml", ".yaml", ".spec", ".gitignore", ".cfg", ".ini",
})

MACHINE_PATH_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("personal_drive_path", re.compile(r"[A-Za-z]:[\\/]+LongLeo[\\/]+Petit\s+Planet", re.I)),
    ("personal_user_profile", re.compile(r"C:[\\/]+Users[\\/]+R9000P", re.I)),
    ("personal_hostname_user", re.compile(r"R9000P\s*2021\.LONGLEO", re.I)),
)

FORBIDDEN_ZIP_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("game_extracted_font", re.compile(r"(^|/)vi-vn\.ttf$", re.I)),
    ("personal_history_db", re.compile(r"(^|/)(overlay-history|profiles|user-state|petit_planet)\.sqlite3$", re.I)),
    ("runtime_log", re.compile(r"\.log(\.\d+)?$", re.I)),
    ("legacy_web_module", re.compile(r"(^|/)(desktop_launcher|web_panel|workbench)\.py$", re.I)),
    ("pywebview_binary", re.compile(r"(^|/)webview/", re.I)),
    ("tests_or_agent_artifact", re.compile(r"(^|/)(tests|tmp|\.agents|\.claude|\.gemini|\.orca|\.cursor|\.codex)/|(^|/)(AGENTS|CLAUDE|GEMINI|COPILOT)\.md$", re.I)),
)

ALLOWED_SYNTHETIC_UIDS: frozenset[str] = frozenset({
    "100000001", "100000002", "100000003", "11111111", "22222222",
    "12345678", "87654321", "99887766", "123456789", "987654321",
    "00000001", "00001234", "10000001", "10000002",
})

UID_CONTEXT_RE = re.compile(r"(?:uid|UID)\s*[:=]\s*['\"]?(\d{7,12})['\"]?")


def _is_ignored_root_file(name: str) -> bool:
    return any(p.match(name) for p in IGNORED_ROOT_PATTERNS)


def scan_workspace(root: Path) -> list[str]:
    findings: list[str] = []
    self_path = Path(__file__).resolve()

    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS]
        for fname in sorted(filenames):
            fpath = Path(dirpath) / fname
            rel = fpath.relative_to(root).as_posix()
            if rel_dir == Path(".") and _is_ignored_root_file(fname):
                continue
            if rel == "assets/fonts/vi-vn.ttf":
                continue
            if fpath.resolve() == self_path:
                continue
            if fpath.suffix.casefold() not in TEXT_SUFFIXES and fpath.name not in ("LICENSE", ".gitignore"):
                continue
            try:
                content = fpath.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for label, pat in MACHINE_PATH_PATTERNS:
                if pat.search(content):
                    findings.append(f"[SOURCE:{label}] {rel}")
            if not rel.startswith("tests/"):
                for m in UID_CONTEXT_RE.finditer(content):
                    uid_val = m.group(1)
                    if uid_val not in ALLOWED_SYNTHETIC_UIDS:
                        findings.append(f"[SOURCE:real_uid:{uid_val}] {rel}")

    gi = root / ".gitignore"
    if gi.is_file():
        gi_text = gi.read_text(encoding="utf-8")
        for req in (
            "assets/fonts/vi-vn.ttf", "data/", "receipts/", "dist/", "build/",
            "tests/", "tmp/", "AGENTS.md", "CLAUDE.md", "GEMINI.md", "COPILOT.md",
            ".agents/", ".claude/", ".gemini/", ".orca/", ".cursor/", ".codex/",
        ):
            if req not in gi_text:
                findings.append(f"[GITIGNORE:missing] {req}")
    else:
        findings.append("[GITIGNORE:missing_file] .gitignore")

    manifest_p = root / "assets" / "manifest.json"
    if manifest_p.is_file() and '"font_vi_vn"' in manifest_p.read_text(encoding="utf-8"):
        findings.append("[MANIFEST:copyrighted_font] assets/manifest.json still lists font_vi_vn")

    return findings


def scan_zip_archive(zip_path: Path) -> list[str]:
    findings: list[str] = []
    if not zip_path.is_file():
        return [f"[ZIP:missing] {zip_path}"]
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            for label, pat in FORBIDDEN_ZIP_PATTERNS:
                if pat.search(name):
                    findings.append(f"[ZIP:{label}] {zip_path.name} :: {name}")
            if info.file_size <= 2_000_000 and Path(name).suffix.casefold() in TEXT_SUFFIXES:
                try:
                    text = zf.read(info).decode("utf-8", errors="ignore")
                except Exception:
                    continue
                for label, pat in MACHINE_PATH_PATTERNS:
                    if pat.search(text):
                        findings.append(f"[ZIP:{label}] {zip_path.name} :: {name}")
    return findings


WATERMARK_COPYRIGHT = "Copyright (c) 2026 LongLeo"
WATERMARK_ENCODED = "PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA=="
AI_TRACE_COMMENT_RE = re.compile(
    r"\b("
    r"claude|gemini|chatgpt|openai|anthropic|codex|antigravity|orca|copilot|"
    r"subagent|structworker|co-authored-by|llm|wave\s*[1-9]|item\s*#?\d{2,3}"
    r")\b",
    re.I,
)


def scan_watermarks_and_ai_traces(root: Path) -> tuple[int, int, list[str], list[str]]:
    """Verify 100% LongLeo + encoded watermark coverage and 0 AI/Wave/Item comment traces."""
    total_files = 0
    covered_files = 0
    wm_missing: list[str] = []
    ai_hits: list[str] = []
    target_specs = (
        ("fishing_intelligence", {".py"}),
        ("tools", {".py", ".ps1"}),
        ("packaging", {".py", ".iss"}),
        (".github/workflows", {".yml", ".yaml"}),
    )
    for folder, exts in target_specs:
        base = root / folder
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in exts or "__pycache__" in p.parts:
                continue
            rel = p.relative_to(root).as_posix()
            total_files += 1
            try:
                content = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                wm_missing.append(f"[WATERMARK:unreadable] {rel}")
                continue
            head = "\n".join(content.splitlines()[:8])
            if WATERMARK_COPYRIGHT in head and WATERMARK_ENCODED in head:
                covered_files += 1
            else:
                wm_missing.append(f"[WATERMARK:missing] {rel}")

            if rel in ("tools/privacy_audit.py", ".github/workflows/anti-spam.yml"):
                continue
            if p.suffix.lower() == ".py":
                try:
                    for tok in tokenize.generate_tokens(io.StringIO(content).readline):
                        if tok.type == tokenize.COMMENT and AI_TRACE_COMMENT_RE.search(tok.string):
                            ai_hits.append(f"[AI_TRACE:comment] {rel}:{tok.start[0]}")
                    tree = ast.parse(content)
                    for node in ast.walk(tree):
                        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                            doc = ast.get_docstring(node, clean=False)
                            if doc and AI_TRACE_COMMENT_RE.search(doc):
                                ai_hits.append(f"[AI_TRACE:docstring] {rel}:{getattr(node, 'lineno', 1)}")
                except (SyntaxError, tokenize.TokenError):
                    pass
            else:
                for i, ln in enumerate(content.splitlines(), 1):
                    if ln.lstrip().startswith(("#", ";")) and AI_TRACE_COMMENT_RE.search(ln):
                        ai_hits.append(f"[AI_TRACE:comment] {rel}:{i}")
    return covered_files, total_files, wm_missing, ai_hits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PEP HUD pre-push privacy and compliance scanner")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--zip", dest="zips", action="append", type=Path, default=[])
    args = parser.parse_args(argv)

    root_resolved = args.root.resolve()
    findings = scan_workspace(root_resolved)
    for zp in args.zips:
        findings.extend(scan_zip_archive(zp))

    wm_ok, wm_total, wm_missing, ai_hits = scan_watermarks_and_ai_traces(root_resolved)
    wm_pct = (100.0 * wm_ok / wm_total) if wm_total > 0 else 100.0

    print(f"PRIVACY_LEAKS={len(findings)}")
    print(f"WATERMARK_COVERAGE={wm_pct:.0f}% ({wm_ok}/{wm_total})")
    print(f"AI_TRACES={len(ai_hits)}")
    all_failures = findings + wm_missing + ai_hits
    for item in all_failures:
        print(f"FAIL {item}")
    if not all_failures:
        print("PASS privacy & copyright gate: 0 leaks across source and archives")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
