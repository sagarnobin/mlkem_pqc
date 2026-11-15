# Starts the stub cloud, the gateway and the 15 meters, each in its own window.
# Controls go in the edge window; type help there.
#
#   .\scripts\run_all.ps1                  stub cloud on 8000
#   .\scripts\run_all.ps1 -SkipCloud       when the real FastAPI is already running
param(
    [int]$CloudPort = 8000,
    [int]$GatewayPort = 9443,
    [int]$Meters = 15,
    [ValidateSet("secure", "plain")][string]$Uplink = "secure",
    [switch]$SkipCloud
)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$py = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "no .venv yet. Run .\scripts\setup.ps1 first" }
$root = (Get-Location).Path

function Start-Pane([string]$title, [string]$arguments) {
    Start-Process powershell -ArgumentList @(
        "-NoExit", "-Command",
        "`$host.UI.RawUI.WindowTitle='$title'; Set-Location '$root'; & '$py' $arguments"
    )
}

if (-not $SkipCloud) {
    Start-Pane "pqc cloud (stub)" "-m gateway.devcloud --port $CloudPort --uplink $Uplink"
    Start-Sleep -Seconds 2
}

Start-Pane "pqc gateway" "-m gateway --listen-port $GatewayPort --cloud-url ws://127.0.0.1:$CloudPort/ws/gateway --uplink $Uplink"
Start-Sleep -Seconds 2

Start-Pane "pqc edge (controls here)" "-m edge --gateway-port $GatewayPort --meters $Meters"

Write-Host "three windows started. Close them to stop, or type quit in the edge window."
