# Build MechrevoFanGUI.exe (single-file, no console window).
# Usage:  .\build_fan_gui.ps1
#
# Note: this conda Python keeps ffi/tcl/tk/zlib/lzma/mpdec DLLs under
# <prefix>\Library\bin, which PyInstaller's dependency scan does not pick up
# on its own. They are added explicitly below.
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

$pyPrefix = (python -c "import sys; print(sys.prefix)").Trim()
$dllDir = Join-Path $pyPrefix 'Library\bin'
$needed = @('ffi.dll', 'tcl86t.dll', 'tk86t.dll', 'zlib.dll', 'liblzma.dll', 'libmpdec-4.dll')
$binaryArgs = @()
foreach ($name in $needed) {
    $path = Join-Path $dllDir $name
    if (-not (Test-Path -LiteralPath $path)) { throw "Required DLL not found: $path" }
    $binaryArgs += '--add-binary'
    $binaryArgs += "$path;."
}

$continue = $ErrorActionPreference
$ErrorActionPreference = 'Continue'   # PyInstaller writes an admin warning to stderr
python -m PyInstaller --noconfirm --clean --onefile --windowed `
    --optimize 2 `
    --name MechrevoFanGUI `
    --icon "assets\fan.ico" `
    --add-data "assets\fan.ico;assets" `
    @binaryArgs `
    fan_gui.py
$pyCode = $LASTEXITCODE
$ErrorActionPreference = $continue
if ($pyCode -ne 0) { throw "PyInstaller failed with exit code $pyCode" }

$sourceExe = Join-Path $PSScriptRoot 'dist\MechrevoFanGUI.exe'
$targetExe = Join-Path $PSScriptRoot 'MechrevoFanGUI.exe'
try {
    Copy-Item -LiteralPath $sourceExe -Destination $targetExe -Force
    Write-Host "Built: $targetExe"
} catch [System.IO.IOException] {
    $fallbackExe = Join-Path $PSScriptRoot 'MechrevoFanGUI.new.exe'
    Copy-Item -LiteralPath $sourceExe -Destination $fallbackExe -Force
    Write-Warning "MechrevoFanGUI.exe is currently running; wrote the new build to MechrevoFanGUI.new.exe"
}
