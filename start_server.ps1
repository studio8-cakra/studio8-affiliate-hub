$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

if (Test-Path ".venv\Scripts\Activate.ps1") {
    . .venv\Scripts\Activate.ps1
}

Write-Host "Buka di browser: http://127.0.0.1:8000" -ForegroundColor Green
uvicorn app.main:app --host 0.0.0.0 --port 8000
