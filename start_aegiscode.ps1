Write-Host "===================================================" -ForegroundColor Cyan
Write-Host "Launching AegisCode Full Stack (API + Worker + Web)" -ForegroundColor Cyan
Write-Host "===================================================" -ForegroundColor Cyan

Start-Process powershell -ArgumentList "-NoExit", "-ExecutionPolicy", "Bypass", "-File", "`"$PSScriptRoot\run_api.ps1`""
Start-Process powershell -ArgumentList "-NoExit", "-ExecutionPolicy", "Bypass", "-File", "`"$PSScriptRoot\run_worker.ps1`""
Start-Process powershell -ArgumentList "-NoExit", "-ExecutionPolicy", "Bypass", "-File", "`"$PSScriptRoot\run_web.ps1`""

Write-Host "Launched all 3 windows cleanly:" -ForegroundColor Green
Write-Host "  - API:      http://localhost:8000" -ForegroundColor Gray
Write-Host "  - Worker:   Durable Background Worker" -ForegroundColor Gray
Write-Host "  - Frontend: http://localhost:3000" -ForegroundColor Gray
