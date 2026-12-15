$logPath = "C:\Scripts\clipsHarvest.txt"
Start-Transcript -Path $logPath -Append

# Set the working directory to the project folder
$projectPath = "C:\Users\wesle\Desktop\Coding Projects\wcs"
Set-Location $projectPath

# List of Python scripts to run
$scripts = @("./scripts/clipsHarvester.py")  # Add more scripts as needed

# Run each script inside the Pipenv shell
foreach ($script in $scripts) {
    Write-Output "Running $script..."
    cmd /c "pipenv run python $script"
}

Stop-Transcript