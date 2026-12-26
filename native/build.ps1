$ErrorActionPreference = 'Stop'

$nativeDir = $PSScriptRoot
$repoRoot = (Resolve-Path (Join-Path $nativeDir '..')).Path
$binDir = Join-Path $repoRoot 'bin'
$sherpaStage = Join-Path $repoRoot 'third_party\sherpa'
$sherpaInclude = Join-Path $sherpaStage 'include'
$sherpaLib = Join-Path $sherpaStage 'lib'
$wv2Stage = Join-Path $repoRoot 'third_party\webview2'
$wv2Include = Join-Path $wv2Stage 'include'
$wv2Lib = Join-Path $wv2Stage 'lib'

New-Item -ItemType Directory -Force -Path $binDir, $sherpaInclude, $sherpaLib, $wv2Include, $wv2Lib | Out-Null

# Stage official sherpa-onnx C API header, import lib, and runtime DLLs if missing.
if (-not (Test-Path -LiteralPath (Join-Path $sherpaLib 'sherpa-onnx-c-api.lib'))) {
    Write-Host "Downloading official sherpa-onnx Windows x64 shared library ..."
    $sherpaVer = 'v1.12.23'
    $archiveName = "sherpa-onnx-$($sherpaVer.TrimStart('v'))-win-x64-shared.tar.bz2"
    $archivePath = Join-Path $sherpaStage $archiveName
    $tmpExt = Join-Path $sherpaStage 'extract'
    if (Test-Path -LiteralPath $tmpExt) { Remove-Item -LiteralPath $tmpExt -Recurse -Force }
    $url = "https://github.com/k2-fsa/sherpa-onnx/releases/download/$sherpaVer/$archiveName"
    curl.exe --fail --location --silent --show-error --retry 3 --connect-timeout 20 -o $archivePath $url
    if ($LASTEXITCODE) { throw "Failed to download $url" }
    New-Item -ItemType Directory -Force -Path $tmpExt | Out-Null
    tar.exe -xjf $archivePath -C $tmpExt
    if ($LASTEXITCODE) { throw "Failed to extract $archiveName" }
    $inner = Get-ChildItem -LiteralPath $tmpExt -Directory | Select-Object -First 1
    $dstApiDir = Join-Path $sherpaInclude 'sherpa-onnx\c-api'
    New-Item -ItemType Directory -Force -Path $dstApiDir | Out-Null
    Copy-Item -LiteralPath (Join-Path $inner.FullName 'include\sherpa-onnx\c-api\c-api.h') -Destination (Join-Path $dstApiDir 'c-api.h') -Force
    foreach ($f in @('sherpa-onnx-c-api.lib', 'sherpa-onnx-c-api.dll', 'onnxruntime.dll')) {
        Copy-Item -LiteralPath (Join-Path $inner.FullName "lib\$f") -Destination (Join-Path $sherpaLib $f) -Force
    }
    Remove-Item -LiteralPath $archivePath -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $tmpExt -Recurse -Force -ErrorAction SilentlyContinue
}

# Stage Microsoft.Web.WebView2 native SDK (header, loader lib, loader dll) from NuGet if absent.
if (-not (Test-Path -LiteralPath (Join-Path $wv2Include 'WebView2.h'))) {
    Write-Host "Downloading Microsoft.Web.WebView2 NuGet package ..."
    $tmpZip = Join-Path $wv2Stage 'webview2.nupkg.zip'
    $tmpExt = Join-Path $wv2Stage 'extract'
    if (Test-Path -LiteralPath $tmpExt) { Remove-Item -LiteralPath $tmpExt -Recurse -Force }
    Invoke-WebRequest -Uri 'https://www.nuget.org/api/v2/package/Microsoft.Web.WebView2' -OutFile $tmpZip -UseBasicParsing
    Expand-Archive -Path $tmpZip -DestinationPath $tmpExt -Force
    Copy-Item -LiteralPath (Join-Path $tmpExt 'build\native\include\WebView2.h') -Destination (Join-Path $wv2Include 'WebView2.h') -Force
    Copy-Item -LiteralPath (Join-Path $tmpExt 'build\native\include\WebView2EnvironmentOptions.h') -Destination (Join-Path $wv2Include 'WebView2EnvironmentOptions.h') -Force
    Copy-Item -LiteralPath (Join-Path $tmpExt 'build\native\x64\WebView2Loader.dll') -Destination (Join-Path $wv2Lib 'WebView2Loader.dll') -Force
    Copy-Item -LiteralPath (Join-Path $tmpExt 'build\native\x64\WebView2Loader.dll.lib') -Destination (Join-Path $wv2Lib 'WebView2Loader.dll.lib') -Force
    Remove-Item -LiteralPath $tmpZip -Force
    Remove-Item -LiteralPath $tmpExt -Recurse -Force
}

foreach ($pair in @(
    @{ Src = (Join-Path $sherpaLib 'sherpa-onnx-c-api.dll'); Dst = (Join-Path $binDir 'sherpa-onnx-c-api.dll') },
    @{ Src = (Join-Path $sherpaLib 'onnxruntime.dll'); Dst = (Join-Path $binDir 'onnxruntime.dll') },
    @{ Src = (Join-Path $wv2Lib 'WebView2Loader.dll'); Dst = (Join-Path $binDir 'WebView2Loader.dll') }
)) {
    Copy-Item -LiteralPath $pair.Src -Destination $pair.Dst -Force
}

$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'Install Visual Studio Build Tools with Desktop development with C++' }
Import-Module (Join-Path $vs 'Common7\Tools\Microsoft.VisualStudio.DevShell.dll')
Enter-VsDevShell -VsInstallPath $vs -SkipAutomaticLocation -DevCmdArguments '-arch=x64 -host_arch=x64' | Out-Null

Push-Location -LiteralPath $nativeDir
try {
    $outDll = Join-Path $binDir 'desk_native.dll'
    $outLib = Join-Path $nativeDir 'desk_native.lib'
    & cl.exe /nologo /std:c++20 /W4 /WX /O2 /EHsc /MT /LD /utf-8 /DDESK_NATIVE_EXPORTS /DNOMINMAX `
        "/I$sherpaInclude" `
        "/I$wv2Include" `
        hooks.cpp capture.cpp grounding.cpp audio.cpp speech.cpp overlay.cpp ui_host.cpp `
        /link `
        "/LIBPATH:$sherpaLib" `
        "/LIBPATH:$wv2Lib" `
        "/OUT:$outDll" `
        "/IMPLIB:$outLib" `
        user32.lib gdi32.lib shell32.lib dwmapi.lib d3d11.lib dxgi.lib d2d1.lib dwrite.lib windowscodecs.lib ole32.lib oleaut32.lib uiautomationcore.lib windowsapp.lib sherpa-onnx-c-api.lib WebView2Loader.dll.lib
    if ($LASTEXITCODE) { throw 'desk_native.dll build failed' }
    Write-Host "Built native DLL: $outDll"
} finally {
    Pop-Location
}
