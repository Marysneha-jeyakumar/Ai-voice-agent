<#
.SYNOPSIS
  Starts the whole TaskForce AI product, each part in its own PowerShell window.

.DESCRIPTION
  Backend   (FastAPI)       backend/   uv run uvicorn main:app --port 8000
  Agent     (LiveKit voice) agent/     uv run python src/agent.py start
  Website   (Next.js)       frontend/  npm run dev

  It only STARTS things. It does not install dependencies and does not run database migrations
  (run those yourself when needed: `cd backend; uv run alembic upgrade head`, `cd frontend; npm install`).
  There is no separate reminder worker or scheduler in this project, so none is started.

  A part that is already running is left alone, so running this twice never starts duplicates:
  the backend and website are detected by their ports (8000 and 3000), the agent by its process.

.PARAMETER DryRun
  Show what would be started, without starting anything.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\start-all.ps1
#>
param(
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

function Test-PortInUse([int]$port) {
    $null -ne (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
}

function Test-AgentRunning {
    $found = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match 'src[\\/]agent\.py' }
    $null -ne $found
}

$parts = @(
    @{
        Name    = "Backend (port 8000)"
        Folder  = "backend"
        Command = "uv run uvicorn main:app --port 8000"
        Running = { Test-PortInUse 8000 }
        Needs   = @("backend\.env")
    },
    @{
        Name    = "Voice agent"
        Folder  = "agent"
        Command = "uv run python src/agent.py start"
        Running = { Test-AgentRunning }
        Needs   = @("agent\.env.local")
    },
    @{
        Name    = "Website (port 3000)"
        Folder  = "frontend"
        Command = "npm run dev"
        Running = { Test-PortInUse 3000 }
        Needs   = @("frontend\.env.local")
    }
)

Write-Host ""
Write-Host "TaskForce AI: starting the product" -ForegroundColor Cyan
if ($DryRun) { Write-Host "(dry run: nothing will be started)" -ForegroundColor Yellow }

foreach ($part in $parts) {
    $folder = Join-Path $root $part.Folder

    foreach ($file in $part.Needs) {
        if (-not (Test-Path (Join-Path $root $file))) {
            Write-Host ("  Warning: {0} is missing. {1} may not start correctly." -f $file, $part.Name) -ForegroundColor Yellow
        }
    }

    if (& $part.Running) {
        Write-Host ("  {0}: already running, left alone" -f $part.Name) -ForegroundColor Green
        continue
    }

    if ($DryRun) {
        Write-Host ("  {0}: would run `"{1}`" in {2}" -f $part.Name, $part.Command, $folder)
        continue
    }

    $window = "Set-Location -LiteralPath '$folder'; `$Host.UI.RawUI.WindowTitle = 'TaskForce AI - $($part.Name)'; $($part.Command)"
    Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoExit", "-NoProfile", "-Command", $window) | Out-Null
    Write-Host ("  {0}: started in a new window" -f $part.Name) -ForegroundColor Green
}

Write-Host ""
Write-Host "Website:  http://localhost:3000   (the voice assistant: /talk)"
Write-Host "Backend:  http://127.0.0.1:8000/health"
Write-Host "The agent is ready when its window shows `"registered worker`"."
Write-Host "Close a window (or press Ctrl+C in it) to stop that part."
Write-Host ""
