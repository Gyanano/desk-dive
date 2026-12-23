param(
    [switch]$Windowless,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$PassThru
)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
$entry = Join-Path $root 'main.py'

if (-not (Test-Path -LiteralPath $python)) {
    throw "Missing $python. Double-click setup.bat first."
}

if ($Windowless -and (Test-Path -LiteralPath $pythonw)) {
    $argList = @("`"$entry`"") + $PassThru
    Start-Process -FilePath $pythonw -ArgumentList $argList -WorkingDirectory $root | Out-Null
    exit 0
}

Push-Location -LiteralPath $root
try {
    & $python $entry @PassThru
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
