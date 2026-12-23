param(
    [switch]$SkipModels,
    [switch]$SkipShortcut,
    [switch]$CheckOnly
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$venvPython = Join-Path $root '.venv\Scripts\python.exe'
$venvPythonW = Join-Path $root '.venv\Scripts\pythonw.exe'
$shellExe = if ($PSVersionTable.PSVersion.Major -ge 7) { 'pwsh.exe' } else { 'powershell.exe' }

Write-Host "[DeskDive] Root: $root"

if ($CheckOnly) {
    Write-Host "[DeskDive] .venv python exists: $(Test-Path -LiteralPath $venvPython)"
    Write-Host "[DeskDive] driver.dll exists: $(Test-Path -LiteralPath (Join-Path $root 'native\driver.dll'))"
    Write-Host "[DeskDive] Silero VAD exists: $(Test-Path -LiteralPath (Join-Path $root '.runtime\silero_vad_16k_op15.onnx'))"
    Write-Host "[DeskDive] SenseVoice exists: $(Test-Path -LiteralPath (Join-Path $root '.runtime\sensevoice\model.int8.onnx'))"
    exit 0
}

# 1. Python virtual environment + dependencies
if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Host "[1/4] Creating .venv ..."
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        uv venv --python 3.12 (Join-Path $root '.venv')
        if ($LASTEXITCODE) { throw 'uv venv failed' }
        uv pip install --python $venvPython -r (Join-Path $root 'requirements.txt')
        if ($LASTEXITCODE) { throw 'uv pip install failed' }
        uv pip install --python $venvPython --no-deps PySide6-Fluent-Widgets==1.11.3
        if ($LASTEXITCODE) { throw 'uv pip install PySide6-Fluent-Widgets failed' }
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        py -3.12 -m venv (Join-Path $root '.venv')
        if ($LASTEXITCODE) { throw 'Python 3.12 venv failed' }
        & $venvPython -m pip install --upgrade pip
        & $venvPython -m pip install -r (Join-Path $root 'requirements.txt')
        if ($LASTEXITCODE) { throw 'pip install failed' }
        & $venvPython -m pip install --no-deps PySide6-Fluent-Widgets==1.11.3
        if ($LASTEXITCODE) { throw 'pip install PySide6-Fluent-Widgets failed' }
    } else {
        python -m venv (Join-Path $root '.venv')
        if ($LASTEXITCODE) { throw 'python venv failed' }
        & $venvPython -m pip install --upgrade pip
        & $venvPython -m pip install -r (Join-Path $root 'requirements.txt')
        if ($LASTEXITCODE) { throw 'pip install failed' }
        & $venvPython -m pip install --no-deps PySide6-Fluent-Widgets==1.11.3
        if ($LASTEXITCODE) { throw 'pip install PySide6-Fluent-Widgets failed' }
    }
} else {
    Write-Host "[1/4] .venv already ready."
    & $venvPython -c "import qfluentwidgets, qtawesome" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[1/4] Installing UI component libraries (qtawesome + PySide6-Fluent-Widgets --no-deps) ..."
        if (Get-Command uv -ErrorAction SilentlyContinue) {
            uv pip install --python $venvPython qtawesome==1.4.2 darkdetect==0.8.0 PySideSix-Frameless-Window==0.8.2
            if ($LASTEXITCODE) { throw 'uv pip install UI deps failed' }
            uv pip install --python $venvPython --no-deps PySide6-Fluent-Widgets==1.11.3
            if ($LASTEXITCODE) { throw 'uv pip install PySide6-Fluent-Widgets failed' }
        } else {
            & $venvPython -m pip install qtawesome==1.4.2 darkdetect==0.8.0 PySideSix-Frameless-Window==0.8.2
            if ($LASTEXITCODE) { throw 'pip install UI deps failed' }
            & $venvPython -m pip install --no-deps PySide6-Fluent-Widgets==1.11.3
            if ($LASTEXITCODE) { throw 'pip install PySide6-Fluent-Widgets failed' }
        }
    }
}

# 2. Build native driver.dll if missing
$driverDll = Join-Path $root 'native\driver.dll'
if (-not (Test-Path -LiteralPath $driverDll)) {
    Write-Host "[2/4] Building native driver.dll ..."
    & $shellExe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'native\build.ps1')
    if ($LASTEXITCODE) { throw 'native/build.ps1 failed' }
} else {
    Write-Host "[2/4] Native driver.dll already built."
}

# 3. Download lightweight CPU voice models (SenseVoiceSmall INT8 + Silero VAD, ~230 MB total)
if (-not $SkipModels) {
    $asrModel = Join-Path $root '.runtime\sensevoice\model.int8.onnx'
    $vadModel = Join-Path $root '.runtime\silero_vad_16k_op15.onnx'
    if (-not ((Test-Path -LiteralPath $asrModel) -and (Test-Path -LiteralPath $vadModel))) {
        Write-Host "[3/4] Downloading CPU voice models (SenseVoiceSmall INT8 + Silero VAD) ..."
        & $shellExe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'tools\setup-asr.ps1')
        if ($LASTEXITCODE) { throw 'setup-asr.ps1 failed' }
    } else {
        Write-Host "[3/4] CPU voice models already present."
    }
} else {
    Write-Host "[3/4] Skipping voice model downloads (-SkipModels)."
}

# 4. Generate app icon and Desktop shortcut
$iconPath = Join-Path $root 'assets\desk_dive.ico'
Push-Location -LiteralPath $root
try {
    & $venvPython -c "import sys; from pathlib import Path; from PySide6.QtWidgets import QApplication; app = QApplication(sys.argv[:1]); from ui.tray import save_app_icon; save_app_icon(Path('assets/desk_dive.ico'))"
    if ($LASTEXITCODE) { throw 'Icon generation failed' }
} finally {
    Pop-Location
}

if (-not $SkipShortcut) {
    $desktop = [Environment]::GetFolderPath('Desktop')
    $lnkPath = Join-Path $desktop 'DeskDive.lnk'
    $ws = New-Object -ComObject WScript.Shell
    $sc = $ws.CreateShortcut($lnkPath)
    $sc.TargetPath = $venvPythonW
    $sc.Arguments = "`"$(Join-Path $root 'main.py')`""
    $sc.WorkingDirectory = $root
    $sc.IconLocation = "$iconPath,0"
    $sc.Description = 'DeskDive - Windows AI Voice & Vision Assistant'
    $sc.Save()
    Write-Host "[4/4] Desktop shortcut created: $lnkPath"
} else {
    Write-Host "[4/4] Icon generated; skipping Desktop shortcut (-SkipShortcut)."
}

Write-Host ""
Write-Host "Setup complete! Double-click 'DeskDive' on your Desktop or run DeskDive.bat to launch."
