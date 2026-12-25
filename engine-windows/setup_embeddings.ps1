# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
<#
  Project Memory v6 - guided setup for optional tier 2 (local embedding vectors), Windows.

  Continuity Guard itself is dependency-free and does not use embeddings.

  Detects Ollama, offers to install it (never silently), starts the service,
  pulls the embedding model, then verifies that Project Memory can see it.

  Usage:
    powershell -ExecutionPolicy Bypass -File setup_embeddings.ps1 [-Yes] [-Model NAME] [-Endpoint URL] [-DatabasePath PATH]

    -Yes        Non-interactive: proceed without asking for confirmation.
    -Model      Embedding model to pull (default: qwen3-embedding:0.6b).
    -Endpoint   Ollama endpoint to verify against (default: http://localhost:11434).
    -DatabasePath
                Path to memory.sqlite for the verification step
                (default: project_memory/memory.sqlite, skipped if absent).

  Idempotent and safe to re-run. Exits non-zero on any failure, after printing
  the matching section of references/SETUP-EMBEDDINGS.md.
#>

[CmdletBinding()]
param(
  [switch]$Yes,
  [string]$Model = 'qwen3-embedding:0.6b',
  [string]$Endpoint = 'http://localhost:11434',
  [string]$DatabasePath = 'project_memory/memory.sqlite'
)

$ErrorActionPreference = 'Continue'

function Say  { param($m) Write-Host $m }
function Step { param($m) Write-Host ''; Write-Host "== $m" }
function Warn { param($m) Write-Host $m -ForegroundColor Yellow }

function Get-Python {
  foreach ($c in @('python', 'py')) {
    if (Get-Command $c -ErrorAction SilentlyContinue) { return $c }
  }
  return $null
}

function Show-ManualHelp {
  Warn ''
  Warn '----------------------------------------------------------------'
  Warn 'Automatic setup did not complete. Manual instructions:'
  Warn '  Windows:'
  Warn '    winget install Ollama.Ollama'
  Warn '    (or download the installer .exe from https://ollama.com/download)'
  Warn "    ollama pull $Model"
  Warn ''
  Warn "  Verify:  curl $Endpoint/api/tags"
  Warn '  Full tutorial: references/SETUP-EMBEDDINGS.md'
  Warn '----------------------------------------------------------------'
}

function Confirm-Action {
  param([string]$Prompt)
  if ($Yes) { Say '(-Yes given; proceeding without asking)'; return $true }
  $reply = Read-Host "$Prompt [y/N]"
  return ($reply -match '^(y|yes)$')
}

function Test-EndpointUp {
  try {
    $null = Invoke-RestMethod -Uri "$Endpoint/api/tags" -TimeoutSec 3 -ErrorAction Stop
    return $true
  } catch { return $false }
}

function Test-ModelPresent {
  try {
    $tags = Invoke-RestMethod -Uri "$Endpoint/api/tags" -TimeoutSec 5 -ErrorAction Stop
    $base = ($Model -split ':')[0]
    foreach ($m in $tags.models) {
      if ($m.name -eq $Model -or ($m.name -split ':')[0] -eq $base) { return $true }
    }
    return $false
  } catch { return $false }
}

Say 'Project Memory - tier 2 (local semantic search) setup'
Say "  OS:       Windows"
Say "  Model:    $Model"
Say "  Endpoint: $Endpoint"
Say ''
Say 'Everything runs locally. Nothing is sent to any cloud service.'

# 1. Ollama present?
Step 'Checking for Ollama'
$ollama = Get-Command ollama -ErrorAction SilentlyContinue
if ($ollama) {
  Say "Ollama is already installed: $($ollama.Source)"
} else {
  if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
    Warn 'Ollama is not installed and winget was not found.'
    Warn 'Download the installer from https://ollama.com/download, then re-run this script.'
    Show-ManualHelp
    exit 1
  }
  Say 'Ollama is not installed.'
  Say ''
  Say '  This will install: Ollama (a local model runtime, ~100MB)'
  Say '  By running:        winget install Ollama.Ollama'
  Say "  Then download:     $Model (~600MB, one time)"
  Say ''
  if (-not (Confirm-Action 'Proceed?')) {
    Say 'Cancelled. Nothing was installed. Project Memory keeps working at tier 1.'
    exit 0
  }
  Step 'Installing Ollama'
  winget install --id Ollama.Ollama --accept-package-agreements --accept-source-agreements
  if ($LASTEXITCODE -ne 0) {
    Warn 'Install command failed.'
    Show-ManualHelp
    exit 1
  }
  $env:Path = [System.Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
              [System.Environment]::GetEnvironmentVariable('Path', 'User')
}

# 2. Service running?
Step 'Checking the Ollama service'
if (Test-EndpointUp) {
  Say "Service is already responding at $Endpoint"
} else {
  Say 'Service is not responding - starting it.'
  $svc = Get-Service -Name 'Ollama' -ErrorAction SilentlyContinue
  if ($svc) {
    Start-Service -Name 'Ollama' -ErrorAction SilentlyContinue
  } else {
    Start-Process -FilePath 'ollama' -ArgumentList 'serve' -WindowStyle Hidden -ErrorAction SilentlyContinue
  }
  for ($i = 0; $i -lt 10; $i++) {
    if (Test-EndpointUp) { break }
    Start-Sleep -Seconds 1
  }
  if (-not (Test-EndpointUp)) {
    Warn "Could not reach $Endpoint after starting the service."
    Show-ManualHelp
    exit 1
  }
  Say 'Service is up.'
}

# 3. Model present?
Step 'Checking for the embedding model'
if (Test-ModelPresent) {
  Say "$Model is already downloaded."
} else {
  Say "$Model is not downloaded yet (~600MB for the default model)."
  if (-not (Confirm-Action 'Download it now?')) {
    Say 'Cancelled. Project Memory keeps working at tier 1.'
    exit 0
  }
  ollama pull $Model
  if ($LASTEXITCODE -ne 0) {
    Warn "'ollama pull $Model' failed."
    Show-ManualHelp
    exit 1
  }
}

# 4. Verify
Step 'Verifying'
if (-not (Test-EndpointUp)) {
  Warn 'Endpoint stopped responding.'
  Show-ManualHelp
  exit 1
}
Say "Endpoint OK: $Endpoint/api/tags"

$py = Get-Python
if (-not $py) {
  Warn 'Python was not found on PATH - skipping the Project Memory check.'
} elseif (Test-Path $DatabasePath) {
  $helper = Join-Path (Split-Path -Parent $DatabasePath) 'scripts/memory_db.py'
  if (-not (Test-Path $helper)) { $helper = Join-Path $PSScriptRoot 'memory_db.py' }
  if (Test-Path $helper) {
    Say "Running: $py $helper $DatabasePath probe_embeddings"
    $env:MEMORY_EMBED_ENDPOINT = $Endpoint
    & $py $helper $DatabasePath probe_embeddings
    if ($LASTEXITCODE -ne 0) {
      Warn 'probe_embeddings reported a problem.'
      Show-ManualHelp
      exit 1
    }
    Say ''
    Say 'Backfilling vectors for rows already in memory (safe to interrupt)...'
    & $py $helper $DatabasePath reindex_embeddings
  } else {
    Warn 'Could not locate memory_db.py - skipping the Project Memory check.'
  }
} else {
  Say "No database at $DatabasePath - skipping the Project Memory check."
  Say 'Run this once a project_memory/ folder exists:'
  Say "  $py project_memory/scripts/memory_db.py project_memory/memory.sqlite probe_embeddings"
}

Step 'Done'
Say 'Active retrieval tier: 2 (FTS5 + tags + local vectors)'
Say "Set embeddings.mode to 'off' in project_memory/config.yaml to disable this at any time."
exit 0
