# Builds dist\LINK-Hub-Rescue.exe (one file, windowed).  Run in PowerShell from this folder:
#   powershell -ExecutionPolicy Bypass -File .\build.ps1
# Needs Python 3.9+ from python.org (the "py" launcher).  Nothing here talks to a hub.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path .venv)) { py -3 -m venv .venv }
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
& $py -m pip install --disable-pip-version-check -q -r requirements-dev.txt
& $py -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "tests failed (official firmware for the tests goes in fw_cache_dev\, see README)" }
& $py -m PyInstaller --noconfirm --clean LINK-Hub-Rescue.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
New-Item -ItemType Directory -Force -Path ".\build\selftest\firmware" | Out-Null
$st = Start-Process -FilePath ".\dist\LINK-Hub-Rescue.exe" -ArgumentList "--self-test", "--data-dir", ".\build\selftest" -Wait -PassThru
Get-Content ".\build\selftest\self-test.txt"
if ($st.ExitCode -ne 0) { throw "self-test of the built exe failed" }
Write-Host "Built: $PSScriptRoot\dist\LINK-Hub-Rescue.exe"
