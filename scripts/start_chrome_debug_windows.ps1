[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $ProjectRoot

$candidates = @(
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe",
    "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
    "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
)
$Browser = $candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1

if (-not $Browser) {
    $bundledRoot = Join-Path $ProjectRoot "runtime\playwright-browsers"
    $bundledBrowser = Get-ChildItem -Path (Join-Path $bundledRoot "chromium-*\chrome-win64\chrome.exe") -File -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending |
        Select-Object -First 1
    if ($bundledBrowser) {
        $Browser = $bundledBrowser.FullName
    }
}

if (-not $Browser) {
    $VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path $VenvPython)) {
        & (Join-Path $PSScriptRoot "setup_windows.ps1")
    }
    if (Test-Path $VenvPython) {
        $Browser = (& $VenvPython -c "from pathlib import Path; from playwright.sync_api import sync_playwright; p=sync_playwright().start(); x=Path(p.chromium.executable_path); print(x if x.exists() else ''); p.stop()" 2>$null | Select-Object -Last 1)
    }
}

if (-not $Browser -or -not (Test-Path $Browser)) {
    throw "Browser not found. Run Install_Windows_Dependencies.bat first."
}

$userDataDir = Join-Path $ProjectRoot "data\chrome_debug_profile"
New-Item -ItemType Directory -Force -Path $userDataDir | Out-Null
Write-Host "[browser] $Browser"
Write-Host "[profile] $userDataDir"
Start-Process -FilePath $Browser -ArgumentList @(
    "--remote-debugging-port=9222",
    "--remote-allow-origins=*",
    "--user-data-dir=$userDataDir",
    "--no-first-run",
    "--no-default-browser-check",
    "https://studio.youtube.com"
)
