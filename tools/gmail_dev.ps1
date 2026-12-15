# Run the Gmail trial with privately installed dependencies and configuration.
param(
    [ValidateSet('authorize', 'capture', 'inspect')]
    [string]$Command = 'authorize'
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$dependencyPath = Join-Path $projectRoot '.local-backups\gmail-python'
$configPath = Join-Path $projectRoot '.local-secrets\tricare-dev.json'
if (-not (Test-Path -LiteralPath $dependencyPath)) { throw 'Private Gmail dependencies are not installed.' }
if (-not (Test-Path -LiteralPath $configPath)) { throw 'Private development config is missing.' }
$previousPythonPath = $env:PYTHONPATH
Push-Location -LiteralPath $projectRoot
try {
    $env:PYTHONPATH = $dependencyPath
    if ($previousPythonPath) { $env:PYTHONPATH += [IO.Path]::PathSeparator + $previousPythonPath }
    & pipenv run python scripts/criticalmention.py $Command --config $configPath
    $result = $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $previousPythonPath
    Pop-Location
}
exit $result
