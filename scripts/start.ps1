<#
.SYNOPSIS
  Start (or stop) everything Inky needs: Attendee in Docker, the ADK agent and the bot service.

.EXAMPLE
  .\scripts\start.ps1               # start all three, wait until they answer
  .\scripts\start.ps1 -Stop         # stop the agent and bot service (Attendee keeps running)
  .\scripts\start.ps1 -Stop -All    # also stop Attendee's containers (data is kept)

  Logs go to .run\*.log. Attendee's clone is expected next to this repo (..\attendee); set
  ATTENDEE_DIR to use another path.
#>
param([switch]$Stop, [switch]$All)

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$run = Join-Path $root '.run'
$attendeeDir = if ($env:ATTENDEE_DIR) { $env:ATTENDEE_DIR } else { Join-Path (Split-Path $root -Parent) 'attendee' }

$services = @(
    @{ Name = 'agent'; Dir = 'agent'; Exe = '.venv\Scripts\adk.exe'
       Args = 'api_server --host 127.0.0.1 --port 8001 .'; Health = 'http://127.0.0.1:8001/list-apps' },
    @{ Name = 'bot-service'; Dir = 'bot_service'; Exe = '.venv\Scripts\python.exe'
       Args = '-m uvicorn app.main:build_app --factory --host 0.0.0.0 --port 8090'; Health = 'http://127.0.0.1:8090/healthz' }
)

function Test-Up([string]$url) {
    try { (Invoke-WebRequest $url -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200 } catch { $false }
}

function Invoke-Attendee([string[]]$composeArgs) {
    if (-not (Test-Path $attendeeDir)) { throw "Attendee not found at $attendeeDir (see infra\attendee\README.md)" }
    Push-Location $attendeeDir
    # through cmd: docker writes progress to stderr, which Windows PowerShell would treat as an error
    try { $out = cmd /c "docker compose -f dev.docker-compose.yaml $composeArgs 2>&1" } finally { Pop-Location }
    if ($LASTEXITCODE) { $out; throw "docker compose $composeArgs failed (is Docker Desktop running?)" }
}

if ($Stop) {
    foreach ($s in $services) {
        $pidFile = Join-Path $run "$($s.Name).pid"
        if (Test-Path $pidFile) {
            $id = [int](Get-Content $pidFile)
            # /T: venv python.exe and adk.exe are launchers; the server is their child process
            taskkill /PID $id /T /F 2>&1 | Out-Null
            Remove-Item $pidFile
            "stopped $($s.Name) (pid $id)"
        }
    }
    if ($All) { Invoke-Attendee 'stop'; 'stopped Attendee' }
    return
}

function Get-Setting([string]$name, [string]$default) {
    # environment first, then .env (same order as the services use)
    $value = [Environment]::GetEnvironmentVariable($name)
    if (-not $value -and (Test-Path (Join-Path $root '.env'))) {
        $line = Get-Content (Join-Path $root '.env') | Where-Object { $_ -match "^\s*$name\s*=" } | Select-Object -Last 1
        if ($line) { $value = ($line -split '=', 2)[1].Trim().Trim('"', "'") }
    }
    if ($value) { $value } else { $default }
}

New-Item -ItemType Directory -Force $run | Out-Null
Invoke-Attendee @('up', '-d')
'Attendee: up (http://localhost:8000)'

# The local knowledge agent's model takes 30-60 s to load onto the GPU; start that now, not at the first question.
$model = Get-Setting 'INKY_KNOWLEDGE_MODEL' 'ollama_chat/qwen3:8b'
if ((Get-Setting 'INKY_ADK_APP' 'inky_agent') -eq 'knowledge_agent' -and $model -like 'ollama*') {
    $body = @{ model = ($model -split '/', 2)[1]; keep_alive = '2h' } | ConvertTo-Json
    try {
        Start-Job { param($b) Invoke-RestMethod -Method Post http://127.0.0.1:11434/api/generate -Body $b `
            -ContentType application/json -TimeoutSec 300 } -ArgumentList $body | Out-Null
        "Ollama: loading $(($model -split '/', 2)[1]) in the background"
    } catch { "Ollama: not reachable, the first question will be slow" }
}

foreach ($s in $services) {
    if (Test-Up $s.Health) { "$($s.Name): already running"; continue }
    $dir = Join-Path $root $s.Dir
    $exe = Join-Path $dir $s.Exe
    if (-not (Test-Path $exe)) { throw "$exe missing: create the venv first (see README.md, Setup)" }
    $p = Start-Process $exe $s.Args -WorkingDirectory $dir -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $run "$($s.Name).log") -RedirectStandardError (Join-Path $run "$($s.Name).err.log")
    Set-Content (Join-Path $run "$($s.Name).pid") $p.Id
}

foreach ($s in $services) {
    $deadline = (Get-Date).AddSeconds(60)
    while (-not (Test-Up $s.Health)) {
        if ((Get-Date) -gt $deadline) { throw "$($s.Name) did not start; see .run\$($s.Name).err.log" }
        Start-Sleep -Milliseconds 500
    }
    "$($s.Name): up ($($s.Health -replace '/(list-apps|healthz)$'))"
}
'Ready. Send Inky into a meeting:'
'  Invoke-RestMethod -Method Post http://localhost:8090/meetings -ContentType application/json -Body ''{"meeting_url": "<meeting link>"}'''
