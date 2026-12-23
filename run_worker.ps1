Write-Host "===================================================" -ForegroundColor Cyan
Write-Host "Starting AegisCode Durable Background Worker..." -ForegroundColor Cyan
Write-Host "===================================================" -ForegroundColor Cyan

if (Test-Path "$PSScriptRoot\.env") {
    Get-Content "$PSScriptRoot\.env" | ForEach-Object {
        if ($_ -match '^([^#][^=]+)=(.*)$') {
            [Environment]::SetEnvironmentVariable($matches[1].Trim(), $matches[2].Trim(), "Process")
        }
    }
}

python -m services.worker.main
