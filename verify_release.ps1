# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later

param(
    [string]$Python = '',
    [string]$OutputRoot = ''
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
if ([string]::IsNullOrWhiteSpace($Python)) {
    $Python = Join-Path $root '.ocr-venv\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $Python)) {
    throw "Project Python is missing: $Python. Run .\setup_ocr.ps1 or provide -Python."
}

$Python = (Resolve-Path -LiteralPath $Python).Path

function Invoke-Checked {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed ($LASTEXITCODE): $Executable $($Arguments -join ' ')"
    }
}

function Resolve-WorkspacePath {
    param([Parameter(Mandatory = $true)][string]$Path)

    if ([System.IO.Path]::IsPathRooted($Path)) {
        return [System.IO.Path]::GetFullPath($Path)
    }
    return [System.IO.Path]::GetFullPath((Join-Path -Path $root -ChildPath $Path))
}

$pythonInfo = & $Python -c "import sys; print(sys.version_info.major, sys.version_info.minor, sys.version_info.micro, sep='.')"
if ($LASTEXITCODE -ne 0) { throw 'Unable to execute project Python' }
& $Python -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'
if ($LASTEXITCODE -ne 0) { throw "Python 3.11+ is required; found $pythonInfo" }

$packagingInfo = & $Python -c "import setuptools, wheel; from wheel.bdist_wheel import bdist_wheel; print('setuptools=' + setuptools.__version__ + ' wheel=' + wheel.__version__)"
if ($LASTEXITCODE -ne 0) {
    throw "Packaging prerequisite missing in $Python; install setuptools>=68,<81 and wheel>=0.42,<1 in this venv."
}
Write-Output "PASS packaging prerequisites: $packagingInfo"

Push-Location -LiteralPath $root
try {
    Write-Output 'RUN privacy & copyright gate'
    $privacyArgs = @('-X', 'utf8', (Join-Path $root 'tools\privacy_audit.py'), '--root', $root)
    $distDir = Join-Path $root 'dist'
    if (Test-Path -LiteralPath $distDir) {
        foreach ($zp in @(Get-ChildItem -LiteralPath $distDir -Filter 'PEP-HUD-*-portable.zip' -File)) {
            $privacyArgs += @('--zip', $zp.FullName)
        }
    }
    Invoke-Checked $Python $privacyArgs
    Write-Output 'PASS privacy & copyright gate'

    $hasTests = Test-Path -LiteralPath (Join-Path $root 'tests')
    if ($hasTests) {
        Write-Output 'RUN unittest'
        Invoke-Checked $Python @('-X', 'utf8', '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-v')
        Write-Output 'PASS unittest'
    } else {
        Write-Output 'SKIP unittest (tests/ not present in clean checkout)'
    }

    Write-Output 'RUN compileall'
    $compileTargets = @('fishing_intelligence', 'tools')
    if ($hasTests) { $compileTargets = @('fishing_intelligence', 'tests', 'tools') }
    Invoke-Checked $Python (@('-m', 'compileall', '-q', '-f') + $compileTargets)
    Write-Output 'PASS compileall'

    if ([string]::IsNullOrWhiteSpace($OutputRoot)) {
        $OutputRoot = Join-Path $root '.build-check'
    }
    $OutputRoot = Resolve-WorkspacePath $OutputRoot
    New-Item -ItemType Directory -Force -Path $OutputRoot | Out-Null
    $runDir = Join-Path $OutputRoot ('release-' + (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssfffZ'))
    New-Item -ItemType Directory -Force -Path $runDir | Out-Null

    Write-Output 'RUN clean wheel build'
    Invoke-Checked $Python @('-X', 'utf8', (Join-Path $root 'tools\build_release_wheel.py'), $runDir)
    $wheels = @(Get-ChildItem -LiteralPath $runDir -Filter '*.whl' -File)
    if ($wheels.Count -ne 1) { throw "Expected exactly one new wheel in $runDir" }
    $wheel = $wheels[0]
    $digest = (Get-FileHash -LiteralPath $wheel.FullName -Algorithm SHA256).Hash
    Write-Output "PASS wheel build: $($wheel.FullName)"
    Write-Output "Wheel SHA-256: $digest"

    $installDir = Join-Path $runDir 'clean-install'
    $smokeDir = Join-Path $runDir 'smoke'
    New-Item -ItemType Directory -Path $smokeDir | Out-Null
    Write-Output 'RUN fresh venv wheel install'
    Invoke-Checked $Python @('-I', '-m', 'venv', $installDir)
    $installed = Join-Path $installDir 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $installed)) {
        $installed = Join-Path $installDir 'bin/python'
    }
    Push-Location -LiteralPath $smokeDir
    try {
        # Mirror pure-Python tzdata from the project venv into the offline smoke venv so
        # pip check and zoneinfo IANA DST conversions are verified with zero network access.
        $srcSite = (& $Python -c "import sysconfig; print(sysconfig.get_paths()['purelib'])").Trim()
        $dstSite = (& $installed -I -c "import sysconfig; print(sysconfig.get_paths()['purelib'])").Trim()
        if ($srcSite -and $dstSite -and (Test-Path -LiteralPath (Join-Path $srcSite 'tzdata'))) {
            Copy-Item -LiteralPath (Join-Path $srcSite 'tzdata') -Destination (Join-Path $dstSite 'tzdata') -Recurse -Force
            foreach ($distInfo in @(Get-ChildItem -LiteralPath $srcSite -Directory -Filter 'tzdata-*.dist-info')) {
                Copy-Item -LiteralPath $distInfo.FullName -Destination (Join-Path $dstSite $distInfo.Name) -Recurse -Force
            }
        }
        Invoke-Checked $installed @('-I', '-m', 'pip', 'install', '--no-index', '--no-deps', $wheel.FullName)
        Invoke-Checked $installed @('-I', '-m', 'pip', 'check')
        Invoke-Checked $installed @('-I', '-X', 'utf8', (Join-Path $root 'tools\check_offline_catalog.py'), $installDir, $wheel.FullName, $root)
        foreach ($module in @('app_main', 'manager_window', 'catalog', 'live', 'overlay', 'gameta_live', 'catalog_audit')) {
            Invoke-Checked $installed @('-I', '-X', 'utf8', '-m', "fishing_intelligence.$module", '--help')
        }
        $scriptDir = Split-Path -Parent $installed
        foreach ($entryPoint in @('pep-hud', 'petit-planet-catalog', 'petit-planet-live', 'petit-planet-overlay',
                                  'petit-planet-gameta-live', 'petit-planet-catalog-audit')) {
            $entryPointPath = Join-Path $scriptDir ($entryPoint + '.exe')
            if (-not (Test-Path -LiteralPath $entryPointPath)) {
                $entryPointPath = Join-Path $scriptDir $entryPoint
            }
            Invoke-Checked $entryPointPath @('--help')
        }
        $pepHudExe = Join-Path $scriptDir 'pep-hud.exe'
        if (-not (Test-Path -LiteralPath $pepHudExe)) { $pepHudExe = Join-Path $scriptDir 'pep-hud' }
        Invoke-Checked $pepHudExe @('--version')
        $nativeSmoke = "import sys, zoneinfo, fishing_intelligence as fi; from fishing_intelligence.i18n import APP_VERSION; assert fi.__version__ == APP_VERSION == '1.0.2'; assert zoneinfo.ZoneInfo('America/New_York') is not None; assert 'webview' not in sys.modules; print(f'PASS Native PEP HUD v{APP_VERSION}: zero WebView2, tzdata IANA DST ready')"
        Invoke-Checked $installed @('-I', '-X', 'utf8', '-c', $nativeSmoke)
    } finally {
        Pop-Location
    }
    Write-Output "PASS clean venv install/help: $installDir"
    Write-Output 'Live capture/OCR/overlay E2E is measured separately from packaging.'
    Write-Output "Release verification artifacts: $runDir"
} finally {
    Pop-Location
}
