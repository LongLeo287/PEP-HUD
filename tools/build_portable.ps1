# PEP HUD - Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
param(
    [ValidateSet('unified', 'all')]
    [string]$Edition = 'unified',
    [string]$Python = '',
    [switch]$WriteChecksumsOnly,
    [switch]$LangPacksOnly,
    [switch]$RepackageOnly,
    [string]$SignedRootDir = '',
    [string]$OutDir = ''
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$version = '1.0.6'

if ([string]::IsNullOrWhiteSpace($Python)) {
    $Python = Join-Path $root '.ocr-venv\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $Python)) {
    throw "Project Python missing: $Python"
}
$Python = (Resolve-Path -LiteralPath $Python).Path
$distDir = if ([string]::IsNullOrWhiteSpace($OutDir)) { Join-Path $root 'dist' } else { $OutDir }
New-Item -ItemType Directory -Force -Path $distDir | Out-Null

function Write-Sha256Sums {
    $sumsPath = Join-Path $distDir 'SHA256SUMS.txt'
    $targets = @()
    $targets += @(Get-ChildItem -LiteralPath $distDir -Filter "PEP-HUD-v$version-win64-Setup.exe" -File -ErrorAction SilentlyContinue)
    $targets += @(Get-ChildItem -LiteralPath $distDir -Filter "PEP-HUD-v$version-win64-portable.zip" -File -ErrorAction SilentlyContinue)
    $targets += @(Get-ChildItem -LiteralPath $distDir -Filter "PEP-HUD-v$version-sbom.cdx.json" -File -ErrorAction SilentlyContinue)
    $targets += @(Get-ChildItem -LiteralPath $distDir -Filter "PEP-HUD-catalog-v$version.zip" -File -ErrorAction SilentlyContinue)
    $targets += @(Get-ChildItem -LiteralPath $distDir -Filter "PEP-HUD-langpack-*-v$version.zip" -File -ErrorAction SilentlyContinue)
    $targets += @(Get-ChildItem -LiteralPath $distDir -Filter "lang-packs-manifest.json" -File -ErrorAction SilentlyContinue)
    $targets = @($targets | Sort-Object Name)
    if ($targets.Count -eq 0) {
        throw "No release archives found in $distDir to hash."
    }
    $lines = foreach ($item in $targets) {
        $hash = (Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        "$hash  $($item.Name)"
    }
    [System.IO.File]::WriteAllText($sumsPath, ($lines -join "`n") + "`n", [System.Text.UTF8Encoding]::new($false))
    Write-Output "PASS wrote $sumsPath ($($targets.Count) entries)"
    Get-Content -LiteralPath $sumsPath
}

function Build-LanguagePacks {
    Write-Output "=== Building PEP HUD v$version On-Demand Language Packs + Manifest ==="
    & $Python -X utf8 -c @'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
out_dir = pathlib.Path(sys.argv[2])
version = sys.argv[3]
sys.path.insert(0, str(root))
from fishing_intelligence.lang_packs import build_lang_packs_manifest

manifest = build_lang_packs_manifest(root, output_dir=out_dir, version=version, build_zips=True)
packs = manifest['packs']
print('Built', len(packs), 'language pack ZIPs + lang-packs-manifest.json in', out_dir)
for pid, info in sorted(packs.items()):
    arc = info['archive']
    sz = info['size']
    sh = info['sha256'][:16]
    print(f'  {arc:45s}  {sz:10,d} B  sha256={sh}...')
cat = manifest.get('catalog')
if cat:
    c_arc = cat['archive']
    c_sz = cat['size']
    c_sh = cat['sha256'][:16]
    c_ent = cat['entity_count']
    print(f'  {c_arc:45s}  {c_sz:10,d} B  sha256={c_sh}... (entities={c_ent})')
'@ $root $distDir $version
    if ($LASTEXITCODE -ne 0) {
        throw "Language pack build failed"
    }
}

function Compress-PortableBundle {
    param(
        [Parameter(Mandatory = $true)][string]$BundleDir,
        [Parameter(Mandatory = $true)][string]$ZipPath
    )

    if (Test-Path -LiteralPath $ZipPath) {
        Remove-Item -LiteralPath $ZipPath -Force
    }
    & $Python -X utf8 -c @"
import pathlib, sys, zipfile

bundle = pathlib.Path(sys.argv[1])
out_zip = pathlib.Path(sys.argv[2])
top_name = bundle.name
with zipfile.ZipFile(out_zip, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
    for item in sorted(bundle.rglob('*')):
        if item.is_file():
            arcname = f'{top_name}/{item.relative_to(bundle).as_posix()}'
            zf.write(item, arcname)
print(f'Created {out_zip} ({out_zip.stat().st_size:,} bytes / {out_zip.stat().st_size / (1024*1024):.2f} MiB)')
"@ $BundleDir $ZipPath
    if ($LASTEXITCODE -ne 0) {
        throw "ZIP packaging failed for unified portable bundle"
    }
}

if ($WriteChecksumsOnly) {
    Write-Sha256Sums
    return
}

if ($LangPacksOnly) {
    Build-LanguagePacks
    Write-Sha256Sums
    return
}

if ($RepackageOnly) {
    Write-Output "=== Repackaging PEP HUD v$version Unified Portable ==="
    $pyiDist = Join-Path $root 'build\pyi-dist-unified'
    $bundleDir = Join-Path $pyiDist "PEP-HUD-v$version-win64"
    if (-not (Test-Path -LiteralPath $bundleDir)) {
        $fallback = Get-ChildItem -LiteralPath $pyiDist -Directory -Filter 'PEP-HUD-v*-win64*' -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($fallback) {
            $bundleDir = $fallback.FullName
        } else {
            throw "Staged bundle directory missing under $pyiDist"
        }
    }
    $targetExe = Join-Path $bundleDir 'PEP-HUD.exe'
    if (-not [string]::IsNullOrWhiteSpace($SignedRootDir)) {
        $signedExe = Join-Path $SignedRootDir 'portable\PEP-HUD.exe'
        if (-not (Test-Path -LiteralPath $signedExe)) {
            $altSigned = Join-Path $SignedRootDir 'PEP-HUD.exe'
            if (Test-Path -LiteralPath $altSigned) {
                $signedExe = $altSigned
            } else {
                throw "Signed executable missing: $signedExe"
            }
        }
        $srcHash = (Get-FileHash -LiteralPath $signedExe -Algorithm SHA256).Hash.ToLowerInvariant()
        Copy-Item -LiteralPath $signedExe -Destination $targetExe -Force
        $dstHash = (Get-FileHash -LiteralPath $targetExe -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($srcHash -ne $dstHash) {
            throw "Signed executable copy hash mismatch ($srcHash != $dstHash)"
        }
        Write-Output "Replaced $targetExe with signed binary (SHA-256: $dstHash)"
    }
    if (-not (Test-Path -LiteralPath $targetExe)) {
        throw "Expected PEP-HUD.exe missing in $bundleDir"
    }
    $zipPath = Join-Path $distDir "PEP-HUD-v$version-win64-portable.zip"
    Compress-PortableBundle -BundleDir $bundleDir -ZipPath $zipPath
    Write-Sha256Sums
    return
}

Build-LanguagePacks

Write-Output "=== Building PEP HUD v$version Unified Portable (VI + EN Built-in) ==="
$stageDir = Join-Path $root 'build\portable-stage-unified'
if (Test-Path -LiteralPath $stageDir) {
    Remove-Item -LiteralPath $stageDir -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $stageDir | Out-Null

& $Python -X utf8 -c @"
import hashlib, json, pathlib, shutil, sys

root = pathlib.Path(sys.argv[1])
stage = pathlib.Path(sys.argv[2])
dist_dir = pathlib.Path(sys.argv[3])
version = sys.argv[4]

(stage / 'edition.json').write_text(
    json.dumps({'edition': 'unified', 'version': version}, indent=2) + '\n',
    encoding='utf-8',
)

# 0. Embedded offline copy of lang-packs-manifest.json & CHANGELOG.md
manifest_src = dist_dir / 'lang-packs-manifest.json'
assert manifest_src.is_file(), f'missing generated manifest: {manifest_src}'
shutil.copy2(manifest_src, stage / 'lang-packs-manifest.json')
shutil.copy2(root / 'CHANGELOG.md', stage / 'CHANGELOG.md')

# 1. Read-only bundled 15-language catalog
cat_dst = stage / 'catalog_data'
cat_dst.mkdir(parents=True, exist_ok=True)
for fname in ('catalog.sqlite3', 'source-manifest.json'):
    shutil.copy2(root / 'fishing_intelligence' / 'catalog_data' / fname, cat_dst / fname)

# 2. Bundle ALL 15 tiny UI locale packs (so App UI + Overlays switch to any of the 15 languages instantly offline)
loc_dst = stage / 'locales'
loc_dst.mkdir(parents=True, exist_ok=True)
all_locale_codes = ('de', 'en', 'es', 'fr', 'id', 'it', 'ja', 'ko', 'pt', 'ru', 'th', 'tr', 'vi', 'zh-CN', 'zh-TW')
for code in all_locale_codes:
    shutil.copy2(root / 'fishing_intelligence' / 'locales' / f'{code}.json', loc_dst / f'{code}.json')

# 3. Verified PP-OCRv5 detector + Latin recognizer ONNX models, plus full recognizer SHA-256 manifest
#    so on-demand OCR models downloaded into <data_dir>/lang_packs/ocr/ verify strictly against pinned hashes.
ocr_src = root / 'models' / 'ocr'
ocr_dst = stage / 'models' / 'ocr'
ocr_dst.mkdir(parents=True, exist_ok=True)
full_manifest = json.loads((ocr_src / 'manifest.json').read_text(encoding='utf-8'))
for meta_file in ('LICENSE.txt', 'NOTICE.md'):
    shutil.copy2(ocr_src / meta_file, ocr_dst / meta_file)

det = full_manifest['artifacts']['detector']
det_src = ocr_src / det['filename']
assert hashlib.sha256(det_src.read_bytes()).hexdigest() == det['sha256'], 'detector sha256 mismatch'
shutil.copy2(det_src, ocr_dst / det['filename'])

lat_art = full_manifest['recognizers']['latin']
lat_src = ocr_src / lat_art['filename']
assert hashlib.sha256(lat_src.read_bytes()).hexdigest() == lat_art['sha256'], 'latin recognizer sha256 mismatch'
shutil.copy2(lat_src, ocr_dst / lat_art['filename'])

# Preserve full recognizer hash table + all 15 language mappings in manifest.json (metadata only)
unified_ocr_manifest = dict(full_manifest)
unified_ocr_manifest['edition'] = 'unified'
unified_ocr_manifest['recognizer_language'] = 'latin'
(ocr_dst / 'manifest.json').write_text(
    json.dumps(unified_ocr_manifest, indent=2, ensure_ascii=False) + '\n',
    encoding='utf-8',
)

# 4. Open-source assets: branding, icons, and built-in SIL OFL 1.1 VI/EN fonts ONLY (ZERO vi-vn.ttf, ZERO CJK TTC!)
assets_src = root / 'assets'
assets_dst = stage / 'assets'
assets_dst.mkdir(parents=True, exist_ok=True)
asset_manifest = json.loads((assets_src / 'manifest.json').read_text(encoding='utf-8'))
shutil.copy2(manifest_src, assets_dst / 'lang-packs-manifest.json')
(assets_dst / 'manifest.json').write_text(
    json.dumps(asset_manifest, ensure_ascii=False, separators=(',', ':')) + '\n',
    encoding='utf-8',
)
shutil.copytree(assets_src / 'branding', assets_dst / 'branding')
fonts_dst = assets_dst / 'fonts'
fonts_dst.mkdir(parents=True, exist_ok=True)
for font_file in ('BeVietnamPro-Regular.ttf', 'BeVietnamPro-Medium.ttf', 'NotoSans-Regular.ttf', 'NotoSansThai-Regular.ttf', 'OFL.txt', 'OFL-Noto.txt'):
    shutil.copy2(assets_src / 'fonts' / font_file, fonts_dst / font_file)
shutil.copytree(assets_src / 'icons', assets_dst / 'icons')

assert not (fonts_dst / 'vi-vn.ttf').exists(), 'vi-vn.ttf must NEVER be staged!'
assert not (fonts_dst / 'NotoSansCJK-Regular.ttc').exists(), 'CJK font must NOT be staged in unified base ZIP!'
assert not (ocr_dst / 'ch_PP-OCRv5_rec_mobile.onnx').exists(), 'CJK OCR must NOT be staged in unified base ZIP!'
assert sorted(p.name for p in loc_dst.glob('*.json')) == sorted(f'{c}.json' for c in all_locale_codes), 'All 15 UI locale packs must be bundled!'
print(f'Staged unified portable build cleanly in {stage}')
"@ $root $stageDir $distDir $version
if ($LASTEXITCODE -ne 0) { throw "Staging failed for unified portable build" }

$env:PEP_HUD_EDITION = 'unified'
$env:PEP_HUD_VERSION = $version
$env:PEP_HUD_STAGE_DIR = $stageDir
$pyiWork = Join-Path $root 'build\pyi-unified'
$pyiDist = Join-Path $root 'build\pyi-dist-unified'
if (Test-Path -LiteralPath $pyiDist) { Remove-Item -LiteralPath $pyiDist -Recurse -Force }

& $Python -m PyInstaller --noconfirm --clean --workpath $pyiWork --distpath $pyiDist (Join-Path $root 'packaging\pep_hud.spec')
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed for unified portable build" }

$bundleDir = Join-Path $pyiDist "PEP-HUD-v$version-win64"
if (-not (Test-Path -LiteralPath (Join-Path $bundleDir 'PEP-HUD.exe'))) {
    throw "Expected PEP-HUD.exe missing in $bundleDir"
}

foreach ($doc in @('LICENSE', 'THIRD_PARTY_NOTICES.md', 'CODE_SIGNING_POLICY.md', 'README.md', 'CHANGELOG.md')) {
    Copy-Item -LiteralPath (Join-Path $root $doc) -Destination (Join-Path $bundleDir $doc) -Force
}

$zipPath = Join-Path $distDir "PEP-HUD-v$version-win64-portable.zip"
Compress-PortableBundle -BundleDir $bundleDir -ZipPath $zipPath

Write-Sha256Sums
