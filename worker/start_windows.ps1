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

# Optional outbound relay: local-only mode remains unchanged without both secrets.
$RelayProcess = $null
$BridgeToken = $env:HAMRAH_BRIDGE_AUTH_TOKEN
$LocalToken = $env:HAMRAH_WORKER_TOKEN
if ($BridgeToken -and $LocalToken -and $BridgeToken -notmatch "^REPLACE_" -and $LocalToken -notmatch "^REPLACE_") {
  $ExistingRelay = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match 'cloudflare_relay\.py' } | Select-Object -First 1
  if (-not $ExistingRelay) {
    & $Py -c "import websockets" 2>$null
    if ($LASTEXITCODE -eq 0) {
      $RelayScript = Join-Path $Root "cloudflare_relay.py"
      $RelayOut = Join-Path $env:TEMP "hamrah-cloudflare-relay.out.log"
      $RelayErr = Join-Path $env:TEMP "hamrah-cloudflare-relay.err.log"
      $RelayProcess = Start-Process -FilePath $Py -ArgumentList @($RelayScript) -WorkingDirectory $Root -WindowStyle Hidden -PassThru -RedirectStandardOutput $RelayOut -RedirectStandardError $RelayErr
      Write-Host "Private Cloudflare relay started in the background (PID $($RelayProcess.Id))."
    } else {
      Write-Warning "Cloudflare relay not started: install worker requirements to add websockets."
    }
  } else {
    Write-Host "An existing Cloudflare relay process is already running."
  }
} else {
  Write-Host "Local-only mode: Cloudflare relay credentials are not configured."
}

try {
  & $Py -m uvicorn worker:app --app-dir $Root --host 127.0.0.1 --port 8787
} finally {
  if ($RelayProcess) {
    Stop-Process -Id $RelayProcess.Id -Force -ErrorAction SilentlyContinue
    Write-Host "Cloudflare relay stopped with the local worker."
  }
}
