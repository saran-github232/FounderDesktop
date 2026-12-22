# Repeatable Windows setup script (PowerShell 5.1+ / 7+)
# Does NOT modify PowerShell execution policies.
$ErrorActionPreference = "Stop"

Write-Host "Checking for 64-bit Python 3.12..."
$pyCheck = & py -3.12 --version 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Host "Python 3.12 not found. Run: winget install --id Python.Python.3.12 -e --scope user"
    exit 1
}
Write-Host "Found: $pyCheck"

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creating virtual environment (.venv)..."
    & py -3.12 -m venv .venv
}

Write-Host "Installing dependencies into .venv..."
& .\.venv\Scripts\python.exe -m pip install --upgrade pip
if (Test-Path "requirements-windows-x64.lock") {
    & .\.venv\Scripts\python.exe -m pip install -r requirements-windows-x64.lock
} else {
    & .\.venv\Scripts\python.exe -m pip install -r requirements.txt
}

Write-Host "Verifying dependency integrity..."
& .\.venv\Scripts\python.exe -m pip check
& .\.venv\Scripts\python.exe -c "import PySide6, google.genai, pydantic, PIL, keyring, win32api, pytest; print('Imports OK')"
Write-Host "Setup complete. Launch with: .\scripts\launch.ps1"
