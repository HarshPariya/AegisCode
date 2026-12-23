$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot

Write-Host "==================================================="
Write-Host "  Starting AegisCode Engine Backend on port 8000..."
Write-Host "==================================================="

# 1. Free occupied port 8000 cleanly if stale dev process remains
$conns = Get-NetTCPConnection -LocalPort 8000 -ErrorAction SilentlyContinue
foreach ($c in $conns) {
    if ($c.OwningProcess -gt 0) {
        Write-Host "  Freeing occupied port 8000 (PID $($c.OwningProcess))..." -ForegroundColor Yellow
        Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
    }
}
Start-Sleep -Milliseconds 400

# 2. Load .env into process environment
$envFile = Join-Path $Root ".env"
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
            $idx   = $line.IndexOf("=")
            $key   = $line.Substring(0, $idx).Trim()
            $value = $line.Substring($idx + 1).Trim()
            [System.Environment]::SetEnvironmentVariable($key, $value, "Process")
        }
    }
    Write-Host "  [OK] Loaded environment from .env"
} else {
    Write-Warning "  .env file not found at $envFile"
}

$env:PYTHONPATH = $Root
Write-Host "  [OK] PYTHONPATH = $Root"
Write-Host "  [INFO] Note: start 'python -m services.worker.main' in a second terminal for task execution (or set RUN_EMBEDDED_WORKER=true in .env)."

Set-Location $Root
python -m uvicorn services.api.main:app --reload --host 0.0.0.0 --port 8000
