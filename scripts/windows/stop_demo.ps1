# Supplier OS — Demo stoppen (Doppelklick auf "Demo stoppen.cmd").
# Hält die Container an (docker compose stop). Datenbank, Postausgang und
# Demo-Daten bleiben erhalten; "Demo starten.cmd" macht dort weiter.
param([switch]$DryRun)

$ErrorActionPreference = "Continue"
try {
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
} catch {}
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $Root

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Host "Docker ist nicht installiert — nichts zu stoppen."
    exit 0
}
& docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Docker läuft nicht — die Demo ist bereits gestoppt."
    exit 0
}
Write-Host "==> Demo wird gestoppt (Daten bleiben erhalten) …" -ForegroundColor Cyan
if ($DryRun) {
    Write-Host "[Probelauf] docker compose stop"
    exit 0
}
& docker compose stop | Out-Host
if ($LASTEXITCODE -ne 0) {
    Write-Host "FEHLER: docker compose stop ist fehlgeschlagen (Meldungen oben)." -ForegroundColor Red
    exit 1
}
Write-Host "Gestoppt. Docker Desktop kann jetzt beendet werden (Wal-Symbol -> Quit)."
exit 0
