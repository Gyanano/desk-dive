param([switch]$IncludeRuntime)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$venvPython = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPython)) {
    throw "Missing $venvPython. Run setup.bat first."
}

Push-Location -LiteralPath $root
try {
    & $venvPython -c "import sys; from pathlib import Path; from PySide6.QtWidgets import QApplication; app = QApplication(sys.argv[:1]); from ui.tray import save_app_icon; save_app_icon(Path('assets/desk_dive.ico'))"
    if ($LASTEXITCODE) { throw 'Icon generation failed' }

    & $venvPython -m pip show pyinstaller | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Installing PyInstaller into .venv ..."
        & $venvPython -m pip install pyinstaller
        if ($LASTEXITCODE) { throw 'PyInstaller install failed' }
    }

    $argsList = @(
        '-m', 'PyInstaller',
        '--noconfirm',
        '--windowed',
        '--name', 'DeskDive',
        '--icon', 'assets\desk_dive.ico',
        '--add-binary', 'native\driver.dll;native',
        '--add-data', 'config.yaml;.',
        '--add-data', '.env.example;.',
        '--hidden-import', 'comtypes',
        '--hidden-import', 'dxcam',
        '--hidden-import', 'onnxruntime',
        '--hidden-import', 'sherpa_onnx',
        'main.py'
    )
    & $venvPython @argsList
    if ($LASTEXITCODE) { throw 'PyInstaller build failed' }

    Copy-Item -LiteralPath (Join-Path $root 'config.yaml') -Destination (Join-Path $root 'dist\DeskDive\config.yaml') -Force
    Copy-Item -LiteralPath (Join-Path $root '.env.example') -Destination (Join-Path $root 'dist\DeskDive\.env.example') -Force
    if ($IncludeRuntime -and (Test-Path -LiteralPath (Join-Path $root '.runtime'))) {
        Copy-Item -LiteralPath (Join-Path $root '.runtime') -Destination (Join-Path $root 'dist\DeskDive\.runtime') -Recurse -Force
    }
    Write-Host "Built standalone app at: $(Join-Path $root 'dist\DeskDive\DeskDive.exe')"
} finally {
    Pop-Location
}
