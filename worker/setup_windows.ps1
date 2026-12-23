$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Write-Host "HAMRAH local AI worker setup"
Write-Host "This installs software and downloads model weights; allow time and disk space."
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw "Python 3.10+ is required. Install Python first." }
python -m venv (Join-Path $Root ".venv")
$Py = Join-Path $Root ".venv\Scripts\python.exe"
& $Py -m pip install --upgrade pip
& $Py -m pip install -r (Join-Path $Root "requirements.txt")
Write-Host ""
Write-Host "Worker dependencies installed. Next:"
Write-Host "1) Chronos-3 Mini weights will download automatically on the first forecast (internet required)."
Write-Host "2) Install Ollama for Windows from https://ollama.com/download"
Write-Host "3) Open PowerShell and run: ollama pull qwen2.5:3b"
Write-Host "4) Create worker\.env from worker\.env.example and set a long random token."
Write-Host "5) Run worker\start_windows.ps1"
