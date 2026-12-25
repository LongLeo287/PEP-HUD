# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
<#
.SYNOPSIS
    Build PEP HUD v1.0.3 Portable Windows x64 Editions (Latin & CJK/Non-Latin).
#>
param(
    [ValidateSet('latin', 'cjk', 'all')]
    [string]$Edition = 'latin',
    [string]$Python = '',
    [switch]$WriteChecksumsOnly,
    [switch]$RepackageOnly,
    [string]$SignedRootDir = ''
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$version = '1.0.3'

if ([string]::IsNullOrWhiteSpace($Python)) {
    $Python = Join-Path $root '.ocr-venv\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $Python)) {
    throw "Project Python missing: $Python"
}
$Python = (Resolve-Path -LiteralPath $Python).Path
$distDir = Join-Path $root 'dist'
New-Item -ItemType Directory -Force -Path $distDir | Out-Null

function Write-Sha256Sums {
    $sumsPath = Join-Path $distDir 'SHA256SUMS.txt'
    $zips = @(Get-ChildItem -LiteralPath $distDir -Filter "PEP-HUD-v$version-win64-*-portable.zip" -File | Sort-Object Name)
    if ($zips.Count -eq 0) {
        throw "No portable ZIP archives found in $distDir to hash."
    }
    $lines = foreach ($z in $zips) {
        $hash = (Get-FileHash -LiteralPath $z.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        "$hash  $($z.Name)"
    }
    [System.IO.File]::WriteAllText($sumsPath, ($lines -join "`n") + "`n", [System.Text.UTF8Encoding]::new($false))
    Write-Output "PASS wrote $sumsPath"
    Get-Content -LiteralPath $sumsPath
}

function Compress-PortableBundle {
    param(
        [Parameter(Mandatory = $true)][string]$BundleDir,
        [Parameter(Mandatory = $true)][string]$ZipPath,
        [Parameter(Mandatory = $true)][string]$EditionLabel
    )

    if (Test-Path -LiteralPath $ZipPath) {
        Remove-Item -LiteralPath $ZipPath -Force
    }
    & $Python -X utf8 -c @"
import pathlib, sys, zipfile

bundle = pathlib.Path(sys.argv[1])
out_zip = pathlib.Path(sys.argv[2])
top_name = bundle.name
with zipfile.ZipFile(out_zip, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
    for item in sorted(bundle.rglob('*')):
        if item.is_file():
            arcname = f'{top_name}/{item.relative_to(bundle).as_posix()}'
            zf.write(item, arcname)
print(f'Created {out_zip} ({out_zip.stat().st_size / (1024*1024):.2f} MiB)')
"@ $BundleDir $ZipPath
    if ($LASTEXITCODE -ne 0) {
        throw "ZIP packaging failed for $EditionLabel"
    }
}

if ($WriteChecksumsOnly) {
    Write-Sha256Sums
    return
}

$editions = if ($Edition -eq 'all') { @('latin', 'cjk') } else { @($Edition) }

if ($RepackageOnly) {
    foreach ($ed in $editions) {
        Write-Output "=== Repackaging PEP HUD v$version Portable ($ed) ==="
        $pyiDist = Join-Path $root "build\pyi-dist-$ed"
        $bundleDir = Join-Path $pyiDist "PEP-HUD-v$version-win64-$ed"
        if (-not (Test-Path -LiteralPath $bundleDir)) {
            $fallback = Get-ChildItem -LiteralPath $pyiDist -Directory -Filter "PEP-HUD-v*-win64-$ed" -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($fallback) {
                $bundleDir = $fallback.FullName
            } else {
                throw "Staged bundle directory missing for $ed under $pyiDist"
            }
        }
        $targetExe = Join-Path $bundleDir 'PEP-HUD.exe'
        if (-not [string]::IsNullOrWhiteSpace($SignedRootDir)) {
            $signedExe = Join-Path $SignedRootDir "$ed\PEP-HUD.exe"
            if (-not (Test-Path -LiteralPath $signedExe)) {
                throw "Signed executable missing: $signedExe"
            }
            $srcHash = (Get-FileHash -LiteralPath $signedExe -Algorithm SHA256).Hash.ToLowerInvariant()
            Copy-Item -LiteralPath $signedExe -Destination $targetExe -Force
            $dstHash = (Get-FileHash -LiteralPath $targetExe -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($srcHash -ne $dstHash) {
                throw "Signed executable copy hash mismatch for $ed ($srcHash != $dstHash)"
            }
            Write-Output "Replaced $targetExe with signed binary (SHA-256: $dstHash)"
        }
        if (-not (Test-Path -LiteralPath $targetExe)) {
            throw "Expected PEP-HUD.exe missing in $bundleDir"
        }
        $zipPath = Join-Path $distDir "$((Split-Path -Leaf $bundleDir))-portable.zip"
        Compress-PortableBundle -BundleDir $bundleDir -ZipPath $zipPath -EditionLabel $ed
    }
    Write-Sha256Sums
    return
}

foreach ($ed in $editions) {
    Write-Output "=== Building PEP HUD v$version Portable ($ed) ==="
    $stageDir = Join-Path $root "build\portable-stage-$ed"
    if (Test-Path -LiteralPath $stageDir) {
        Remove-Item -LiteralPath $stageDir -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $stageDir | Out-Null

    # Prepare edition-specific staged resources cleanly via Python (strictly excludes vi-vn.ttf & personal data)
    & $Python -X utf8 -c @"
import hashlib, json, pathlib, shutil, sys

root = pathlib.Path(sys.argv[1])
stage = pathlib.Path(sys.argv[2])
edition = sys.argv[3]
version = sys.argv[4]

(stage / 'edition.json').write_text(
    json.dumps({'edition': edition, 'version': version}, indent=2) + '\n',
    encoding='utf-8',
)

# 1. Read-only bundled catalog
cat_dst = stage / 'catalog_data'
cat_dst.mkdir(parents=True, exist_ok=True)
for fname in ('catalog.sqlite3', 'source-manifest.json'):
    shutil.copy2(root / 'fishing_intelligence' / 'catalog_data' / fname, cat_dst / fname)

# 2. Edition locales (CJK also bundles en.json strictly for automatic English fallback)
loc_dst = stage / 'locales'
loc_dst.mkdir(parents=True, exist_ok=True)
latin_langs = ['vi', 'en', 'es', 'id', 'fr', 'de', 'pt', 'tr', 'it']
cjk_langs = ['zh-CN', 'zh-TW', 'ja', 'ko', 'ru', 'th', 'en']
chosen_langs = latin_langs if edition == 'latin' else cjk_langs
for code in chosen_langs:
    shutil.copy2(root / 'fishing_intelligence' / 'locales' / f'{code}.json', loc_dst / f'{code}.json')

# 3. Verified PP-OCRv5 ONNX models + edition manifest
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

if edition == 'latin':
    rec_keys = ['latin']
    ed_langs = ['vi-VN', 'vi', 'en-US', 'en', 'es', 'id', 'fr', 'de', 'pt', 'tr', 'it']
    default_rec_key = 'latin'
else:
    rec_keys = ['ch', 'korean', 'eslav', 'th']
    ed_langs = ['zh-CN', 'zh-TW', 'ja', 'ja-JP', 'ko', 'ko-KR', 'ru', 'ru-RU', 'th', 'th-TH']
    default_rec_key = 'ch'

ed_recognizers = {}
for rk in rec_keys:
    art = full_manifest['recognizers'][rk]
    rsrc = ocr_src / art['filename']
    assert rsrc.is_file(), f'missing OCR model: {rsrc}'
    assert hashlib.sha256(rsrc.read_bytes()).hexdigest() == art['sha256'], f'sha256 mismatch: {rsrc}'
    shutil.copy2(rsrc, ocr_dst / art['filename'])
    ed_recognizers[rk] = art

ed_lang_map = {
    k: v for k, v in full_manifest['language_recognizers'].items()
    if v in ed_recognizers
}
ed_manifest = {
    'model': full_manifest['model'],
    'runtime': full_manifest['runtime'],
    'compression': full_manifest.get('compression'),
    'edition': edition,
    'recognizer_language': default_rec_key,
    'languages': ed_langs,
    'license': full_manifest['license'],
    'license_url': full_manifest['license_url'],
    'provenance': full_manifest['provenance'],
    'language_recognizers': ed_lang_map,
    'artifacts': {
        'detector': det,
        'recognizer': ed_recognizers[default_rec_key],
    },
    'recognizers': ed_recognizers,
}
(ocr_dst / 'manifest.json').write_text(json.dumps(ed_manifest, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')

# 4. Open-source assets (manifest, branding, edition-matched SIL OFL 1.1 fonts, 1,774 icons; ZERO vi-vn.ttf!)
assets_src = root / 'assets'
assets_dst = stage / 'assets'
assets_dst.mkdir(parents=True, exist_ok=True)
asset_manifest = json.loads((assets_src / 'manifest.json').read_text(encoding='utf-8'))
if edition == 'latin':
    asset_manifest['assets'] = {
        k: v for k, v in asset_manifest.get('assets', {}).items()
        if not (isinstance(v, dict) and v.get('kind') == 'font' and v.get('edition') == 'cjk')
    }
(assets_dst / 'manifest.json').write_text(
    json.dumps(asset_manifest, indent=2, ensure_ascii=False) + '\n',
    encoding='utf-8',
)
shutil.copytree(assets_src / 'branding', assets_dst / 'branding')
fonts_dst = assets_dst / 'fonts'
fonts_dst.mkdir(parents=True, exist_ok=True)
font_files = ['BeVietnamPro-Regular.ttf', 'BeVietnamPro-Medium.ttf', 'OFL.txt']
if edition == 'cjk':
    font_files.extend([
        'NotoSans-Regular.ttf',
        'NotoSansThai-Regular.ttf',
        'NotoSansCJK-Regular.ttc',
        'OFL-Noto.txt',
        'OFL-Noto-CJK.txt',
    ])
for font_file in font_files:
    shutil.copy2(assets_src / 'fonts' / font_file, fonts_dst / font_file)
shutil.copytree(assets_src / 'icons', assets_dst / 'icons')
assert not (fonts_dst / 'vi-vn.ttf').exists(), 'vi-vn.ttf must NEVER be staged!'
if edition == 'latin':
    assert not (fonts_dst / 'NotoSansCJK-Regular.ttc').exists(), 'CJK fonts must NOT be staged in Latin edition!'
print(f'Staged {edition} cleanly in {stage}')
"@ $root $stageDir $ed $version
    if ($LASTEXITCODE -ne 0) { throw "Staging failed for $ed" }

    $env:PEP_HUD_EDITION = $ed
    $env:PEP_HUD_VERSION = $version
    $env:PEP_HUD_STAGE_DIR = $stageDir
    $pyiWork = Join-Path $root "build\pyi-$ed"
    $pyiDist = Join-Path $root "build\pyi-dist-$ed"
    if (Test-Path -LiteralPath $pyiDist) { Remove-Item -LiteralPath $pyiDist -Recurse -Force }

    & $Python -m PyInstaller --noconfirm --clean --workpath $pyiWork --distpath $pyiDist (Join-Path $root 'packaging\pep_hud.spec')
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed for $ed" }

    $bundleDir = Join-Path $pyiDist "PEP-HUD-v$version-win64-$ed"
    if (-not (Test-Path -LiteralPath (Join-Path $bundleDir 'PEP-HUD.exe'))) {
        throw "Expected PEP-HUD.exe missing in $bundleDir"
    }

    # Include AGPL-3.0 legal & documentation files right next to PEP-HUD.exe
    foreach ($doc in @('LICENSE', 'THIRD_PARTY_NOTICES.md', 'CODE_SIGNING_POLICY.md', 'README.md', 'CHANGELOG.md')) {
        Copy-Item -LiteralPath (Join-Path $root $doc) -Destination (Join-Path $bundleDir $doc) -Force
    }

    # Package clean portable ZIP with deterministic UTF-8 archive layout
    $zipPath = Join-Path $distDir "PEP-HUD-v$version-win64-$ed-portable.zip"
    Compress-PortableBundle -BundleDir $bundleDir -ZipPath $zipPath -EditionLabel $ed
}

Write-Sha256Sums
