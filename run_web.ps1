Write-Host "===================================================" -ForegroundColor Cyan
Write-Host "Starting AegisCode Frontend (Next.js) on port 3000..." -ForegroundColor Cyan
Write-Host "===================================================" -ForegroundColor Cyan

$conns = Get-NetTCPConnection -LocalPort 3000 -ErrorAction SilentlyContinue
foreach ($c in $conns) {
    if ($c.OwningProcess -gt 0) {
        Write-Host "Freeing occupied port 3000 (PID $($c.OwningProcess))..." -ForegroundColor Yellow
        Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
    }
}
Start-Sleep -Milliseconds 500

$webDir = Join-Path $PSScriptRoot "apps\web"
$rootEnv = Join-Path $PSScriptRoot ".env"
$localEnv = Join-Path $webDir ".env.local"

# Sync public NEXT_PUBLIC_GOOGLE_CLIENT_ID from root .env (never copy server secrets)
if (Test-Path $rootEnv) {
    $cidLine = Get-Content $rootEnv | Where-Object { $_ -match '^\s*GOOGLE_CLIENT_ID=' } | Select-Object -First 1
    $cid = if ($cidLine) { ($cidLine -split '=', 2)[1].Trim().Trim('"').Trim("'") } else { "" }
    $apiUrl = "http://localhost:8000"
    if (Test-Path $localEnv) {
        $apiLine = Get-Content $localEnv | Where-Object { $_ -match '^\s*NEXT_PUBLIC_API_URL=' } | Select-Object -First 1
        if ($apiLine) { $apiUrl = ($apiLine -split '=', 2)[1].Trim() }
    }
    @(
        "# Public Next.js frontend configuration (never store server secrets here)",
        "NEXT_PUBLIC_API_URL=$apiUrl",
        "NEXT_PUBLIC_GOOGLE_CLIENT_ID=$cid"
    ) | Set-Content -Path $localEnv -Encoding UTF8
}

# Install dependencies if node_modules is missing
if (-not (Test-Path (Join-Path $webDir "node_modules"))) {
    Write-Host "Installing frontend dependencies..." -ForegroundColor Yellow
    Push-Location $webDir
    npm install
    Pop-Location
}

Push-Location $webDir
npm run dev
Pop-Location
