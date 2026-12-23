param([switch]$TestHotkeys)
$ErrorActionPreference = "Stop"
$locator = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs = & $locator -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw "Install Visual Studio Build Tools with Desktop development with C++" }
Import-Module (Join-Path $vs 'Common7\Tools\Microsoft.VisualStudio.DevShell.dll')
Enter-VsDevShell -VsInstallPath $vs -SkipAutomaticLocation -DevCmdArguments '-arch=x64 -host_arch=x64' | Out-Null
Push-Location $PSScriptRoot
try {
    if ($TestHotkeys) {
        $out = Join-Path $PSScriptRoot '..\.runtime'
        New-Item -ItemType Directory -Force -Path $out | Out-Null
        cl.exe /nologo /std:c++17 /W4 /WX /O2 /EHsc /MT /utf-8 ..\tests\test_hotkeys.cpp user32.lib "/Fo$out\test_hotkeys.obj" "/Fe$out\test_hotkeys.exe" /link "/IMPLIB:$out\test_hotkeys.lib"
        if ($LASTEXITCODE) { throw "Hotkey test build failed" }
        & (Join-Path $out 'test_hotkeys.exe')
        if ($LASTEXITCODE) { throw "Hotkey tests failed" }
    }
    cl.exe /nologo /std:c++17 /W4 /WX /O2 /EHsc /MT /LD /utf-8 driver.cpp capture.cpp user32.lib /link /OUT:driver.dll
    if ($LASTEXITCODE) { throw "C++ driver build failed" }
} finally {
    Pop-Location
}
