[CmdletBinding()]
param(
    [switch]$Live,
    [ValidateNotNullOrEmpty()][ValidateScript({-not [string]::IsNullOrWhiteSpace($_)})][string]$ChatModel,
    [ValidateNotNullOrEmpty()][ValidateScript({-not [string]::IsNullOrWhiteSpace($_)})][string]$EmbeddingModel,
    [ValidatePattern('^[0-9]+$')][ValidateScript({[long]$_ -ge 1025 -and [long]$_ -le [int]::MaxValue})][string]$ContextLength
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$profile = @{}
foreach ($name in @('ChatModel','EmbeddingModel','ContextLength')) {
    if ($PSBoundParameters.ContainsKey($name)) { $profile[$name] = $PSBoundParameters[$name] }
}
$station = & (Join-Path $PSScriptRoot 'Initialize.ps1') -StationAction Start @profile
$exe = $station.docker
if ($Live) {
    Write-Host 'LIVE mode permits real local embeddings and generation when you upload documents or send chat.'
    if ((Read-Host 'Owner: type START LIVE to enable real Ollama calls') -cne 'START LIVE') { throw 'Live start cancelled.' }
}
$previous = $env:ARCADE_LIVE
$previousPath = $env:PATH
try {
    # A newly installed Docker CLI is discoverable by path before its credential helper is on PATH.
    $env:PATH = (Split-Path -Parent $exe) + [IO.Path]::PathSeparator + $previousPath
    $env:ARCADE_LIVE = if ($Live) {'1'} else {'0'}
    & $exe compose -p $station.project -f $station.config config --quiet
    if ($LASTEXITCODE -ne 0) { throw 'Compose validation failed.' }
    & $exe compose -p $station.project -f $station.config up -d --force-recreate --pull missing
    if ($LASTEXITCODE -ne 0) { throw 'Open WebUI startup failed; inspect docker compose logs.' }
} finally { $env:ARCADE_LIVE=$previous; $env:PATH=$previousPath }
Write-Host 'Open http://127.0.0.1:3001 . First account is administrator; later signup is disabled.'
if (-not $Live) { Write-Host 'SAFE mode: model and embedding calls are blocked. Do not upload/index yet.' }
