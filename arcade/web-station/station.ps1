# Forward script arguments literally; --live is deliberately case-sensitive.
$ErrorActionPreference = 'Stop'
$stationCli = @($args)
if ($stationCli.Count -lt 1) { throw 'Use: station.ps1 start|status|stop --session ABSOLUTE_PATH (see README)' }
$stationAction = $stationCli[0]
if ($stationAction -cnotin @('start', 'status', 'stop')) { throw 'Use lowercase start, status or stop.' }
$stationForward = @($stationCli | Select-Object -Skip 1)
foreach ($stationValue in $stationForward) {
    if ($stationValue -ieq '--live' -and $stationValue -cne '--live') { throw 'Use lowercase --live after station.ps1 start; --Live is not supported.' }
}
# Honor an activated Micromamba environment, otherwise resolve python-default.
# ARCADE_PYTHON is an optional full executable path, never a command prefix.
if ($env:ARCADE_PYTHON) {
    $stationExecutable = $env:ARCADE_PYTHON
} elseif ($env:CONDA_PREFIX) {
    $stationExecutable = Join-Path $env:CONDA_PREFIX 'python.exe'
} elseif (Test-Path -LiteralPath "$env:USERPROFILE\micromamba\micromamba.exe" -PathType Leaf) {
    $stationSelected = & "$env:USERPROFILE\micromamba\micromamba.exe" run -n python-default python -c 'import sys; print(sys.executable)'
    if ($LASTEXITCODE) { throw 'Micromamba could not select python-default. Set ARCADE_PYTHON to a compatible full executable path.' }
    $stationExecutable = ($stationSelected | Select-Object -Last 1).Trim()
} else {
    $stationExecutable = (Get-Command python.exe -ErrorAction Stop).Source
}
if (-not [IO.Path]::IsPathRooted($stationExecutable) -or -not (Test-Path -LiteralPath $stationExecutable -PathType Leaf) -or $stationExecutable -like '*\WindowsApps\*') {
    throw 'Python executable missing/unsupported. Set ARCADE_PYTHON to a full local Python 3.12+ executable path.'
}
& $stationExecutable -c 'import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)'
if ($LASTEXITCODE) { throw 'Python 3.12 or later required. Select a compatible ARCADE_PYTHON executable.' }
$stationHelper = Join-Path $PSScriptRoot 'station_ops.py'
if ($stationAction -ceq 'start') {
    $stationPrepared = & $stationExecutable -B $stationHelper prepare @stationForward
    if ($LASTEXITCODE) { throw 'Preflight failed. No station started; correct the error above.' }
    $stationPlan = $stationPrepared | ConvertFrom-Json
    $stationHelper = $stationPlan.source
    Write-Host "Selected Python: $($stationPlan.python)"
    # Windows PowerShell joins ArgumentList; quote every controlled path explicitly.
    foreach ($stationPath in @($stationHelper, $stationPlan.session)) {
        if ($stationPath.Contains('"') -or $stationPath.EndsWith('\')) { throw 'Unsupported quote/trailing slash in helper/session path.' }
    }
    $stationLaunchArgs = @('-B', ('"' + $stationHelper + '"'), 'run', '--session', ('"' + $stationPlan.session + '"'), '--token', $stationPlan.token)
    $stationChild = Start-Process -FilePath $stationPlan.python -ArgumentList $stationLaunchArgs -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput $stationPlan.stdout -RedirectStandardError $stationPlan.stderr -PassThru
    Write-Host "Launched PID $($stationChild.Id). Startup errors: $($stationPlan.stderr)"
    & $stationExecutable -B $stationHelper wait --session $stationPlan.session
} else {
    & $stationExecutable -B $stationHelper $stationAction @stationForward
}
if ($LASTEXITCODE) { throw 'Station operation failed; retain session and logs for inspection.' }
