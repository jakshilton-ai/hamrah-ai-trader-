$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$EnvFile = Join-Path $Root ".env"
if (-not (Test-Path $EnvFile)) { throw "Create worker\.env from worker\.env.example and set HAMRAH_WORKER_TOKEN first." }
Get-Content $EnvFile | ForEach-Object {
  $line = $_.Trim()
  if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
    $parts = $line -split "=",2
    [Environment]::SetEnvironmentVariable($parts[0].Trim(), $parts[1].Trim(), "Process")
  }
}
$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) { throw "Run setup_windows.ps1 first." }

# Install the small relay dependency only when missing.
& $Py -c "import websockets" *> $null
if ($LASTEXITCODE -ne 0) {
  & $Py -m pip install "websockets==14.2"
  if ($LASTEXITCODE -ne 0) { throw "Could not install the WebSocket relay dependency." }
}

$RelayScript = Join-Path $Root "relay_client.py"
$RelayProcess = $null
if (Test-Path $RelayScript) {
  $RelayProcess = Start-Process -FilePath $Py -ArgumentList @($RelayScript) -WorkingDirectory $Root -WindowStyle Hidden -PassThru
}
try {
  & $Py -m uvicorn worker:app --app-dir $Root --host 127.0.0.1 --port 8787
}
finally {
  if ($RelayProcess -and -not $RelayProcess.HasExited) {
    Stop-Process -Id $RelayProcess.Id -Force -ErrorAction SilentlyContinue
  }
}
