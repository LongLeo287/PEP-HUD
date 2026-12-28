# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
<#
.SYNOPSIS
    Build PEP HUD Official Inno Setup Installer (PEP-HUD-v<ver>-win64-Setup.exe) from staged PyInstaller output.
#>
param(
    [string]$Version = '1.0.4',
    [string]$SourceDir = '',
    [string]$OutDir = '',
    [string]$IsccPath = '',
    [switch]$UpdateChecksums
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$distDir = if ([string]::IsNullOrWhiteSpace($OutDir)) { Join-Path $root 'dist' } else { $OutDir }
New-Item -ItemType Directory -Force -Path $distDir | Out-Null

if ([string]::IsNullOrWhiteSpace($SourceDir)) {
    $SourceDir = Join-Path $root "build\pyi-dist-unified\PEP-HUD-v$Version-win64"
}
if (-not (Test-Path -LiteralPath (Join-Path $SourceDir 'PEP-HUD.exe'))) {
    throw "PyInstaller bundle missing PEP-HUD.exe at: $SourceDir (run tools\build_portable.ps1 first)"
}

if ([string]::IsNullOrWhiteSpace($IsccPath)) {
    $candidates = @(
        (Get-Command ISCC.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source),
        "${env:LOCALAPPDATA}\Programs\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles}\Inno Setup 6\ISCC.exe"
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
    $IsccPath = $candidates | Select-Object -First 1
}
if ([string]::IsNullOrWhiteSpace($IsccPath) -or -not (Test-Path -LiteralPath $IsccPath)) {
    throw "Inno Setup 6 compiler (ISCC.exe) not found. Install JRSoftware.InnoSetup or pass -IsccPath."
}

$issPath = Join-Path $root 'packaging\pep_hud_setup.iss'
if (-not (Test-Path -LiteralPath $issPath)) {
    throw "Inno Setup script missing: $issPath"
}

Write-Output "=== Building PEP HUD v$Version Official Inno Setup Installer (LZMA2/ultra64) ==="
Write-Output "  ISCC     : $IsccPath"
Write-Output "  SourceDir: $SourceDir"
Write-Output "  OutDir   : $distDir"

& $IsccPath `
    "/DMyAppVersion=$Version" `
    "/DMySourceDir=$SourceDir" `
    "/DMyOutputDir=$distDir" `
    $issPath

if ($LASTEXITCODE -ne 0) {
    throw "ISCC.exe failed with exit code $LASTEXITCODE"
}

$setupExe = Join-Path $distDir "PEP-HUD-v$Version-win64-Setup.exe"
if (-not (Test-Path -LiteralPath $setupExe)) {
    throw "Expected installer missing after ISCC build: $setupExe"
}
$sz = (Get-Item -LiteralPath $setupExe).Length
$hash = (Get-FileHash -LiteralPath $setupExe -Algorithm SHA256).Hash.ToLowerInvariant()
Write-Output ("Created {0} ({1:N0} bytes / {2:N2} MiB) sha256={3}" -f $setupExe, $sz, ($sz / 1MB), $hash)

if ($UpdateChecksums) {
    & (Join-Path $root 'tools\build_portable.ps1') -Edition unified -WriteChecksumsOnly -OutDir $distDir
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to refresh SHA256SUMS.txt"
    }
}
