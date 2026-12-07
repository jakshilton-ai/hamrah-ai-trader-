$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Join-Path $Root "vendor\Kronos"
Write-Host "HAMRAH local AI worker setup"
Write-Host "This installs software and downloads model weights; allow time and disk space."
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw "Python 3.10+ is required. Install Python first." }
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw "Git is required. Install Git for Windows first." }
if (-not (Test-Path $Repo)) {
  New-Item -ItemType Directory -Force -Path (Split-Path $Repo) | Out-Null
  git clone --depth 1 https://github.com/shiyu-coder/Kronos.git $Repo
}
python -m venv (Join-Path $Root ".venv")
$Py = Join-Path $Root ".venv\Scripts\python.exe"
& $Py -m pip install --upgrade pip
& $Py -m pip install -r (Join-Path $Root "requirements.txt")
Write-Host ""
Write-Host "Worker dependencies installed. Next:"
Write-Host "1) Install Ollama for Windows from https://ollama.com/download"
Write-Host "2) Open PowerShell and run: ollama pull qwen2.5:3b"
Write-Host "3) Create worker\.env from worker\.env.example and set a long random token."
Write-Host "4) Run worker\start_windows.ps1"
