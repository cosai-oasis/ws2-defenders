$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$station = & (Join-Path $PSScriptRoot 'Initialize.ps1') -StationAction Stop
$exe = $station.docker
$ids = $station.ids
if (-not $ids.Count) { Write-Host 'No station containers to stop.'; return }
# Stop verified IDs before Compose reads secrets, even if .env is missing.
& $exe stop @ids
if ($LASTEXITCODE -ne 0) { throw 'Some station containers could not be stopped.' }
$env:ARCADE_LIVE = '0'
if (-not (Test-Path -LiteralPath '.env' -PathType Leaf)) {
    throw 'Containers stopped, but SAFE reset failed. Restore the original .env before starting.'
}
$previousPath = $env:PATH
try {
    $env:PATH = (Split-Path -Parent $exe) + [IO.Path]::PathSeparator + $previousPath
    & $exe compose -p $station.project -f $station.config up -d --force-recreate evidence
    if ($LASTEXITCODE -ne 0) { throw 'Containers stopped, but SAFE reset failed. Restore .env before using the start script.' }
    & $exe compose -p $station.project -f $station.config stop
    if ($LASTEXITCODE -ne 0) { throw 'Stop failed.' }
} finally { $env:PATH = $previousPath }
Write-Host 'Containers stopped. Documents, accounts and evidence retained.'
