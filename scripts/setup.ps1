# Creates .venv and installs the edge, gateway and shared packages.
# Run from anywhere:  .\scripts\setup.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

if (-not (Test-Path ".venv")) {
    Write-Host "creating .venv"
    python -m venv .venv
}

$py = ".\.venv\Scripts\python.exe"
& $py -m pip install --upgrade pip
& $py -m pip install -e shared -e edge -e gateway
& $py -m pip install pytest

Write-Host ""
Write-Host "ML-KEM backend in use:"
& $py -c "from pqc_common.crypto import get_kem, ALGORITHM; print(' ', get_kem().name, ALGORITHM)"
Write-Host ""
Write-Host "Done. Next:  .\scripts\run_all.ps1"
Write-Host "liboqs is optional. To use it instead of kyber-py you need cmake and a C"
Write-Host "compiler, then:  & $py -m pip install liboqs-python"
