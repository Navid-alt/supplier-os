# Supplier OS — Demo starten (Windows, ein Doppelklick auf "Demo starten.cmd").
#
#   Demo starten.cmd            Docker + Stack starten, Anmelde-Link öffnen
#   Demo starten.cmd reset      zusätzlich: Demo-Daten zurücksetzen und neu
#                               laden (aufgezeichnete KI-Antworten, keine
#                               Live-Aufrufe) — mit Rückfrage (j/n)
#   Demo starten (EN).cmd       englische Ausgabe (-Lang en): Oberfläche
#                               auf Englisch (?lang=en am Anmelde-Link, im
#                               Browser gemerkt), Demo-Befehle mit --lang en
#                               (englischer Datensatz); Deutsch bleibt der
#                               Standard des Produkts
#   ... -DryRun                 nur anzeigen, was passieren würde
#
# Was das Skript tut (docs/DEMO.md):
#   1. prüft .env: ohne Mail-Sink (MAIL_SINK_DIR) startet die Demo nicht —
#      während einer Demo darf keine echte Mail das Haus verlassen
#   2. startet Docker Desktop, falls der Docker-Dienst nicht läuft
#   3. baut die Oberfläche, falls sie fehlt oder veraltet ist (npm)
#   4. prüft, dass jeder veröffentlichte Port nur an localhost hängt
#      (sonst erreicht jedes Gerät im WLAN Redis und die Datenbank);
#      und dass MAIL_SINK_DIR in api und worker nicht leer ankommt;
#      docker compose up -d --build, alembic upgrade head, wartet auf
#      /health/ready, fragt dann api und worker selbst (mailsink.active)
#   5. scripts.start_chains (die Zeitpläne)
#   6. optional: python -m scripts.demo reset / run / tender (aufgezeichnet)
#   7. druckt einen Anmelde-Link (scripts.login_link) und öffnet ihn

param(
    [string]$Mode = "",
    [switch]$DryRun,
    [ValidateSet("de", "en")]
    [string]$Lang = "de"
)

$ErrorActionPreference = "Continue"
try {
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
    $OutputEncoding = New-Object System.Text.UTF8Encoding $false
} catch {}

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $Root
$EnvFile = Join-Path $Root ".env"
$BaseUrl = "http://localhost:8000"
$DemoFrom = "angebote@alpenarmatur.example.at"
$RecordedEnv = @("-e", "LLM_PROVIDER=recorded",
                 "-e", "LLM_RECORDINGS_DIR=demo/recordings",
                 "-e", "LLM_MODEL=kimi-k3")
# the English edition: every scripts.demo call selects the English data
# set with the CLI's own --lang (before the subcommand); the German
# calls stay exactly as they were
$Lang = $Lang.ToLower()
$DemoLang = @()
if ($Lang -ne "de") { $DemoLang = @("--lang", $Lang) }

function Say([string]$Text) { Write-Host $Text }
function Step([string]$Text) { Write-Host ""; Write-Host "==> $Text" -ForegroundColor Cyan }
function Warn([string]$Text) { Write-Host "HINWEIS: $Text" -ForegroundColor Yellow }
function Fail([string]$Text) {
    Write-Host ""
    Write-Host "FEHLER: $Text" -ForegroundColor Red
    exit 1
}

function Ask([string]$Question) {
    $answer = Read-Host "$Question (j/n)"
    return ($answer -match '^\s*(j|ja|y|yes)\s*$')
}

function Invoke-Native([string]$Label, [string[]]$Arguments) {
    # docker/npm write progress to stderr: never redirected here, the
    # exit code alone decides
    if ($DryRun) {
        Say ("[Probelauf] " + ($Arguments -join " "))
        return 0
    }
    $exe = $Arguments[0]
    $rest = @()
    if ($Arguments.Length -gt 1) { $rest = $Arguments[1..($Arguments.Length - 1)] }
    # Out-Host: the command's output goes to the console, never into
    # this function's return value (only the exit code does)
    & $exe @rest | Out-Host
    return $LASTEXITCODE
}

# ------------------------------------------------------------- .env

function ConvertFrom-EnvValue([string]$Value) {
    # the value the way docker compose and python-dotenv read it: one
    # layer of matching quotes removed; unquoted, a '#' at the start or
    # after a blank begins a comment. Keeping the quotes made
    # MAIL_SINK_DIR="" look set here while the containers read it as
    # empty and sent through SMTP.
    $v = "$Value".Trim()
    if ($v.Length -ge 2 -and ($v[0] -eq '"' -or $v[0] -eq "'")) {
        $end = $v.IndexOf($v[0], 1)
        if ($end -gt 0) { return $v.Substring(1, $end - 1) }
    }
    return ($v -replace '(^|\s)#.*$', '').Trim()
}

function Read-EnvFile {
    $values = @{}
    foreach ($line in (Get-Content -LiteralPath $EnvFile -Encoding UTF8)) {
        if ($line -match '^\s*#' -or $line -notmatch '=') { continue }
        $key, $value = $line -split '=', 2
        $values[($key.Trim() -replace '^export\s+', '')] = ConvertFrom-EnvValue $value
    }
    return $values
}

function Test-SinkSetting([string]$SinkDir, [string]$ShadowMode) {
    # what app.mailsink.active() decides from the two settings
    # (pydantic's true spellings for SHADOW_MODE)
    return ("$SinkDir".Trim() -ne "" -or "$ShadowMode".Trim() -match '^(1|true|t|yes|y|on)$')
}

function Set-EnvValues([hashtable]$Wanted) {
    # replaces an existing KEY= line or appends one; keeps the file's
    # own line endings and writes UTF-8 without BOM
    $raw = [IO.File]::ReadAllText($EnvFile)
    $newline = "`n"
    if ($raw.Contains("`r`n")) { $newline = "`r`n" }
    $lines = New-Object System.Collections.Generic.List[string]
    foreach ($line in ($raw -split "\r?\n")) { $lines.Add($line) }
    while ($lines.Count -gt 0 -and $lines[$lines.Count - 1] -eq "") {
        $lines.RemoveAt($lines.Count - 1)
    }
    foreach ($key in $Wanted.Keys) {
        $found = $false
        for ($i = 0; $i -lt $lines.Count; $i++) {
            if ($lines[$i] -match ("^\s*" + [regex]::Escape($key) + "\s*=")) {
                $lines[$i] = "$key=$($Wanted[$key])"
                $found = $true
            }
        }
        if (-not $found) { $lines.Add("$key=$($Wanted[$key])") }
    }
    if ($DryRun) {
        Say "[Probelauf] .env würde ergänzt: $($Wanted.Keys -join ', ')"
        return
    }
    $text = ($lines -join $newline) + $newline
    [IO.File]::WriteAllText($EnvFile, $text, (New-Object System.Text.UTF8Encoding $false))
}

Step "Einstellungen prüfen (.env)"
if (-not (Test-Path -LiteralPath $EnvFile)) {
    Fail "Die Datei .env fehlt in $Root. Bitte .env.example nach .env kopieren und ausfüllen (docs/DEMO.md, Abschnitt 'Einrichtung')."
}
$envValues = Read-EnvFile
$sinkDir = "$($envValues['MAIL_SINK_DIR'])"
$smtpHost = "$($envValues['SMTP_HOST'])"
if ($sinkDir -eq "") {
    if ($smtpHost -ne "") {
        Warn "SMTP_HOST ist gesetzt, aber MAIL_SINK_DIR fehlt — damit gingen Angebote und Rückfragen als echte E-Mails hinaus."
    } else {
        Warn "MAIL_SINK_DIR fehlt — ohne Mail-Sink gibt es keinen Postausgang in der Demo."
    }
    Say "Im Demo-Modus werden alle Mails nur in den Postausgang geschrieben (MAIL_SINK_DIR=outbox)."
    if (Ask "MAIL_SINK_DIR=outbox und einen fiktiven Absender jetzt in .env eintragen?") {
        Set-EnvValues @{ "MAIL_SINK_DIR" = "outbox"; "MAIL_SINK_FROM" = $DemoFrom }
        $envValues = Read-EnvFile
        if ($DryRun) { $envValues["MAIL_SINK_DIR"] = "outbox" }
        Say "  .env ergänzt: MAIL_SINK_DIR=outbox, MAIL_SINK_FROM=$DemoFrom"
    } else {
        Fail "Abbruch — ohne Mail-Sink startet die Demo nicht (keine echte Mail während einer Demo)."
    }
} else {
    Say "  Mail-Sink aktiv: MAIL_SINK_DIR=$sinkDir (keine Mail verlässt das Haus)"
    if ("$($envValues['MAIL_SINK_FROM'])" -eq "") {
        Warn "MAIL_SINK_FROM ist leer — der Postausgang zeigt als Absender das echte Postfach. Für Aufnahmen: MAIL_SINK_FROM=$DemoFrom"
    }
}
if ("$($envValues['SECRET_KEY'])" -eq "") {
    Fail "SECRET_KEY fehlt in .env — ohne ihn gibt es keine Anmelde-Links."
}
$reviewers = @("$($envValues['REVIEWER_EMAILS'])" -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne "" })
if ($reviewers.Count -eq 0) {
    Fail "REVIEWER_EMAILS ist leer — mindestens eine Anmelde-Adresse eintragen (z. B. vertrieb@alpenarmatur.example.at)."
}
$reviewer = $reviewers[0].ToLower()
if ($reviewer -notmatch '(\.|@)example(\.[a-z]+)?$' -and $reviewer -notmatch '\.(test|example)$') {
    Warn "Anmeldung als $reviewer — für Videoaufnahmen eine Demo-Adresse (z. B. vertrieb@alpenarmatur.example.at) als ERSTEN Eintrag in REVIEWER_EMAILS setzen, sonst erscheint die echte Adresse in der Oberfläche."
}
if ("$($envValues['IMAP_HOST'])" -ne "") {
    Warn "IMAP_HOST ist gesetzt — neue Mails aus diesem Postfach erscheinen in der Demo. Für eine saubere Aufnahme IMAP_HOST leeren."
}
if ("$($envValues['BASE_URL'])" -like "https://*") {
    Fail "BASE_URL ist https:// — das ist eine Kundenbox. Die Demo läuft nur auf einer Demo-Box (http://localhost:8000)."
}

# ----------------------------------------------------------- docker

Step "Docker prüfen"
function Test-Docker {
    & docker info *> $null
    return ($LASTEXITCODE -eq 0)
}
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Fail "Docker ist nicht installiert (Docker Desktop für Windows installieren)."
}
if ($DryRun) {
    Say "[Probelauf] docker info / Docker Desktop starten"
} elseif (-not (Test-Docker)) {
    $desktop = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
    if (-not (Test-Path -LiteralPath $desktop)) {
        Fail "Docker läuft nicht und Docker Desktop wurde nicht gefunden ($desktop)."
    }
    Say "  Docker Desktop wird gestartet — das dauert meist 30 bis 90 Sekunden …"
    Start-Process -FilePath $desktop | Out-Null
    $deadline = (Get-Date).AddSeconds(240)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 3
        if (Test-Docker) { break }
        Write-Host -NoNewline "."
    }
    Write-Host ""
    if (-not (Test-Docker)) {
        Write-Host ""
        Write-Host "Docker ist nach 4 Minuten nicht bereit. So kommt er meistens wieder:" -ForegroundColor Yellow
        Write-Host "  1. Docker Desktop beenden: Symbol unten rechts (Wal) -> Rechtsklick -> 'Quit Docker Desktop'"
        Write-Host "  2. PowerShell öffnen und eingeben:   wsl --shutdown"
        Write-Host "  3. Docker Desktop wieder starten, 1-2 Minuten warten, dann dieses Skript erneut starten"
        Write-Host "  4. Hilft das nicht: Windows neu starten."
        Fail "Docker nicht erreichbar."
    }
}
Say "  Docker läuft."

# --------------------------------------------------------------- UI

Step "Oberfläche prüfen"
$dist = Join-Path $Root "ui\dist\index.html"
$srcNewest = Get-ChildItem -Path (Join-Path $Root "ui\src") -Recurse -File |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
$needsBuild = -not (Test-Path -LiteralPath $dist)
if (-not $needsBuild -and $srcNewest -and ($srcNewest.LastWriteTime -gt (Get-Item -LiteralPath $dist).LastWriteTime)) {
    $needsBuild = $true
}
if ($needsBuild) {
    if (Get-Command npm -ErrorAction SilentlyContinue) {
        Say "  Oberfläche wird gebaut (npm) …"
        Push-Location (Join-Path $Root "ui")
        if (-not (Test-Path -LiteralPath "node_modules")) {
            $code = Invoke-Native "npm install" @("npm", "install", "--no-fund", "--no-audit")
            if ($code -ne 0) { Pop-Location; Fail "npm install fehlgeschlagen." }
        }
        $code = Invoke-Native "npm run build" @("npm", "run", "build")
        Pop-Location
        if ($code -ne 0) { Fail "Bau der Oberfläche fehlgeschlagen (npm run build)." }
    } else {
        Warn "Die Oberfläche ist nicht gebaut und npm fehlt (Node.js installieren) — die API läuft trotzdem."
    }
} else {
    Say "  Oberfläche ist aktuell."
}

# ------------------------------------------------------------ stack

# Every published port must be bound to loopback. A port without a host
# IP listens on every interface: on a hotel or trade-fair Wi-Fi anyone
# could reach the password-less Redis (RQ unpickles job payloads = code
# execution in the worker, with SECRET_KEY and the mail/LLM credentials)
# and Postgres with its dev password. Judged on the RENDERED config, so
# a local edit of docker-compose.override.yml is caught too. Fails
# CLOSED: a port whose host IP cannot be read counts as open.
Step "Netzwerk-Freigaben prüfen (nur localhost)"
if ($DryRun) {
    Say "[Probelauf] docker compose config --format json"
} else {
    $rendered = & docker compose config --format json 2>$null | Out-String
    if ($LASTEXITCODE -ne 0 -or "$rendered".Trim() -eq "") {
        Fail "docker compose config ist fehlgeschlagen — die Compose-Dateien oder die .env sind fehlerhaft."
    }
    try {
        $config = $rendered | ConvertFrom-Json
    } catch {
        Fail "Die Compose-Konfiguration ist nicht lesbar (docker compose config --format json)."
    }
    $open = @()
    foreach ($service in $config.services.PSObject.Properties) {
        foreach ($port in @($service.Value.ports)) {
            if ($null -eq $port) { continue }
            $hostIp = "$($port.host_ip)".Trim()
            if (@("127.0.0.1", "::1") -notcontains $hostIp) {
                $shown = "alle Schnittstellen"
                if ($hostIp -ne "") { $shown = $hostIp }
                $open += "$($service.Name) Port $($port.published) ($shown)"
            }
        }
    }
    if ($open.Count -gt 0) {
        Fail ("Ports im Netzwerk freigegeben: " + ($open -join ", ") + ". Die Demo startet nur, wenn jeder Port an 127.0.0.1 bzw. [::1] gebunden ist (docker-compose.override.yml) — sonst erreicht jedes Gerät im selben WLAN Redis und die Datenbank.")
    }
    Say "  Alle Ports nur lokal erreichbar."
    # the mail settings as the CONTAINERS will see them (compose's own
    # .env parser), judged before anything starts: api and worker send
    $noSink = @()
    foreach ($name in @("api", "worker")) {
        $service = $config.services.$name
        if ($null -eq $service) { continue }
        $environment = $service.environment
        if (-not (Test-SinkSetting "$($environment.MAIL_SINK_DIR)" "$($environment.SHADOW_MODE)")) {
            $noSink += $name
        }
    }
    if ($noSink.Count -gt 0) {
        Fail ("Mail-Sink ist für " + ($noSink -join ", ") + " NICHT aktiv (MAIL_SINK_DIR kommt dort leer an) — Angebote, Erinnerungen und Anmelde-Links gingen per SMTP hinaus. In .env MAIL_SINK_DIR=outbox setzen (ohne Anführungszeichen).")
    }
}

Step "Container starten (beim ersten Mal einige Minuten)"
$code = Invoke-Native "compose up" @("docker", "compose", "up", "-d", "--build")
if ($code -ne 0) { Fail "docker compose up ist fehlgeschlagen (Meldungen oben)." }

Step "Datenbank auf den neuesten Stand bringen (alembic upgrade head)"
$code = Invoke-Native "migrate" @("docker", "compose", "exec", "-T", "api", "alembic", "upgrade", "head")
if ($code -ne 0) { Fail "Datenbank-Migration fehlgeschlagen (Meldungen oben)." }

Step "Warten, bis das System bereit ist"
if (-not $DryRun) {
    $ready = $false
    $deadline = (Get-Date).AddSeconds(240)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -Uri "$BaseUrl/health/ready" -UseBasicParsing -TimeoutSec 5
            if ($response.StatusCode -eq 200) { $ready = $true; break }
        } catch {}
        Start-Sleep -Seconds 3
        Write-Host -NoNewline "."
    }
    Write-Host ""
    if (-not $ready) {
        Fail "Das System meldet sich nicht bereit ($BaseUrl/health/ready). Logs: docker compose logs --tail 50 api worker"
    }
}
Say "  Bereit: $BaseUrl"

# The app's own decision, on EVERY start (not only when demo data is
# loaded): a later start with data already there ran no sink check at
# all. Before the chains are armed; on failure the mail-sending
# containers are stopped.
Step "Mail-Sink in den Containern prüfen"
if ($DryRun) {
    Say "[Probelauf] mailsink.active() in api und worker"
} else {
    foreach ($name in @("api", "worker")) {
        $answer = & docker compose exec -T $name python -c "from app import mailsink; print('SINK' if mailsink.active() else 'SMTP')" 2>$null | Out-String
        if ($LASTEXITCODE -ne 0 -or $answer -notmatch '(?m)^SINK\s*$') {
            & docker compose stop worker api | Out-Host
            Fail "Mail-Sink ist im Container '$name' NICHT aktiv (oder nicht prüfbar) — Angebote, Erinnerungen und Anmelde-Links gingen per SMTP hinaus. api und worker wurden gestoppt. In .env MAIL_SINK_DIR=outbox setzen."
        }
    }
    Say "  Mail-Sink in api und worker aktiv (keine Mail verlässt das Haus)."
}

Step "Zeitpläne aktivieren (start_chains)"
$code = Invoke-Native "start_chains" @("docker", "compose", "exec", "-T", "worker", "python", "-m", "scripts.start_chains")
if ($code -ne 0) { Warn "start_chains meldete einen Fehler — die Demo läuft trotzdem." }

# ------------------------------------------------------------- demo

function Invoke-Demo([string[]]$DemoArgs) {
    $arguments = @("docker", "compose", "exec", "-T") + $RecordedEnv + @("api", "python", "-m", "scripts.demo") + $DemoLang + $DemoArgs
    return (Invoke-Native "demo" $arguments)
}

if ($Lang -ne "de") {
    Say "Englische Ausgabe: Demo-Daten mit --lang $Lang, Oberfläche über ?lang=$Lang (Umschalter DE·EN oben rechts)."
}
$loadNow = $false
if ($Mode -eq "reset") {
    $loadNow = Ask "Demo-Daten zurücksetzen?"
} elseif (-not $DryRun) {
    $status = & docker compose exec -T api python -m scripts.demo @DemoLang status --json 2>$null | Out-String
    if ($LASTEXITCODE -eq 0 -and $status -notmatch '"loaded":\s*true') {
        Say "Es sind noch keine Demo-Daten geladen."
        $loadNow = Ask "Demo-Daten jetzt laden?"
    }
}
if ($loadNow) {
    Step "Demo-Daten zurücksetzen und laden (aufgezeichnete KI-Antworten)"
    foreach ($command in @(@("reset"), @("run"), @("tender"))) {
        $code = Invoke-Demo $command
        if ($code -eq 2) {
            Fail "Die Demo hat abgelehnt (Meldung oben) — nichts wurde erzwungen."
        }
        if ($code -ne 0) {
            Warn "scripts.demo $($command -join ' ') meldete Fehler (siehe oben)."
        }
    }
    Invoke-Demo @("status") | Out-Null
}

# ------------------------------------------------------------ login

Step "Anmelde-Link für $reviewer"
if ($DryRun) {
    Say "[Probelauf] docker compose exec -T api python -m scripts.login_link $reviewer"
    exit 0
}
# collect ALL output first: `| Select-Object -First 1` stops the pipeline
# early, which kills the native process and leaves $LASTEXITCODE = -1 —
# a perfectly good link then read as a failure
$output = @(& docker compose exec -T api python -m scripts.login_link $reviewer)
$code = $LASTEXITCODE
$link = $output | Where-Object { "$_" -match '^https?://' } | Select-Object -First 1
if ($code -ne 0 -or "$link" -notmatch '^https?://') {
    Fail "Kein Anmelde-Link erhalten (steht $reviewer in REVIEWER_EMAILS? SECRET_KEY gesetzt?)."
}
$link = "$link".Trim()
if ($Lang -ne "de") {
    # the interface reads ?lang= once and keeps the choice in the browser
    $separator = "?"
    if ($link.Contains("?")) { $separator = "&" }
    $link = "$link${separator}lang=$Lang"
}
Say ""
Say "Anmelde-Link (einmal verwendbar, 15 Minuten gültig):"
Say "  $link"
Start-Process $link
Say ""
Say "Die Demo läuft: $BaseUrl — beenden mit 'Demo stoppen.cmd'."
exit 0
