#!/usr/bin/env pwsh
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
# Project Memory v6.0.4 checkpoint entry point.
# Usage: checkpoint.ps1 PAYLOAD_JSON TRIGGER [checkpoint identity/options]

$ErrorActionPreference = 'Stop'

if ($args.Count -lt 2) {
    [Console]::Error.WriteLine(
        'usage: checkpoint.ps1 PAYLOAD_JSON TRIGGER [--host HOST --host-session-id SESSION ...]'
    )
    exit 64
}

$PayloadJson = [string]$args[0]
$Trigger = [string]$args[1]
$RemainingArgs = if ($args.Count -gt 2) { @($args[2..($args.Count - 1)]) } else { @() }
$ScriptDir = Split-Path -LiteralPath $PSCommandPath -Parent
$Helper = Join-Path $ScriptDir 'memory_db.py'
$DbPath = if ($env:PROJECT_MEMORY_DB_PATH) {
    $env:PROJECT_MEMORY_DB_PATH
} else {
    Join-Path (Split-Path $ScriptDir -Parent) 'memory.sqlite'
}

if ($env:PROJECT_MEMORY_PYTHON) {
    & $env:PROJECT_MEMORY_PYTHON $Helper $DbPath checkpoint `
        --from-json $PayloadJson --trigger $Trigger @RemainingArgs
    exit $LASTEXITCODE
}

$Python = Get-Command python3 -ErrorAction SilentlyContinue
if (-not $Python) {
    $Python = Get-Command python -ErrorAction SilentlyContinue
}
if ($Python) {
    & $Python.Source $Helper $DbPath checkpoint `
        --from-json $PayloadJson --trigger $Trigger @RemainingArgs
    exit $LASTEXITCODE
}

$PyLauncher = Get-Command py -ErrorAction SilentlyContinue
if ($PyLauncher) {
    & $PyLauncher.Source -3 $Helper $DbPath checkpoint `
        --from-json $PayloadJson --trigger $Trigger @RemainingArgs
    exit $LASTEXITCODE
}

[Console]::Error.WriteLine(
    'checkpoint.ps1: Python 3 was not found; set PROJECT_MEMORY_PYTHON to its executable path.'
)
exit 69
