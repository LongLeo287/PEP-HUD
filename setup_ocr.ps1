# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
param(
    [switch]$IncludeCjk
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$venv = Join-Path $root '.ocr-venv'
$python = Join-Path $venv 'Scripts\python.exe'
$modelDir = Join-Path $root 'models\ocr'

if (-not (Test-Path $python)) {
    python -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "Could not create $venv" }
}
$packages = @(
    # PEP 517 metadata and bdist_wheel must come from this project-local venv.
    'setuptools>=68,<81', 'wheel>=0.42,<1', 'tzdata>=2024.1',
    'Pillow>=10,<14', 'rapidocr==3.10.0', 'onnxruntime==1.26.0',
    'winrt-Windows.Media.Ocr==3.2.1', 'winrt-Windows.Globalization==3.2.1',
    'winrt-Windows.Graphics.Imaging==3.2.1', 'winrt-Windows.Storage.Streams==3.2.1',
    'winrt-Windows.Foundation==3.2.1', 'winrt-Windows.Foundation.Collections==3.2.1'
)
& $python -m pip install @packages
if ($LASTEXITCODE -ne 0) { throw 'Local OCR dependency install failed' }

# RapidOCR already provides numpy and the headless cv2 implementation used by
# windows-capture. Install its wheel without adding a second OpenCV provider.
& $python -m pip install --no-deps 'windows-capture==2.0.1'
if ($LASTEXITCODE -ne 0) { throw 'Windows Graphics Capture dependency install failed' }

# Install the package itself after its build tools are present. This creates
# the documented console entry points in the same venv used for diagnostics;
# --no-deps keeps optional OCR dependencies explicit above.
& $python -m pip install --no-deps $root
if ($LASTEXITCODE -ne 0) { throw 'PEP HUD package install failed' }

$manifest = Get-Content -Raw -LiteralPath (Join-Path $modelDir 'manifest.json') | ConvertFrom-Json
$ProgressPreference = 'SilentlyContinue'
$toDownload = @($manifest.artifacts.PSObject.Properties.Value)
if ($IncludeCjk -and $manifest.recognizers) {
    $toDownload += @($manifest.recognizers.PSObject.Properties.Value)
}
$seenFiles = @{}
foreach ($artifact in $toDownload) {
    if ($seenFiles.ContainsKey($artifact.filename)) { continue }
    $seenFiles[$artifact.filename] = $true
    if ([IO.Path]::GetFileName($artifact.filename) -ne $artifact.filename) {
        throw "Invalid OCR model filename: $($artifact.filename)"
    }
    $destination = Join-Path $modelDir $artifact.filename
    if ((Test-Path -LiteralPath $destination) -and
        (Get-FileHash -Algorithm SHA256 -LiteralPath $destination).Hash -eq $artifact.sha256) {
        continue
    }
    $expectedDownloadSha = if ($artifact.PSObject.Properties.Name -contains 'upstream_sha256' -and $artifact.upstream_sha256) {
        $artifact.upstream_sha256
    } else {
        $artifact.sha256
    }
    $download = Join-Path $modelDir ([guid]::NewGuid().ToString() + '.partial')
    try {
        Invoke-WebRequest -UseBasicParsing -Uri $artifact.url -OutFile $download
        if ((Get-FileHash -Algorithm SHA256 -LiteralPath $download).Hash -ne $expectedDownloadSha) {
            throw "SHA-256 mismatch for $($artifact.filename)"
        }
        Move-Item -LiteralPath $download -Destination $destination -Force
        if ($expectedDownloadSha -ne $artifact.sha256) {
            & $python (Join-Path $root 'tools\optimize_ocr_fp16b.py') --model-dir $modelDir --apply
            if ($LASTEXITCODE -ne 0) { throw "FP16-B optimization failed for $($artifact.filename)" }
        }
    } finally {
        if (Test-Path -LiteralPath $download) { Remove-Item -LiteralPath $download }
    }
}

Push-Location -LiteralPath $root
try {
    & $python -m fishing_intelligence.live --ocr-diagnostics
    if ($LASTEXITCODE -ne 0) { throw 'Local OCR is unavailable' }
} finally {
    Pop-Location
}
