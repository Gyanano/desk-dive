param(
    [switch]$NoRuntime,
    [switch]$Zip,
    [switch]$Installer
)
$ErrorActionPreference = 'Stop'

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$distDir = Join-Path $repoRoot 'dist\DeskDive'
$goBin = (Get-Command go -ErrorAction SilentlyContinue).Source
if (-not $goBin -and (Test-Path 'C:\Program Files\Go\bin\go.exe')) {
    $goBin = 'C:\Program Files\Go\bin\go.exe'
}
if (-not $goBin) { throw 'Go compiler not found. Install GoLang.Go via winget.' }
$env:PATH = (Split-Path $goBin) + ';' + $env:PATH

# 1. Build native C++20 desk_native.dll + stage sherpa/onnxruntime/WebView2Loader DLLs.
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $repoRoot 'native\build.ps1')
if ($LASTEXITCODE) { throw 'Native build failed' }

# 2. Download CPU voice models if missing (unless -NoRuntime).
if (-not $NoRuntime) {
    $asrModel = Join-Path $repoRoot '.runtime\sensevoice\model.int8.onnx'
    $vadModel = Join-Path $repoRoot '.runtime\silero_vad_16k_op15.onnx'
    if (-not ((Test-Path -LiteralPath $asrModel) -and (Test-Path -LiteralPath $vadModel))) {
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $repoRoot 'tools\download-models.ps1')
        if ($LASTEXITCODE) { throw 'Voice model download failed' }
    }
}

# 3. Build embedded TypeScript monochrome Skydive UI.
Push-Location -LiteralPath (Join-Path $repoRoot 'web')
try {
    if (-not (Test-Path 'node_modules')) {
        & npm install --no-audit --no-fund
        if ($LASTEXITCODE) { throw 'npm install failed' }
    }
    & npm run build
    if ($LASTEXITCODE) { throw 'Vite UI build failed' }
} finally {
    Pop-Location
}

# 4. Compile embedded icon + PerMonitorV2 manifest into .syso via Go-native rsrc.
$icoSrc = Join-Path $repoRoot 'assets\desk_dive.ico'
$cmdDir = Join-Path $repoRoot 'cmd\desk-dive'
$sysoPath = Join-Path $cmdDir 'resource_windows_amd64.syso'
if (Test-Path -LiteralPath $sysoPath) {
    Remove-Item -LiteralPath $sysoPath -Force -ErrorAction SilentlyContinue
}
if (Test-Path -LiteralPath $icoSrc) {
    try {
        & go run github.com/akavel/rsrc@v0.10.2 -arch amd64 -ico $icoSrc -manifest (Join-Path $cmdDir 'desk-dive.manifest') -o $sysoPath
        if ($LASTEXITCODE -ne 0 -and (Test-Path -LiteralPath $sysoPath)) {
            Remove-Item -LiteralPath $sysoPath -Force -ErrorAction SilentlyContinue
        }
    } catch {
        Write-Warning "Skipping embedded .syso icon: $_"
    }
}

# 5. Build DeskDive.exe (CGO_ENABLED=0, windowsgui).
if (Test-Path -LiteralPath $distDir) {
    Remove-Item -LiteralPath $distDir -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $distDir | Out-Null

$env:CGO_ENABLED = '0'
Push-Location -LiteralPath $repoRoot
try {
    & go build -ldflags='-s -w -H=windowsgui' -o (Join-Path $distDir 'DeskDive.exe') '.\cmd\desk-dive'
    if ($LASTEXITCODE) { throw 'Go build failed' }
} finally {
    Pop-Location
}

# 6. Stage runtime DLLs, icon, minimal config, .env.example, and optional .runtime voice models.
foreach ($dll in @('desk_native.dll', 'sherpa-onnx-c-api.dll', 'onnxruntime.dll', 'WebView2Loader.dll')) {
    Copy-Item -LiteralPath (Join-Path $repoRoot "bin\$dll") -Destination (Join-Path $distDir $dll) -Force
}
if (Test-Path -LiteralPath $icoSrc) {
    Copy-Item -LiteralPath $icoSrc -Destination (Join-Path $distDir 'desk_dive.ico') -Force
}
Copy-Item -LiteralPath (Join-Path $repoRoot 'config.yaml') -Destination (Join-Path $distDir 'config.yaml') -Force
Copy-Item -LiteralPath (Join-Path $repoRoot '.env.example') -Destination (Join-Path $distDir '.env.example') -Force

if (-not $NoRuntime) {
    $rtSrc = Join-Path $repoRoot '.runtime'
    $rtDst = Join-Path $distDir '.runtime'
    if (Test-Path -LiteralPath $rtSrc) {
        New-Item -ItemType Directory -Force -Path $rtDst | Out-Null
        if (Test-Path -LiteralPath (Join-Path $rtSrc 'sensevoice')) {
            Copy-Item -LiteralPath (Join-Path $rtSrc 'sensevoice') -Destination (Join-Path $rtDst 'sensevoice') -Recurse -Force
        }
        if (Test-Path -LiteralPath (Join-Path $rtSrc 'silero_vad_16k_op15.onnx')) {
            Copy-Item -LiteralPath (Join-Path $rtSrc 'silero_vad_16k_op15.onnx') -Destination (Join-Path $rtDst 'silero_vad_16k_op15.onnx') -Force
        }
    }
}

# Strict privacy hygiene assertion.
if (Test-Path -LiteralPath (Join-Path $distDir '.env')) {
    throw 'Privacy check failed: .env must never be bundled into dist\DeskDive!'
}
if (Test-Path -LiteralPath (Join-Path $distDir 'logs')) {
    throw 'Privacy check failed: logs\ must never be bundled into dist\DeskDive!'
}

Write-Host "Built DeskDive at: $(Join-Path $distDir 'DeskDive.exe')"

if ($Zip) {
    $zipPath = Join-Path $repoRoot 'dist\DeskDive-win64-portable.zip'
    if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
    Compress-Archive -Path (Join-Path $distDir '*') -DestinationPath $zipPath -Force
    Write-Host "Created portable zip at: $zipPath"
}

if ($Installer) {
    $iscc = (Get-Command iscc -ErrorAction SilentlyContinue).Source
    if (-not $iscc) {
        foreach ($c in @(
            'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
            'C:\Program Files\Inno Setup 6\ISCC.exe',
            (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
        )) {
            if (Test-Path -LiteralPath $c) { $iscc = $c; break }
        }
    }
    if ($iscc) {
        & $iscc (Join-Path $repoRoot 'installer\DeskDive.iss')
        if ($LASTEXITCODE) { throw 'Inno Setup build failed' }
        Write-Host "Created installer at: $(Join-Path $repoRoot 'dist\DeskDive-Setup.exe')"
    } else {
        Write-Warning 'Inno Setup (ISCC.exe) not found. Install via: winget install JRSoftware.InnoSetup'
    }
}
