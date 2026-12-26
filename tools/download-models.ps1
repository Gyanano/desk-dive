$ErrorActionPreference = 'Stop'
$root = Join-Path $PSScriptRoot '..\.runtime'
$destDir = Join-Path $root 'sensevoice'
$modelPath = Join-Path $destDir 'model.int8.onnx'
$tokensPath = Join-Path $destDir 'tokens.txt'
$vadPath = Join-Path $root 'silero_vad_16k_op15.onnx'
$vadHash = '59892301a48e373121ff29ef512598b4e5ff7ebba1a461e05d490fb3c21b354b'

New-Item -ItemType Directory -Force -Path $root | Out-Null
New-Item -ItemType Directory -Force -Path $destDir | Out-Null

# 1. Silero VAD v6.3 ONNX (~2 MB, CPU-only)
if (-not (Test-Path -LiteralPath $vadPath)) {
    Write-Host "Downloading silero_vad_16k_op15.onnx ..."
    $vadUrl = 'https://raw.githubusercontent.com/snakers4/silero-vad/v6.3/src/silero_vad/data/silero_vad_16k_op15.onnx'
    curl.exe --fail --location --silent --show-error --retry 3 --connect-timeout 20 --speed-limit 1024 --speed-time 60 -o "$vadPath.part" $vadUrl
    if ($LASTEXITCODE) { throw "Download failed for silero_vad_16k_op15.onnx" }
    if ((Get-FileHash -LiteralPath "$vadPath.part").Hash.ToLower() -ne $vadHash) {
        Remove-Item -LiteralPath "$vadPath.part" -Force -ErrorAction SilentlyContinue
        throw "Hash mismatch for silero_vad_16k_op15.onnx"
    }
    Move-Item -LiteralPath "$vadPath.part" -Destination $vadPath -Force
    Write-Host "Installed silero_vad_16k_op15.onnx"
} else {
    Write-Host "Silero VAD already installed at $vadPath"
}

# 2. SenseVoiceSmall INT8 (~228 MB, CPU-only)
if ((Test-Path -LiteralPath $modelPath) -and (Test-Path -LiteralPath $tokensPath)) {
    Write-Host "SenseVoiceSmall INT8 already installed at $destDir"
    exit 0
}

$archiveName = 'sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2'
$archivePath = Join-Path $root $archiveName
$url = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/$archiveName"

if (-not (Test-Path -LiteralPath $archivePath)) {
    Write-Host "Downloading $archiveName ..."
    curl.exe --fail --location --silent --show-error --retry 3 --connect-timeout 20 --speed-limit 1024 --speed-time 60 -C - -o "$archivePath.part" $url
    if ($LASTEXITCODE) { throw "Download failed for $archiveName" }
    Move-Item -LiteralPath "$archivePath.part" -Destination $archivePath
}

Write-Host "Extracting SenseVoiceSmall INT8 ..."
$tempDir = Join-Path $root '_sensevoice_extract'
if (Test-Path -LiteralPath $tempDir) { Remove-Item -Recurse -Force -LiteralPath $tempDir }
New-Item -ItemType Directory -Force -Path $tempDir | Out-Null

tar.exe -xjf $archivePath -C $tempDir
if ($LASTEXITCODE) { throw "Extraction failed for $archiveName" }

$inner = Get-ChildItem -LiteralPath $tempDir -Directory | Select-Object -First 1
if (-not $inner) { throw "Unexpected archive layout" }
Copy-Item -LiteralPath (Join-Path $inner.FullName 'model.int8.onnx') -Destination $modelPath -Force
Copy-Item -LiteralPath (Join-Path $inner.FullName 'tokens.txt') -Destination $tokensPath -Force
Remove-Item -Recurse -Force -LiteralPath $tempDir
Write-Host "Installed SenseVoiceSmall INT8 to $destDir"

