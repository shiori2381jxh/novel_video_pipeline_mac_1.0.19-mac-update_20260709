$ErrorActionPreference = "Stop"
# Python's Windows store-style runtime can write a harmless location warning to
# stderr even when it exits successfully.  PowerShell 7 otherwise promotes
# that native stderr text to a terminating error under the setting above,
# preventing the GUI from ever starting.
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}

$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
$runtimeDir = Join-Path $projectRoot "data\runtime"
$setupScript = Join-Path $projectRoot "scripts\setup_windows.ps1"

New-Item -ItemType Directory -Force -Path $runtimeDir | Out-Null
# Keep one log per launch.  PowerShell's native-command redirection holds the
# destination open for the whole GUI lifetime, so a fixed gui_launch.log made
# every later double-click fail when a previous run had not released it yet.
$log = Join-Path $runtimeDir ("gui_launch_{0}.log" -f (Get-Date -Format "yyyyMMdd_HHmmss_fff"))

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    Add-Content -LiteralPath $log -Value "[startup] .venv is missing; installing the Windows runtime." -Encoding utf8
    & powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File $setupScript
    if ($LASTEXITCODE -ne 0) {
        $message = "[ERROR] Windows runtime setup failed. Run Install_Windows_Dependencies.bat for details."
        Add-Content -LiteralPath $log -Value $message -Encoding utf8
        Write-Error $message
        exit 1
    }
}

& $python -c "import tkinter, httpx, edge_tts; from PIL import Image" 2>$null
if ($LASTEXITCODE -ne 0) {
    Add-Content -LiteralPath $log -Value "[startup] GUI dependencies are incomplete; repairing the Windows runtime." -Encoding utf8
    & powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File $setupScript
    if ($LASTEXITCODE -ne 0) {
        $message = "[ERROR] Windows runtime repair failed. Run Install_Windows_Dependencies.bat for details."
        Add-Content -LiteralPath $log -Value $message -Encoding utf8
        Write-Error $message
        exit 1
    }
}

Push-Location -LiteralPath $projectRoot
try {
    # Do not allow diagnostic text written to stderr by the Python launcher to
    # abort this PowerShell script.  The actual process exit code below is the
    # reliable success/failure signal.
    $savedErrorActionPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $python -m app.gui @args *>> $log
    $result = $LASTEXITCODE
    $ErrorActionPreference = $savedErrorActionPreference
    if ($result -ne 0) {
        throw "GUI exited with code $result. See log: $log"
    }
    exit 0
}
catch {
    $_ | Out-String | Add-Content -LiteralPath $log -Encoding utf8
    Write-Error $_
    exit 1
}
finally {
    Pop-Location
}
