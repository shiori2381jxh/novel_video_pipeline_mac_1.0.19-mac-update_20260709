param(
    [string]$Target = $PSScriptRoot,
    [string]$ManifestUrl = 'https://github.com/shiori2381jxh/novel_video_pipeline_mac_1.0.19-mac-update_20260709/releases/latest/download/latest-windows.json'
)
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
    $content = (Invoke-WebRequest -UseBasicParsing -Uri $ManifestUrl).Content
    if ($content -is [byte[]]) { $content = [Text.Encoding]::UTF8.GetString($content) }
    $manifest = $content | ConvertFrom-Json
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
    $hasher = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($archive)
    try { $digest = ([BitConverter]::ToString($hasher.ComputeHash($stream))).Replace('-', '') }
    finally { $stream.Dispose(); $hasher.Dispose() }
    if ($digest -ine $manifest.sha256) {
        throw 'Downloaded update SHA-256 does not match the official manifest.'
    }
    $extract = Join-Path $work 'payload'
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    # Only extract the bootstrap modules here. The Python updater safely
    # validates and extracts the complete archive in its own transaction.
    $zip = [IO.Compression.ZipFile]::OpenRead($archive)
    try {
        foreach ($relative in @('scripts/apply_update.py', 'app/update_platform.py')) {
            $matches = @($zip.Entries | Where-Object { $_.FullName.EndsWith('/' + $relative) })
            if ($matches.Count -ne 1) { throw "Missing or duplicate bootstrap module: $relative" }
            $destination = Join-Path $extract $relative.Replace('/', '\')
            New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
            $inputStream = $matches[0].Open()
            $outputStream = [IO.File]::Create($destination)
            try { $inputStream.CopyTo($outputStream) }
            finally { $outputStream.Dispose(); $inputStream.Dispose() }
        }
    } finally { $zip.Dispose() }
    Push-Location -LiteralPath $extract
    try {
        & $python -m scripts.apply_update --zip $archive --target $Target --version $manifest.version
        if ($LASTEXITCODE -ne 0) { throw "Updater exited with code $LASTEXITCODE; see data\updates for details." }
    } finally { Pop-Location }
    Write-Host "Update v$($manifest.version) completed. You can start the GUI now."
} catch {
    Write-Error $_
    exit 1
}
