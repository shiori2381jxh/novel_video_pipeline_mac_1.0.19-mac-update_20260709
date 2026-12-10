param([string]$Target = $PSScriptRoot)
$ErrorActionPreference = 'Stop'
try {
    $Target = (Resolve-Path -LiteralPath $Target).Path
    $python = Join-Path $Target '.venv\Scripts\python.exe'
    if (!(Test-Path -LiteralPath (Join-Path $Target 'app\gui.py')) -or !(Test-Path -LiteralPath $python)) {
        throw 'Pass the application installation folder with -Target; its .venv Python and app\gui.py must exist.'
    }
    Write-Host 'Close the GUI and all pipeline processes before continuing. User data will be preserved.'
    if ((Read-Host 'Type YES to continue') -cne 'YES') { throw 'Cancelled by user.' }
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $manifestUrl = 'https://github.com/shiori2381jxh/novel_video_pipeline_mac_1.0.19-mac-update_20260709/releases/latest/download/latest-windows.json'
    $manifest = (Invoke-WebRequest -UseBasicParsing -Uri $manifestUrl).Content | ConvertFrom-Json
    if (!$manifest.version -or !$manifest.url -or $manifest.sha256 -notmatch '^[0-9a-fA-F]{64}$' -or $manifest.platform -ne 'windows') {
        throw 'The Windows update manifest is invalid.'
    }
    $updates = Join-Path $Target 'data\updates'
    New-Item -ItemType Directory -Path $updates -Force | Out-Null
    $work = Join-Path $updates ('repair_' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $work | Out-Null
    $archive = Join-Path $work 'update.zip'
    Write-Host "Downloading v$($manifest.version)..."
    Invoke-WebRequest -UseBasicParsing -Uri $manifest.url -OutFile $archive
    if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ine $manifest.sha256) {
        throw 'Downloaded update SHA-256 does not match the official manifest.'
    }
    $extract = Join-Path $work 'payload'
    Expand-Archive -LiteralPath $archive -DestinationPath $extract
    $roots = @(Get-ChildItem -LiteralPath $extract -Directory | Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'scripts\apply_update.py') })
    if ($roots.Count -ne 1) { throw 'Could not find exactly one update payload.' }
    Push-Location -LiteralPath $roots[0].FullName
    try {
        & $python -m scripts.apply_update --zip $archive --target $Target --version $manifest.version
        if ($LASTEXITCODE -ne 0) { throw "Updater exited with code $LASTEXITCODE; see data\updates for details." }
    } finally { Pop-Location }
    Write-Host "Update v$($manifest.version) completed. You can start the GUI now."
} catch {
    Write-Error $_
    exit 1
}
