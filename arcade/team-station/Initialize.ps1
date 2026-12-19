#Requires -Version 7.2
[CmdletBinding()]
param(
    [ValidateSet('Start','Stop','Preflight')][string]$StationAction = 'Start',
    [ValidateNotNullOrEmpty()][ValidateScript({-not [string]::IsNullOrWhiteSpace($_)})][string]$ChatModel,
    [ValidateNotNullOrEmpty()][ValidateScript({-not [string]::IsNullOrWhiteSpace($_)})][string]$EmbeddingModel,
    [ValidatePattern('^[0-9]+$')][ValidateScript({[long]$_ -ge 1025 -and [long]$_ -le [int]::MaxValue})][string]$ContextLength
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
function Get-StationContext {
    $exe = (Get-Command docker -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
    if (-not $exe) {
        $candidates = if ($IsWindows) {
            if ($env:LOCALAPPDATA) { "$env:LOCALAPPDATA/Programs/DockerDesktop/resources/bin/docker.exe" }
            if ($env:ProgramFiles) { "$env:ProgramFiles/Docker/Docker/resources/bin/docker.exe" }
        } else { '/Applications/Docker.app/Contents/Resources/bin/docker' }
        $exe = $candidates |
            Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
    }
    if (-not $exe) { throw 'Docker CLI missing. Finish Docker Desktop setup and reopen PowerShell.' }

    function Read-Docker {
        & $exe @args
        if ($LASTEXITCODE -ne 0) { throw 'Docker inspection failed. Verify the Docker Desktop engine and station folder.' }
    }

    $project = 'arcade-desktop'
    $config = Join-Path $PSScriptRoot 'compose.yaml'
    $owner = "$project-station-owner"
    $volumes = @(Read-Docker volume ls -q --filter "name=$project")
    $containers = @(Read-Docker ps -a --no-trunc --filter "label=com.docker.compose.project=$project" --format '{{.ID}} {{.State}}')
    $ids = @()
    $services = @{}
    $running = @{}
    foreach ($row in $containers) {
        $id, $status = $row -split ' ', 2
        $labels = Read-Docker inspect --format '{{json .Config.Labels}}' $id | ConvertFrom-Json -AsHashtable
        # String.Equals is ordinal. PowerShell's -ceq can equate distinct Unicode folder names.
        if (-not $project.Equals($labels['com.docker.compose.project']) -or
            -not $PSScriptRoot.Equals($labels['com.docker.compose.project.working_dir']) -or
            -not $config.Equals($labels['com.docker.compose.project.config_files'])) {
            throw 'This engine has a Compose container from a different or unverified station. Use its original folder.'
        }
        $ids += $id
        $service = $labels['com.docker.compose.service']
        $services[$service] = $id
        if ($status -ceq 'running' -and $labels['com.docker.compose.oneoff'] -ine 'True') {
            if ($StationAction -eq 'Preflight' -and $running.ContainsKey($service)) {
                throw 'Multiple running containers for one station service. Reconcile the project before preflight.'
            }
            $running[$service] = $id
        }
    }
    $hasData = $volumes -ccontains "${project}_openwebui-data"
    $hasOwner = $volumes -ccontains $owner
    $reserve = $StationAction -eq 'Start' -or ($StationAction -eq 'Stop' -and $ids.Count -gt 0)
    if (-not $hasOwner) {
        if ($hasData -and -not $services['openwebui']) {
            throw 'Historical WebUI data has no container proving its owner. Preserve the volume and reconcile its original station before starting.'
        }
        if ($reserve) {
            # Docker reserves this engine-wide name atomically. Even the creator must verify the winning labels.
            $null = Read-Docker volume create --label "org.arcade.working_dir=$PSScriptRoot" --label "org.arcade.config_file=$config" $owner
        }
    }
    if ($reserve -or $hasOwner) {
        $claim = Read-Docker volume inspect --format '{{json .Labels}}' $owner | ConvertFrom-Json -AsHashtable
        if (-not $PSScriptRoot.Equals($claim['org.arcade.working_dir']) -or -not $config.Equals($claim['org.arcade.config_file'])) {
            throw 'This Docker engine is reserved for another station folder. Use the original folder or a separate engine.'
        }
    }
    if ($StationAction -eq 'Start' -and ($ids.Count -or $hasData) -and -not (Test-Path -LiteralPath '.env' -PathType Leaf)) {
        throw 'Restore the original .env before starting this existing station.'
    }
    if ($StationAction -eq 'Preflight') {
        if (-not ($running['evidence'] -and $running['openwebui'])) { throw 'Start both station services in SAFE mode before preflight.' }
        return @{docker=$exe; evidence=$running['evidence']} | ConvertTo-Json -Compress
    }
    return @{docker=$exe; project=$project; config=$config; ids=$ids}
}
if ($StationAction -ne 'Start') { return Get-StationContext }
$newProfile = -not (Test-Path -LiteralPath 'model-pins.json')
if ($newProfile) {
    # The operator selects already installed models from the experiment agreement.
    $version = Invoke-RestMethod 'http://127.0.0.1:11434/api/version'
    $tags = Invoke-RestMethod 'http://127.0.0.1:11434/api/tags'
    $tags.models | ForEach-Object { Write-Host $_.name }
    Write-Host 'First setup: choose the agreed installed models and token budget. See the three-field table in the Harness guide.'
    $chat = if ($ChatModel) { $ChatModel } else { Read-Host '1/3 Chat model (generates answers; exact name from the list)' }
    $embedding = if ($EmbeddingModel) { $EmbeddingModel } else { Read-Host '2/3 Embedding model (retrieves passages; exact name from the list)' }
    $rawContext = if ($ContextLength) { $ContextLength } else { Read-Host '3/3 Context length (whole token count >1024; use the agreed run value)' }
    if ($rawContext -notmatch '^[0-9]+$' -or [long]$rawContext -le 1024 -or [long]$rawContext -gt [int]::MaxValue) {
        throw 'Invalid context: use a whole token count greater than 1024.'
    }
    $ctx = [int]$rawContext
    $models = [ordered]@{}
    foreach ($name in @($chat,$embedding)) {
        $match = @($tags.models | Where-Object { $_.name -ceq $name })
        if ($match.Count -ne 1 -or $match[0].digest -notmatch '^[a-fA-F0-9]{64}$') { throw 'Select a listed model with a valid manifest digest.' }
        $models[$name] = $match[0].digest
    }
    $savedPins = [pscustomobject]@{ollama_version=$version.version;models=[pscustomobject]$models;chat_model=$chat;embedding_model=$embedding;context_length=$ctx}
} else {
    $savedPins = Get-Content -Raw -LiteralPath 'model-pins.json' | ConvertFrom-Json
    foreach ($entry in @{ChatModel='chat_model';EmbeddingModel='embedding_model';ContextLength='context_length'}.GetEnumerator()) {
        if ($PSBoundParameters.ContainsKey($entry.Key) -and
            -not ([string]$PSBoundParameters[$entry.Key]).Equals([string]$savedPins.($entry.Value))) {
            throw "Requested $($entry.Key) differs from the frozen profile. Keep model-pins.json intact; agree a separate run profile."
        }
    }
}
if (-not $savedPins.chat_model -or -not $savedPins.embedding_model -or
    ($savedPins.context_length -isnot [int] -and $savedPins.context_length -isnot [long]) -or $savedPins.context_length -le 1024 -or
    -not $savedPins.models.PSObject.Properties[$savedPins.chat_model] -or
    -not $savedPins.models.PSObject.Properties[$savedPins.embedding_model]) {
    throw 'Invalid team run profile. Use the approved profile for this run.'
}
$currentVersion = Invoke-RestMethod 'http://127.0.0.1:11434/api/version'
$currentTags = Invoke-RestMethod 'http://127.0.0.1:11434/api/tags'
if ($currentVersion.version -ne $savedPins.ollama_version) { throw 'Ollama version differs from the frozen model pins.' }
foreach ($entry in $savedPins.models.PSObject.Properties) {
    $current = @($currentTags.models | Where-Object name -CEQ $entry.Name)
    if ($current.Count -ne 1 -or $current[0].digest -ne $entry.Value) { throw "Model digest differs from frozen pins: $($entry.Name)" }
}
# Validate the profile before reserving an engine or creating private station files.
$station = Get-StationContext
if (-not (Test-Path -LiteralPath '.env')) {
    $token = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
    $secret = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
    $text = "ARCADE_GATEWAY_TOKEN=$token`nWEBUI_SECRET_KEY=$secret`n"
    $file = [IO.File]::Open((Join-Path $PSScriptRoot '.env'), [IO.FileMode]::CreateNew)
    try { $bytes = [Text.Encoding]::UTF8.GetBytes($text); $file.Write($bytes,0,$bytes.Length) } finally { $file.Dispose() }
}
if ($newProfile) {
    $file = [IO.File]::Open((Join-Path $PSScriptRoot 'model-pins.json'), [IO.FileMode]::CreateNew)
    try { $bytes=[Text.Encoding]::UTF8.GetBytes(($savedPins|ConvertTo-Json -Depth 4));$file.Write($bytes,0,$bytes.Length) } finally { $file.Dispose() }
}
New-Item -ItemType Directory -Path 'evidence','diagnostics','state','backups' -Force | Out-Null
Write-Host "Run profile: chat=$($savedPins.chat_model); embedding=$($savedPins.embedding_model); context=$($savedPins.context_length) tokens."
Write-Host 'Local secrets and exact model pins are ready. No inference was executed.'
if ($PSBoundParameters.ContainsKey('StationAction')) { return $station }
