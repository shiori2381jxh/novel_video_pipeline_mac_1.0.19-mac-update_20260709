$ErrorActionPreference = "Stop"

$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
$runtimeDir = Join-Path $projectRoot "data\runtime"
$log = Join-Path $runtimeDir "gui_launch.log"

New-Item -ItemType Directory -Force -Path $runtimeDir | Out-Null

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    $message = "[ERROR] Windows Python environment is missing: $python`nRun Install_Windows_Dependencies.bat and try again."
    Add-Content -LiteralPath $log -Value $message -Encoding utf8
    Write-Error $message
    exit 1
}

Push-Location -LiteralPath $projectRoot
try {
    & $python -m app.gui @args *>> $log
    exit $LASTEXITCODE
}
catch {
    $_ | Out-String | Add-Content -LiteralPath $log -Encoding utf8
    Write-Error $_
    exit 1
}
finally {
    Pop-Location
}
