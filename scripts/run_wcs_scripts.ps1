# Running version of the script lives in C:/Scripts 
param(
    [ValidateRange(1, 86400)][int]$ScriptTimeoutSeconds = 600,
    [ValidateRange(1, 86400)][int]$IdleTimeoutSeconds = 180,
    [ValidateRange(1, 86400)][int]$RunTimeoutSeconds = 2700
)

$projectPath = "C:\Users\wesle\Desktop\Coding Projects\wcs"
$runArchivePath = Join-Path $projectPath 'criticalmention-local\production\run-logs'

function Rotate-RunLog {
    param([Parameter(Mandatory)][string]$Path)

    $directory = Split-Path -Parent $Path
    $stem = [System.IO.Path]::GetFileNameWithoutExtension($Path)
    $extension = [System.IO.Path]::GetExtension($Path)
    $previousLog = Join-Path $directory "$stem.previous$extension"
    if (Test-Path -LiteralPath $Path) {
        New-Item -ItemType Directory -Path $runArchivePath -Force | Out-Null
        $archiveName = $stem + '.' + (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssfffZ') + $extension
        Copy-Item -LiteralPath $Path -Destination (Join-Path $runArchivePath $archiveName) -ErrorAction Stop
        Copy-Item -LiteralPath $Path -Destination $previousLog -Force -ErrorAction Stop
    }
    # Match only archives created by the old launcher, leaving other logs alone.
    $archivePattern = '^' + [regex]::Escape($stem) + '\.\d{8}-\d{6}-\d{3}' + [regex]::Escape($extension) + '$'
    $archives = @(Get-ChildItem -LiteralPath $directory -File | Where-Object { $_.Name -match $archivePattern } | Sort-Object Name -Descending)
    if (-not (Test-Path -LiteralPath $previousLog) -and $archives.Count -gt 0) {
        Copy-Item -LiteralPath $archives[0].FullName -Destination $previousLog -ErrorAction Stop
    }
    foreach ($archive in $archives) {
        Remove-Item -LiteralPath $archive.FullName -ErrorAction Stop
    }
}

$logPath = "C:\Scripts\pipenv_scripts_log.txt"
Rotate-RunLog -Path $logPath
# Python owns the live update log. Keep the PowerShell transcript separate so
# transcript buffering/file locking cannot delay or interfere with those writes.
$launcherLogPath = "C:\Scripts\pipenv_launcher_log.txt"
Rotate-RunLog -Path $launcherLogPath
Start-Transcript -Path $launcherLogPath
$runStarted = Get-Date
$startMessage = "[$($runStarted.ToString('o'))] Run started. Launcher PID=$PID"
[System.IO.File]::WriteAllText($logPath, "$startMessage$([Environment]::NewLine)", [System.Text.UTF8Encoding]::new($false))
Write-Output $startMessage

try {

# --- Ollama Check ---
Write-Output "Checking if Ollama is running..."
if (-not (Get-Process "ollama" -ErrorAction SilentlyContinue)) {
    Write-Output "Ollama is not running. Starting it now..."
    # Start-Process launches it in the background
    Start-Process "ollama" -ArgumentList "serve" -WindowStyle Hidden
    # Give it a few seconds to initialize the local server
    Start-Sleep -Seconds 5
} else {
    Write-Output "Ollama is already running."
}
# --------------------

# Set the working directory to the project folder
Set-Location $projectPath

$productionConfig = Join-Path $projectPath '.local-secrets\tricare-production.json'
if (-not (Test-Path -LiteralPath $productionConfig)) { throw 'Production TRICARE config is missing.' }
$env:WCS_TRICARE_CONFIG = $productionConfig

# Start SSH agent (if needed for Git operations)
if (-not (Get-Process ssh-agent -ErrorAction SilentlyContinue)) {
    Start-Process ssh-agent -WindowStyle Hidden
    Start-Sleep -Seconds 2
}

# Credentials must already be available to unattended Git runs. Interactive
# ssh-add prompts can otherwise block every data update before the batch starts.
& pipenv run python -u ./scripts/run_scripts.py `
    --script-timeout $ScriptTimeoutSeconds `
    --idle-timeout $IdleTimeoutSeconds `
    --run-timeout $RunTimeoutSeconds `
    --log-file $logPath
$batchExitCode = $LASTEXITCODE
if ($batchExitCode -ne 0) {
    throw "Update batch completed with failures (exit $batchExitCode). See the per-script summary above."
}

$completeMessage = "[$((Get-Date).ToString('o'))] Run complete. Total elapsed=$([Math]::Round(((Get-Date) - $runStarted).TotalSeconds, 1))s"
[System.IO.File]::AppendAllText($logPath, "$completeMessage$([Environment]::NewLine)", [System.Text.UTF8Encoding]::new($false))
Write-Output $completeMessage
} catch {
    $failedMessage = "[$((Get-Date).ToString('o'))] RUN FAILED: $($_.Exception.Message)"
    [System.IO.File]::AppendAllText($logPath, "$failedMessage$([Environment]::NewLine)", [System.Text.UTF8Encoding]::new($false))
    Write-Output $failedMessage
    throw
} finally {
    Stop-Transcript
}
